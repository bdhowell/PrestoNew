import asyncio
import os
import re
import unittest
from contextlib import ExitStack
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from html import unescape
from pathlib import Path
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

import psycopg
from fastapi import Depends, FastAPI, Request
from fastapi.testclient import TestClient
from httpx import Response
from lxml import html
from playwright.sync_api import sync_playwright

with patch.dict(os.environ, {"SESSION_BACKEND": "none"}):
    import app  # noqa: F401  (loads .env and the routers in application order)
import mailer
import posters
from kvstore import KVStore
import users
from identity import NAME_COOKIE, identity_context
from memory import memory_context
from routers import account, system, wikkit
from sessions import RedisSessionMiddleware, RedisSessionStore, Session

SECRET = "s" * 48
ROOT = Path(__file__).resolve().parents[1]


class PasswordAndLinkTests(unittest.TestCase):
    def test_password_hashes_verify_and_are_salted(self) -> None:
        first, second = users.hash_password("correct horse"), users.hash_password("correct horse")
        self.assertNotEqual(first, second)
        self.assertTrue(first.startswith("scrypt$"))
        self.assertTrue(users.verify_password("correct horse", first))
        self.assertFalse(users.verify_password("wrong horse", first))
        self.assertFalse(users.verify_password("correct horse", None))
        self.assertFalse(users.verify_password("correct horse", "garbage"))

    def test_links_are_bound_to_purpose_user_recovery_and_password(self) -> None:
        now = datetime.now(timezone.utc)
        user = users.User(7, "Ada", "ada", "ada@example.com", "hash", now, None)
        with patch.dict(os.environ, {"SECRET_KEY": SECRET}):
            token = users.link_token(users.CONFIRMATION_PURPOSE, user)
            self.assertTrue(users.check_link(users.CONFIRMATION_PURPOSE, user, token, 60))
            self.assertFalse(users.check_link(users.RECOVERY_PURPOSE, user, token, 60))
            self.assertFalse(users.check_link(users.CONFIRMATION_PURPOSE, user, token + "x", 60))
            for changed in (
                users.User(8, "Ada", "ada", "ada@example.com", "hash", now, None),
                users.User(7, "Ada", "ada", "ada@example.com", "new", now, None),
                users.User(7, "Ada", "ada", "ada@example.com", "hash", now + timedelta(seconds=1), None),
                users.User(7, "Ada", "ada", "ada@example.com", "hash", None, None),
            ):
                with self.subTest(changed=changed):
                    self.assertFalse(
                        users.check_link(users.CONFIRMATION_PURPOSE, changed, token, 60)
                    )
            expired = users.User(7, "Ada", "ada", "ada@example.com", "hash", now - timedelta(hours=2), None)
            expired_token = users.link_token(users.CONFIRMATION_PURPOSE, expired)
            self.assertFalse(
                users.check_link(users.CONFIRMATION_PURPOSE, expired, expired_token, 3600)
            )

    def test_links_accept_naive_database_timestamp_as_utc(self) -> None:
        recovery = datetime.now(timezone.utc).replace(tzinfo=None)
        user = users.User(7, "Ada", "ada", "ada@example.com", "hash", recovery, None)
        with patch.dict(os.environ, {"SECRET_KEY": SECRET}):
            token = users.link_token(users.CONFIRMATION_PURPOSE, user)
            self.assertTrue(users.check_link(users.CONFIRMATION_PURPOSE, user, token, 60))

    def test_links_accept_recovery_in_another_utc_offset(self) -> None:
        recovery = datetime.now(timezone(timedelta(hours=-5)))
        user = users.User(7, "Ada", "ada", "ada@example.com", "hash", recovery, None)
        with patch.dict(os.environ, {"SECRET_KEY": SECRET}):
            token = users.link_token(users.CONFIRMATION_PURPOSE, user)
            self.assertTrue(users.check_link(users.CONFIRMATION_PURPOSE, user, token, 60))

    def test_links_reject_future_recovery_timestamps(self) -> None:
        recovery = datetime.now(timezone.utc) + timedelta(seconds=30)
        user = users.User(7, "Ada", "ada", "ada@example.com", "hash", recovery, None)
        with patch.dict(os.environ, {"SECRET_KEY": SECRET}):
            token = users.link_token(users.CONFIRMATION_PURPOSE, user)
            self.assertFalse(users.check_link(users.CONFIRMATION_PURPOSE, user, token, 60))

    def test_links_require_a_strong_secret(self) -> None:
        user = users.User(7, "Ada", "ada", "ada@example.com", "hash", datetime.now(timezone.utc), None)
        with patch.dict(os.environ, {"SECRET_KEY": "short"}):
            with self.assertRaises(RuntimeError):
                users.link_token(users.CONFIRMATION_PURPOSE, user)


class ResumptionPageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.request = Request({
            "type": "http", "scheme": "https", "server": ("example.com", 443),
            "path": "/account/signin", "headers": [], "query_string": b"",
            "session": {"poster_id": 11},
        })
        self.request.state.user_id = 7
        self.poster = posters.Poster(11, "Research", None, None, None, None, None, False, None)
        self.store = AsyncMock()
        self.store.get.return_value = self.poster
        self.store.unpurchased.return_value = None
        self.store.set_resumption.return_value = True
        mocked = patch.object(posters, "store", return_value=self.store)
        mocked.start()
        self.addCleanup(mocked.stop)

    async def test_missing_poster_starts_conference_search(self) -> None:
        self.store.get.return_value = None
        self.assertEqual(await account.resumption_page(self.request), "/conferences/find")
        self.store.set_resumption.assert_not_awaited()

    async def test_missing_identity_does_not_access_storage(self) -> None:
        self.request.state.user_id = None
        self.assertEqual(await account.resumption_page(self.request), "/conferences/find")
        self.store.get.assert_not_awaited()
        self.store.unpurchased.assert_not_awaited()

    async def test_missing_or_invalid_selection_finds_existing_draft(self) -> None:
        for pid in (None, "11", True, 0, -1):
            self.request.scope["session"]["poster_id"] = pid
            self.store.unpurchased.return_value = 11
            self.assertEqual(await account.resumption_page(self.request), "/layout/edit")
            self.assertEqual(self.request.scope["session"]["poster_id"], 11)
        self.store.unpurchased.assert_awaited_with(7)

    async def test_no_selection_and_no_draft_starts_conference_search(self) -> None:
        self.request.scope["session"].clear()
        self.assertEqual(await account.resumption_page(self.request), "/conferences/find")
        self.store.get.assert_not_awaited()
        self.store.set_resumption.assert_not_awaited()

    async def test_marker_clears_saved_page_and_returns_it(self) -> None:
        page = "/layout/edit?pid=11&tag=one&tag=two&xyzzy=arpa"
        self.store.get.return_value = replace(self.poster, resumption=page)
        self.assertEqual(await account.resumption_page(self.request), page)
        self.store.get.assert_awaited_once_with(7, 11)
        self.store.set_resumption.assert_awaited_once_with(7, 11, None)

    async def test_unmarked_page_is_not_cleared(self) -> None:
        for page in (
            "/content/upload?pid=11", "/content/upload?xyzzy=wrong",
            "/content/upload?notxyzzy=arpa", "/content/upload?xyzzy=arpa-extra",
            "/content/upload?next=xyzzy%3Darpa", "/content/upload#xyzzy=arpa",
        ):
            with self.subTest(page=page):
                self.store.get.return_value = replace(self.poster, resumption=page)
                self.assertEqual(await account.resumption_page(self.request), page)
        self.store.set_resumption.assert_not_awaited()

    async def test_same_origin_absolute_url_preserves_query_parameters(self) -> None:
        page = "/content/upload?pid=11&filter=a%2Fb&tag=one&tag=two&blank=&xyzzy=arpa"
        self.store.get.return_value = replace(self.poster, resumption="https://example.com" + page)
        self.assertEqual(await account.resumption_page(self.request), page)
        self.store.set_resumption.assert_awaited_once_with(7, 11, None)

    async def test_existing_poster_resumes_only_at_a_local_page(self) -> None:
        for page in (None, "", "//evil.com", "https://evil.com", "/\\evil.com", "/\t/evil"):
            with self.subTest(page=page):
                self.store.get.return_value = replace(self.poster, resumption=page)
                self.assertEqual(await account.resumption_page(self.request), "/layout/edit")

    async def test_purchased_poster_still_defaults_to_list(self) -> None:
        self.store.get.return_value = replace(self.poster, purchased=True)
        self.assertEqual(await account.resumption_page(self.request), "/posters/list")

    async def test_saved_list_url_for_draft_opens_editor(self) -> None:
        for page in ("/posters/list", "/posters/list?xyzzy=arpa"):
            self.store.get.return_value = replace(self.poster, resumption=page)
            self.assertEqual(await account.resumption_page(self.request), "/layout/edit")

    async def test_draft_lookup_errors_are_logged_and_reported(self) -> None:
        self.request.scope["session"].clear()
        self.store.unpurchased.side_effect = psycopg.OperationalError("unavailable")
        with self.assertLogs("routers.account", "ERROR"), self.assertRaises(account.HTTPException) as error:
            await account.resumption_page(self.request)
        self.assertEqual(error.exception.status_code, 503)

    async def test_storage_errors_are_logged_and_reported(self) -> None:
        self.store.get.return_value = replace(self.poster, resumption="/edit?xyzzy=arpa")
        for operation in (self.store.get, self.store.set_resumption):
            operation.side_effect = psycopg.OperationalError("unavailable")
            with self.assertLogs("routers.account", "ERROR"), self.assertRaises(account.HTTPException) as error:
                await account.resumption_page(self.request)
            self.assertEqual(error.exception.status_code, 503)
            operation.side_effect = None

    async def test_poster_deleted_before_clear_is_reported(self) -> None:
        self.store.get.return_value = replace(self.poster, resumption="/edit?xyzzy=arpa")
        self.store.set_resumption.return_value = False
        with self.assertRaises(account.HTTPException) as error:
            await account.resumption_page(self.request)
        self.assertEqual(error.exception.status_code, 404)


class AccountWithoutDatabaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = TestClient(app.app)

    def test_json_endpoints_reject_forms_and_cross_origin_requests(self) -> None:
        response = self.client.post("/account/validate", data={"email": "a@b.co"})
        self.assertEqual(response.status_code, 415)
        response = self.client.post(
            "/account/validate", json={"email": "a@b.co"},
            headers={"Origin": "https://evil.example"},
        )
        self.assertEqual(response.status_code, 403)
        response = self.client.post(
            "/account/validate", content=b"[1]",
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(response.status_code, 400)

    def test_sign_in_without_sessions_explains_unavailability(self) -> None:
        response = self.client.post("/account/validate", json={"email": "a@b.co", "password": "x"})
        self.assertEqual(response.status_code, 503)
        self.assertFalse(response.json()["ok"])

    def test_signed_out_pages_redirect_to_sign_in(self) -> None:
        for path in ("/account", "/account/update", "/account/delete"):
            with self.subTest(path=path):
                response = self.client.get(path, follow_redirects=False)
                self.assertEqual(response.status_code, 303)
                self.assertEqual(response.headers["location"], "/account/signin")

    def test_password_route_is_removed(self) -> None:
        self.assertEqual(self.client.get("/account/password").status_code, 404)
        self.assertEqual(self.client.post("/account/password", json={}).status_code, 404)

    def test_public_pages_render_with_wikkit_and_account_script(self) -> None:
        for path, page in (
            ("/account/register", "account-register"),
            ("/account/signin", "account-signin"),
            ("/account/recover?email=a%40b.co", "account-recover"),
            ("/account/signout", "account-signout"),
        ):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertIn(f'data-page="{page}"', response.text)
                self.assertIn('data-clear-chat="true"', response.text)
                if page == "account-signout":
                    self.assertNotIn('src="/static/javascript/account/router.js"', response.text)
                    self.assertIn('src="/static/javascript/pages/account-signout.js"', response.text)
                else:
                    self.assertIn('src="/static/javascript/account/router.js"', response.text)
                self.assertIn("window.wikkit.say(", response.text)
        self.assertIn('value="a@b.co"', self.client.get("/account/recover?email=a%40b.co").text)

    def test_sign_in_greets_returning_user_by_escaped_cookie_name(self) -> None:
        self.client.cookies.set(NAME_COOKIE, "%3Cb%3EAda%3C%2Fb%3E")
        response = self.client.get("/account/signin")
        self.assertIn("&lt;b&gt;Ada&lt;/b&gt;", response.text)
        self.assertNotIn("<b>Ada</b>", response.text)
        self.assertIn('src="/static/graphics/wizard.svg"', response.text)


class RegistrationPasswordVisibilityTests(unittest.TestCase):
    def test_toggle_preserves_password_and_does_not_submit(self) -> None:
        with TestClient(app.app) as client:
            response = client.get("/account/register")
        form = html.fromstring(response.text).xpath('//form[contains(@class, "account-form")]')[0]

        with sync_playwright() as playwright, ExitStack() as stack:
            browser = playwright.chromium.launch()
            stack.callback(browser.close)
            page = browser.new_page(viewport={"width": 320, "height": 640})
            page.set_content(f'<body class="wikkit-page">{html.tostring(form, encoding="unicode")}</body>')
            page.add_style_tag(path=str(ROOT / "static/css/main.css"))
            page.add_script_tag(path=str(ROOT / "static/javascript/account/router.js"))
            self.assertEqual(
                page.get_by_role("button", name="Register").evaluate(
                    "button => [getComputedStyle(button).marginTop, getComputedStyle(button).marginBottom]"
                ),
                ["8px", "8px"],
            )
            page.eval_on_selector("form", """form => {
                form.addEventListener("submit", () => { form.dataset.submitted = "yes"; });
            }""")

            password = page.locator("#register-password")
            toggle = page.get_by_role("button", name="Show password")
            password.fill("my secret password")
            self.assertEqual(password.get_attribute("type"), "password")
            self.assertLess(password.bounding_box()["x"] + password.bounding_box()["width"],
                            toggle.bounding_box()["x"])
            toggle.click()
            self.assertEqual(password.get_attribute("type"), "text")
            self.assertEqual(password.input_value(), "my secret password")
            self.assertEqual(page.eval_on_selector("form", "form => new FormData(form).get('password')"),
                             "my secret password")
            self.assertIsNone(page.locator("form").get_attribute("data-submitted"))

            page.get_by_role("button", name="Hide password").focus()
            page.keyboard.press("Space")
            self.assertEqual(password.get_attribute("type"), "password")
            self.assertEqual(password.input_value(), "my secret password")
            self.assertEqual(page.get_by_role("button", name="Show password").count(), 1)


class AccountMenuTests(unittest.TestCase):
    def setUp(self) -> None:
        self.user = users.User(
            7, "Ada", "ada", "ada@example.com", users.hash_password("analytical"),
            None, datetime.now(timezone.utc),
        )
        self.store = AsyncMock()
        store = patch.object(users, "store", return_value=self.store)
        store.start()
        self.addCleanup(store.stop)
        self.store.get.return_value = self.user
        self.store.get_by_email.return_value = self.user
        self.poster_store = AsyncMock()
        self.poster_store.unpurchased.return_value = None
        self.poster_store.unpurchased_ids.return_value = []
        poster_store = patch.object(posters, "store", return_value=self.poster_store)
        poster_store.start()
        self.addCleanup(poster_store.stop)
        session_store = RedisSessionStore(SECRET)
        session = Session("menu-test", {}, 1, datetime.now(timezone.utc), b"")
        self.session = session
        for method, result in (("load", session), ("save", None)):
            mocked = patch.object(session_store, method, return_value=result)
            mocked.start()
            self.addCleanup(mocked.stop)
        deleted = patch.object(session_store, "delete", side_effect=lambda _: session.data.clear())
        deleted.start()
        self.addCleanup(deleted.stop)
        application = FastAPI(dependencies=[Depends(identity_context)])
        application.add_middleware(
            RedisSessionMiddleware, store=session_store, secure=False,
        )
        application.include_router(wikkit.router)
        application.include_router(account.router)
        application.include_router(system.router)
        self.client = TestClient(application)

    def sign_in(self) -> Response:
        return self.client.post("/account/validate", json={
            "email": self.user.email, "password": "analytical",
        })

    def test_sign_in_reports_state_before_redirect_and_sign_out_clears_session(self) -> None:
        response = self.sign_in()
        self.assertEqual(response.status_code, 200)
        self.assertIs(response.json()["signed_in"], True)
        self.assertEqual(response.json()["redirect"], "/conferences/find")
        self.assertEqual(self.client.cookies[NAME_COOKIE], self.user.name)
        self.assertIn('href="/account/signout">Sign out</a>', self.client.get("/wikkit").text)

        response = self.client.get("/account/signout")
        self.assertIn('data-signed-in="false"', response.text)
        shell = self.client.get("/wikkit").text
        self.assertIn('href="/account/signin">Sign in</a>', shell)
        self.assertNotIn('href="/account/signout">Sign out</a>', shell)
        self.assertEqual(
            self.client.get("/account/update", follow_redirects=False).headers["location"],
            "/account/signin",
        )

    def test_failed_sign_in_does_not_report_a_state_change(self) -> None:
        response = self.client.post("/account/validate", json={
            "email": self.user.email, "password": "wrong",
        })
        self.assertEqual(response.status_code, 401)
        self.assertNotIn("signed_in", response.json())

    def test_sign_in_with_existing_draft_selects_it_and_opens_editor(self) -> None:
        self.poster_store.unpurchased_ids.return_value = [11]
        response = self.sign_in()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["redirect"], "/layout/edit")
        self.poster_store.unpurchased_ids.assert_awaited_once_with(self.user.uid)
        self.assertEqual(self.session.data["poster_id"], 11)

    def test_sign_in_with_multiple_drafts_opens_list(self) -> None:
        self.poster_store.unpurchased_ids.return_value = [11, 12]
        self.session.data["poster_id"] = 11
        self.assertEqual(self.sign_in().json()["redirect"], "/posters/list")
        self.poster_store.get.assert_not_awaited()

    def test_sign_in_with_one_draft_overrides_existing_selection(self) -> None:
        self.poster_store.unpurchased_ids.return_value = [11]
        self.session.data["poster_id"] = 12
        self.assertEqual(self.sign_in().json()["redirect"], "/layout/edit")
        self.assertEqual(self.session.data["poster_id"], 11)

    def test_sign_in_with_only_purchased_poster_keeps_existing_resumption(self) -> None:
        self.session.data["poster_id"] = 12
        self.poster_store.get.return_value = posters.Poster(
            12, "Research", None, None, None, None, None, True, None,
            resumption="/posters/view?pid=12",
        )
        self.assertEqual(self.sign_in().json()["redirect"], "/posters/view?pid=12")

    def test_sign_in_preserves_pending_sharing_invitation(self) -> None:
        self.session.data["sharing_token"] = "invitation"
        self.poster_store.unpurchased_ids.return_value = [11, 12]
        self.assertEqual(self.sign_in().json()["redirect"], "/poster/share?token=invitation")
        self.poster_store.unpurchased_ids.assert_not_awaited()

    def test_sign_in_reports_draft_lookup_failure(self) -> None:
        self.poster_store.unpurchased_ids.side_effect = psycopg.OperationalError("unavailable")
        with self.assertLogs("routers.account", "ERROR"):
            self.assertEqual(self.sign_in().status_code, 503)

    def test_password_recovery_reports_signed_in_state(self) -> None:
        recovery = datetime.now(timezone.utc)
        self.user = users.User(
            7, "Ada", "ada", "ada@example.com", self.user.password,
            recovery, self.user.verified,
        )
        self.store.get.return_value = self.user
        self.store.set_password.return_value = self.user
        self.poster_store.unpurchased_ids.return_value = [11, 12]
        with patch.dict(os.environ, {"SECRET_KEY": SECRET}):
            token = users.link_token(users.RECOVERY_PURPOSE, self.user)
            response = self.client.get(
                "/account/recovered", params={"uid": self.user.uid, "token": token},
                follow_redirects=False,
            )
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/account/update")
        response = self.client.get(response.headers["location"])
        self.assertEqual(response.status_code, 200)
        self.assertIn('action="/account/update"', response.text)
        self.assertNotIn('name="current_password"', response.text)
        self.assertNotIn('action="/account/delete"', response.text)
        response = self.client.post("/account/update", json={"password": "difference"})
        self.assertEqual(response.status_code, 200)
        self.assertIs(response.json()["signed_in"], True)
        self.assertEqual(response.json()["redirect"], "/posters/list")
        self.assertEqual(self.client.cookies[NAME_COOKIE], self.user.name)

    def test_update_changes_password_and_offers_deletion(self) -> None:
        self.sign_in()
        markup = self.client.get("/account/update").text
        page = html.fromstring(markup)
        self.assertEqual(len(page.xpath('//form[@action="/account/update"]//input[@name="current_password"]')), 1)
        self.assertEqual(len(page.xpath('//form[@action="/account/update"]//input[@name="password"]')), 1)
        self.assertEqual(len(page.xpath('//form[@method="get" and @action="/account/delete"]//button[normalize-space()="Delete"]')), 1)

        with sync_playwright() as playwright, ExitStack() as stack:
            browser = playwright.chromium.launch()
            stack.callback(browser.close)
            browser_page = browser.new_page()
            browser_page.route("http://testserver/account/delete*", lambda route: route.fulfill(body="Delete account"))
            browser_page.set_content('<base href="http://testserver/">' + markup)
            browser_page.add_style_tag(path=str(ROOT / "static/css/main.css"))
            for width in (320, 900):
                browser_page.set_viewport_size({"width": width, "height": 800})
                geometry = browser_page.locator(".panel").evaluate("""panel => {
                    const button = panel.querySelector('button.danger').getBoundingClientRect();
                    const heading = panel.querySelector('h1').getBoundingClientRect();
                    const fields = panel.querySelector('.account-form').getBoundingClientRect();
                    const bounds = panel.getBoundingClientRect();
                    const style = getComputedStyle(panel);
                    return {
                        right: bounds.right - button.right,
                        top: button.top - bounds.top,
                        rightInset: parseFloat(style.borderRightWidth) + parseFloat(style.paddingRight),
                        topInset: parseFloat(style.borderTopWidth) + parseFloat(style.paddingTop),
                        headingRight: heading.right,
                        buttonLeft: button.left,
                        buttonBottom: button.bottom,
                        fieldsTop: fields.top,
                    };
                }""")
                self.assertAlmostEqual(geometry["right"], geometry["rightInset"], delta=1)
                self.assertAlmostEqual(geometry["top"], geometry["topInset"], delta=1)
                self.assertLessEqual(geometry["headingRight"], geometry["buttonLeft"])
                self.assertLessEqual(geometry["buttonBottom"], geometry["fieldsTop"])
            with browser_page.expect_navigation():
                browser_page.get_by_role("button", name="Delete", exact=True).click()
            self.assertEqual(urlsplit(browser_page.url).path, "/account/delete")

        response = self.client.post("/account/update", json={
            "current_password": "wrong", "password": "difference",
        })
        self.assertEqual(response.status_code, 403)
        self.store.set_password.assert_not_awaited()
        response = self.client.post("/account/update", json={
            "current_password": "analytical", "password": "difference",
        })
        self.assertTrue(response.json()["ok"])
        self.store.set_password.assert_awaited_once()

    def test_expired_recovery_grant_does_not_allow_update(self) -> None:
        self.session.data[account.RECOVERY_GRANT] = {
            "uid": self.user.uid, "recovery": datetime.now(timezone.utc) - timedelta(hours=2),
        }
        response = self.client.get("/account/update", follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/account/signin")
        response = self.client.post("/account/update", json={"password": "difference"})
        self.assertEqual(response.status_code, 401)
        self.store.set_password.assert_not_awaited()

    def test_account_deletion_reports_signed_out_state(self) -> None:
        self.sign_in()
        response = self.client.post("/account/delete", json={
            "email": self.user.email, "password": "analytical",
        })
        self.assertEqual(response.status_code, 200)
        self.assertIs(response.json()["signed_in"], False)
        self.assertIn('href="/account/signin">Sign in</a>', self.client.get("/wikkit").text)


@unittest.skipUnless(
    os.environ.get("TEST_DATABASE_URL") and os.environ.get("TEST_REDIS_URL"),
    "set TEST_DATABASE_URL and TEST_REDIS_URL for account integration tests",
)
class AccountFlowTests(unittest.TestCase):
    """End-to-end account flows against a dedicated test database (public schema)."""

    def setUp(self) -> None:
        dsn = os.environ["TEST_DATABASE_URL"]
        environment = patch.dict(os.environ, {
            "DATABASE_URL": dsn, "SECRET_KEY": SECRET, "MAIL_BACKEND": "console",
            "SESSION_COOKIE_SECURE": "false", "PUBLIC_BASE_URL": "http://testserver",
        })
        environment.start()
        self.addCleanup(environment.stop)
        store = patch.object(users, "_store", users.UserStore())
        store.start()
        self.addCleanup(store.stop)
        asyncio.run(users.store().get(-1))
        with psycopg.connect(dsn) as connection:
            connection.execute('TRUNCATE "user" CASCADE')
        mailer.outbox.clear()
        application = FastAPI(dependencies=[
            Depends(identity_context), Depends(memory_context, scope="function"),
        ])
        application.add_middleware(
            RedisSessionMiddleware,
            store=RedisSessionStore(SECRET, redis_url=os.environ["TEST_REDIS_URL"]),
            secure=False,
        )
        application.include_router(wikkit.router)
        application.include_router(account.router)
        self.client = TestClient(application)
        self.client.get("/account/register")  # establish a session

    def mailed_link(self) -> tuple[str, dict[str, str]]:
        body = mailer.outbox[-1].get_content()
        url = re.search(r"http://testserver\S+", body)
        assert url is not None
        parts = urlsplit(url.group(0))
        return parts.path, {key: values[0] for key, values in parse_qs(parts.query).items()}

    def register(self, username: str = "ada", email: str = "Ada@Example.com",
                 password: str = "analytical") -> dict[str, object]:
        with self.assertLogs("mailer", "WARNING"):
            response = self.client.post("/account/register", json={
                "username": username, "email": email, "password": password,
            })
        self.assertEqual(response.status_code, 200)
        return response.json()

    def confirm(self) -> None:
        path, query = self.mailed_link()
        self.assertEqual(path, "/account/confirmation")
        response = self.client.get(path, params=query)
        self.assertEqual(response.status_code, 200)

    def sign_in(self, email: str = "ada@example.com", password: str = "analytical"):
        return self.client.post("/account/validate", json={"email": email, "password": password})

    def test_registration_validates_fields(self) -> None:
        response = self.client.post("/account/register", json={
            "username": "a", "email": "nope", "password": "short",
        })
        self.assertEqual(response.status_code, 422)
        body = response.json()
        self.assertFalse(body["ok"])
        self.assertEqual(set(body["errors"]), {"username", "email", "password"})
        self.assertEqual(len(mailer.outbox), 0)

    def test_registration_uses_remembered_name_and_requires_unique_fields(self) -> None:
        self.client.cookies.set(NAME_COOKIE, "Ada%20Lovelace")
        body = self.register()
        self.assertTrue(body["ok"])
        self.assertIn("Ada Lovelace", body["say"])
        self.assertIn("Ada@Example.com", mailer.outbox[-1]["To"])
        response = self.client.post("/account/register", json={
            "username": "ADA", "email": "ada@example.com", "password": "analytical",
        })
        self.assertEqual(response.status_code, 409)
        body = response.json()
        self.assertFalse(body["ok"])
        self.assertEqual(set(body["errors"]), {"username", "email"})
        self.assertIn("email and username\nare already registered", body["say"])

    def test_confirmation_signs_in_once(self) -> None:
        self.assertEqual(
            self.client.get("/account/confirmation", follow_redirects=False).headers["location"],
            "/account/signin",
        )
        self.register()
        path, query = self.mailed_link()
        response = self.client.get(path, params=query, follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/account/confirmation")
        for _ in range(2):  # The landing page survives reloads.
            response = self.client.get("/account/confirmation")
            self.assertEqual(response.status_code, 200)
            self.assertIn("Congratulations, ada.", unescape(response.text))
            self.assertIn('data-signed-in="true"', response.text)
        self.assertEqual(
            self.client.get("/account", follow_redirects=False).headers["location"],
            "/account/update",
        )
        self.assertEqual(self.client.get(path, params=query).status_code, 400)
        self.assertEqual(self.client.get(path, params={**query, "token": "x"}).status_code, 400)

    def test_local_verify_consumes_confirmation_and_signs_in(self) -> None:
        self.register()
        path, query = self.mailed_link()
        self.client.app.include_router(system.router)
        client = TestClient(
            self.client.app, base_url="http://localhost", client=("127.0.0.1", 50000),
        )
        with patch.dict(os.environ, {"SYSTEM_VERIFY_ENABLED": "true"}):
            response = client.get("/system/verify?username=ADA", follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/account/confirmation")
        confirmation = client.get(response.headers["location"])
        self.assertEqual(confirmation.status_code, 200)
        self.assertIn('data-signed-in="true"', confirmation.text)
        self.assertEqual(self.client.get(path, params=query).status_code, 400)

    def test_unconfirmed_sign_in_resends_confirmation(self) -> None:
        self.register()
        with self.assertLogs("mailer", "WARNING"):
            response = self.sign_in()
        self.assertEqual(response.status_code, 403)
        self.assertEqual(len(mailer.outbox), 2)
        self.confirm()

    def test_sign_in_sign_out_and_wrong_password(self) -> None:
        self.register()
        self.confirm()
        self.client.get("/account/signout")
        response = self.sign_in(password="wrong password")
        self.assertEqual(response.status_code, 401)
        self.assertIn("don&rsquo;t recognize your email", response.json()["say"])
        self.client.cookies.set(NAME_COOKIE, "Ada")
        self.assertIn("I&rsquo;m sorry, Ada,", self.sign_in(password="wrong").json()["say"])
        response = self.sign_in(email="ADA@example.com")
        self.assertEqual(response.json(), {
            "ok": True, "redirect": "/conferences/find",
            "signed_in": True,
            "command": {"does": "clear-chat"},
            "say": response.json()["say"],
        })
        self.assertEqual(
            self.client.get("/account/signin", follow_redirects=False).headers["location"],
            "/conferences/find",
        )
        signout = self.client.get("/account/signout")
        self.assertIn('data-signed-in="false"', signout.text)
        self.assertEqual(
            self.client.get("/account/update", follow_redirects=False).headers["location"],
            "/account/signin",
        )

    def test_password_recovery_is_single_use_and_does_not_reveal_accounts(self) -> None:
        self.register()
        self.confirm()
        self.client.get("/account/signout")
        unknown = self.client.post("/account/recover", json={"email": "who@example.com"})
        self.assertTrue(unknown.json()["ok"])
        self.assertEqual(len(mailer.outbox), 1)
        with self.assertLogs("mailer", "WARNING"):
            known = self.client.post("/account/recover", json={"email": "ada@example.com"})
        self.assertEqual(
            unknown.json()["say"].replace("who@example.com", "ada@example.com"),
            known.json()["say"],
        )
        path, query = self.mailed_link()
        self.assertEqual(path, "/account/recovered")
        response = self.client.get(path, params=query, follow_redirects=False)
        self.assertEqual(response.headers["location"], "/account/update")
        page = self.client.get("/account/update")
        self.assertNotIn('name="current_password"', page.text)
        self.assertNotIn('action="/account/delete"', page.text)
        response = self.client.post("/account/update", json={"password": "difference"})
        self.assertTrue(response.json()["ok"])
        self.assertEqual(response.json()["redirect"], "/conferences/find")
        self.client.get("/account/signout")
        self.assertEqual(self.client.get(path, params=query).status_code, 400)
        self.assertEqual(self.sign_in().status_code, 401)
        self.assertTrue(self.sign_in(password="difference").json()["ok"])

    def test_signed_in_password_change_requires_current_password(self) -> None:
        self.register()
        self.confirm()
        self.assertIn('name="current_password"', self.client.get("/account/update").text)
        response = self.client.post("/account/update", json={
            "current_password": "wrong", "password": "difference",
        })
        self.assertEqual(response.status_code, 403)
        response = self.client.post("/account/update", json={
            "current_password": "analytical", "password": "difference",
        })
        self.assertTrue(response.json()["ok"])
        self.client.get("/account/signout")
        self.assertTrue(self.sign_in(password="difference").json()["ok"])

    def test_delete_requires_matching_credentials(self) -> None:
        self.register()
        self.confirm()
        user = asyncio.run(users.store().get_by_email("ada@example.com"))
        assert user is not None
        # User memory rows must not block deletion.
        asyncio.run(
            KVStore("user_memory", "user", foreign_key_value=user.uid).set("color", "gold")
        )
        response = self.client.post("/account/delete", json={
            "email": "ada@example.com", "password": "wrong",
        })
        self.assertEqual(response.status_code, 403)
        self.client.cookies.set(NAME_COOKIE, "Ada")
        response = self.client.post("/account/delete", json={
            "email": "ada@example.com", "password": "analytical",
        })
        self.assertTrue(response.json()["ok"])
        self.assertIn(f'{NAME_COOKIE}=""', response.headers["set-cookie"])
        self.assertIsNone(asyncio.run(users.store().get_by_email("ada@example.com")))
        self.assertEqual(
            self.client.get("/account", follow_redirects=False).headers["location"],
            "/account/signin",
        )


if __name__ == "__main__":
    unittest.main()
