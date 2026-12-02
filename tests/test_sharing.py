import asyncio
import os
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

from cryptography.fernet import Fernet
from fastapi import Depends, FastAPI, HTTPException
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
from lxml import html
from playwright.async_api import async_playwright
from starlette.requests import HTTPConnection

import content
import editing
import layout
import mailer
import posters
import sharing
import users
from routers import account, posters as poster_routes, sharing as routes
from tests import test_posters
from tests.test_posters import DRAFT

ROOT = Path(__file__).resolve().parent.parent


class SharingRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.uid = 7
        self.session = {}
        self.poster = DRAFT
        self.posters = AsyncMock()
        self.posters.get.side_effect = lambda uid, pid: self.poster
        self.posters.section_aliases.return_value = {}
        self.posters.content.return_value = ([("results", "<p>Results</p>")], [])
        self.posters.conference_details.return_value = ("", {})
        self.shares = AsyncMock()
        self.shares.people.return_value = []
        self.accounts = AsyncMock()
        self.recipient = users.User(
            8, "Grace", "grace", "grace@example.com", "hash", None, datetime.now(timezone.utc),
        )
        self.accounts.get_by_email.return_value = self.recipient
        self.invitation = sharing.Invitation(
            11, self.recipient.email, datetime.now(timezone.utc),
            datetime.now(timezone.utc) + timedelta(days=1),
        )
        self.shares.invite.return_value = self.invitation
        self.shares.valid.return_value = True
        self.shares.accept.return_value = True
        self.shares.permission.return_value = True
        for target, attribute, value in (
            (posters, "store", self.posters), (sharing, "store", self.shares),
            (users, "store", self.accounts), (editing, "_local", editing.LocalLeases()),
        ):
            mocked = patch.object(target, attribute, value if attribute == "_local" else lambda value=value: value)
            mocked.start()
            self.addCleanup(mocked.stop)
        mocked = patch.dict(os.environ, {
            "SHARING_ENCRYPTION_KEY": Fernet.generate_key().decode(), "PUBLIC_BASE_URL": "https://posters.test",
            "MAIL_BACKEND": "console", "MULTIPLE_SERVERS": "false", "MULTIUSER_TIMEOUT": "300",
        })
        mocked.start()
        self.addCleanup(mocked.stop)
        mocked = patch.object(layout, "balance_header_widths", AsyncMock(return_value={}))
        mocked.start()
        self.addCleanup(mocked.stop)

        async def identity(connection: HTTPConnection) -> None:
            connection.state.user_id = self.uid
            connection.state.user = {"user-name": "Ada", "email": "ada@example.com"}
            connection.scope["session"] = self.session

        app = FastAPI(dependencies=[Depends(identity), Depends(editing.request_lease)])
        app.include_router(routes.router)
        app.include_router(poster_routes.router)
        app.include_router(layout.router)
        app.include_router(account.router)
        self.client = TestClient(app)

    def test_owner_lists_and_permission_changes_are_protected(self) -> None:
        self.shares.people.return_value = [
            {"name": "alice", "email": "alice@example.com", "editor": False, "pending": False},
            {"name": "Bob", "email": "bob@example.com", "editor": True, "pending": True},
        ]
        page = self.client.get("/posters/sharing?pid=11")
        self.assertEqual(page.status_code, 200)
        document = html.fromstring(page.text)
        self.assertEqual(document.xpath('//ul[@data-editor="false"]/li/@data-email'), ["alice@example.com"])
        self.assertEqual(document.xpath('//ul[@data-editor="true"]/li/@data-email'), ["bob@example.com"])
        self.assertNotIn("Include recipients’ names", page.text)
        self.assertEqual(self.client.post("/posters/sharing", data={}).status_code, 415)
        self.assertEqual(self.client.post(
            "/posters/sharing", json={"pid": 11, "email": "bob@example.com", "editor": True},
            headers={"Origin": "https://evil.test"},
        ).status_code, 403)
        response = self.client.post(
            "/posters/sharing", json={"pid": 11, "email": "bob@example.com", "editor": True},
        )
        self.assertEqual(response.status_code, 200)
        self.shares.permission.assert_awaited_once_with(7, 11, "bob@example.com", True)
        self.poster = replace(DRAFT, owner=False)
        self.assertEqual(self.client.get("/posters/sharing?pid=11").status_code, 403)
        self.assertEqual(self.client.post(
            "/posters/sharing", json={"pid": 11, "email": "bob@example.com", "editor": True},
        ).status_code, 403)

    def test_revoke_succeeds_when_edit_lease_cleanup_fails(self) -> None:
        self.shares.revoke.return_value = True
        with patch.object(
            editing, "release", AsyncMock(side_effect=HTTPException(503, "Lease unavailable")),
        ) as release:
            response = self.client.post(
                "/posters/sharing/revoke",
                json={"pid": 11, "email": "grace@example.com"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ok": True})
        self.shares.revoke.assert_awaited_once_with(7, 11, "grace@example.com")
        release.assert_awaited_once_with(11, 8)

    def test_invites_are_deduplicated_encrypted_and_mail_failure_is_reported(self) -> None:
        payload = {
            "pid": 11, "emails": "Grace@example.com; grace@example.com",
            "message": "Please review this.", "expires": self.invitation.expires.isoformat(), "editor": True,
        }
        with patch.object(mailer, "send_email") as send:
            response = self.client.post("/posters/share", json=payload)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["sent"], ["grace@example.com"])
        self.shares.invite.assert_awaited_once_with(
            7, 11, "grace@example.com", "Please review this.", self.invitation.expires, True,
        )
        text = send.call_args.args[2]
        link = next(line for line in text.splitlines() if line.startswith("https://posters.test/"))
        invitation_token = parse_qs(urlsplit(link).query)["token"][0]
        self.assertNotIn("grace@example.com", invitation_token)
        self.assertEqual(sharing.decode(invitation_token), self.invitation)
        self.assertIn("Please review this.", text)
        with patch.object(mailer, "send_email", side_effect=OSError("SMTP unavailable")), self.assertLogs("routers.sharing"):
            response = self.client.post("/posters/share", json=payload)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["failed"], ["grace@example.com"])
        self.assertFalse(response.json()["ok"])
        for change in (
            {"emails": "bad-address"}, {"editor": 1}, {"expires": "2020-01-01T00:00:00Z"},
            {"expires": "2099-01-01T00:00:00"}, {"message": "x" * 10001},
        ):
            self.assertEqual(self.client.post("/posters/share", json=payload | change).status_code, 422)

    def test_accept_requires_invited_verified_account_and_continues_after_signin(self) -> None:
        invitation_token = sharing.token(self.invitation)
        self.uid = None
        self.accounts.get_by_email.return_value = None
        response = self.client.get("/poster/share", params={"token": invitation_token}, follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertTrue(response.headers["location"].startswith("/account/register?"))
        self.assertEqual(self.session["sharing_token"], invitation_token)
        self.shares.accept.assert_not_awaited()
        self.accounts.get_by_email.return_value = self.recipient
        response = self.client.get("/poster/share", params={"token": invitation_token}, follow_redirects=False)
        self.assertTrue(response.headers["location"].startswith("/account/signin?"))
        self.uid = 7
        self.assertEqual(self.client.get("/poster/share", params={"token": invitation_token}).status_code, 403)
        self.uid = 8
        request = HTTPConnection({
            "type": "http", "headers": [], "session": self.session, "state": {"user_id": 8},
        })
        self.assertEqual(
            asyncio.run(account.resumption_page(request)), "/poster/share?token=" + invitation_token,
        )
        response = self.client.get("/poster/share", params={"token": invitation_token}, follow_redirects=False)
        self.assertEqual(response.headers["location"], "/posters/list")
        self.shares.accept.assert_awaited_once_with(self.invitation, 8)
        self.assertNotIn("sharing_token", self.session)
        self.session["sharing_token"] = invitation_token
        self.shares.valid.return_value = False
        self.assertEqual(self.client.get("/poster/share", params={"token": invitation_token}).status_code, 400)
        self.assertNotIn("sharing_token", self.session)
        self.session["sharing_token"] = invitation_token
        self.assertEqual(self.client.get("/poster/share", params={"token": "tampered"}).status_code, 400)
        self.assertEqual(self.session["sharing_token"], invitation_token)

    def test_viewers_render_read_only_and_editors_contend_for_the_same_lease(self) -> None:
        self.poster = replace(DRAFT, owner=False, editor=False)
        response = self.client.get("/posters/view?pid=11")
        self.assertEqual(response.status_code, 200)
        document = html.fromstring(response.text)
        self.assertFalse(document.xpath('//*[@contenteditable="true"] | //*[@id="editor-controls"]'))
        self.assertEqual(document.find("body").get("data-read-only"), "true")
        response = self.client.post("/layout/content", json={
            "pid": 11, "section": "results", "content": "<p>Changed</p>",
        })
        self.assertEqual(response.status_code, 403)
        self.posters.save_section.assert_not_awaited()
        self.poster = replace(DRAFT, owner=False, editor=True)
        self.assertEqual(self.client.get("/layout/edit?pid=11").status_code, 200)
        self.uid = 8
        self.assertEqual(self.client.get("/layout/edit?pid=11").status_code, 423)
        response = self.client.post("/layout/content", json={
            "pid": 11, "section": "results", "content": "<p>Changed</p>",
        })
        self.assertEqual(response.status_code, 423)
        self.posters.save_section.assert_not_awaited()
        # Viewing is still allowed while a different user edits.
        self.assertEqual(self.client.get("/posters/view?pid=11").status_code, 200)


class LocalLeaseTests(unittest.IsolatedAsyncioTestCase):
    async def test_renewal_outage_does_not_block_requests_but_editing_still_fails_closed(self) -> None:
        reached_edit = asyncio.Event()

        async def identity(connection: HTTPConnection) -> None:
            connection.state.user_id = 7
            connection.scope["session"] = {"editing_pid": 11}

        app = FastAPI(dependencies=[Depends(identity), Depends(editing.request_lease)])

        @app.get("/read")
        async def read() -> dict:
            return {"ok": True}

        @app.get("/edit")
        async def edit(request: HTTPConnection) -> dict:
            reached_edit.set()
            await editing.require(request, 11, 7)
            return {"ok": True}

        store = AsyncMock()
        store.get.return_value = DRAFT
        failure = HTTPException(503, "Lease service unavailable")
        with patch.object(posters, "store", return_value=store), patch.object(
            editing, "touch", AsyncMock(side_effect=failure),
        ), patch.dict(os.environ, {"MULTIPLE_SERVERS": "false"}):
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                self.assertEqual((await client.get("/read")).status_code, 200)
                self.assertEqual((await client.get("/edit")).status_code, 503)
        self.assertTrue(reached_edit.is_set())

    async def test_atomic_acquisition_renewal_expiry_and_independent_posters(self) -> None:
        clock = [0.0]
        leases = editing.LocalLeases(timer=lambda: clock[0])
        with patch.dict(os.environ, {"MULTIUSER_TIMEOUT": "300"}):
            results = await asyncio.gather(*(leases.touch(11, uid, acquire=True) for uid in range(1, 21)))
            self.assertEqual(sum(results), 1)
            self.assertTrue(await leases.touch(12, 2, acquire=True))
            clock[0] = 250
            self.assertTrue(await leases.touch(11, 1, acquire=True))
            clock[0] = 301
            self.assertFalse(await leases.touch(11, 2, acquire=True))
            clock[0] = 551
            self.assertTrue(await leases.touch(11, 2, acquire=True))
            self.assertFalse(await leases.touch(11, 1, acquire=False))
            await leases.release(11, 1)
            self.assertFalse(await leases.touch(11, 1, acquire=True))
            await leases.release(11, 2)
            self.assertTrue(await leases.touch(11, 1, acquire=True))

    async def test_multi_server_configuration_fails_closed(self) -> None:
        with patch.dict(os.environ, {"MULTIPLE_SERVERS": "YES", "MEMORYSTORE_REDIS_URL": ""}):
            with self.assertLogs("editing"), self.assertRaises(HTTPException) as caught:
                await editing.touch(11, 7, acquire=True)
            self.assertEqual(caught.exception.status_code, 503)

    async def test_requests_renew_the_lease_and_long_edits_keep_it_alive(self) -> None:
        sessions = {7: {}, 8: {}}
        finished = asyncio.Event()

        async def identity(connection: HTTPConnection) -> None:
            uid = int(connection.headers["x-test-user"])
            connection.state.user_id = uid
            connection.scope["session"] = sessions[uid]

        app = FastAPI(dependencies=[Depends(identity), Depends(editing.request_lease)])

        @app.get("/edit")
        async def edit(request: HTTPConnection, delay: float = 0) -> dict:
            await editing.require(request, 11, request.state.user_id)
            await asyncio.sleep(delay)
            finished.set()
            return {"ok": True}

        @app.get("/other")
        async def other() -> dict:
            return {"ok": True}

        clock = [0.0]
        store = AsyncMock()
        store.get.return_value = DRAFT
        leases = editing.LocalLeases(timer=lambda: clock[0])
        with patch.object(editing, "_local", leases), patch.object(posters, "store", return_value=store), \
                patch.dict(os.environ, {"MULTIPLE_SERVERS": "false", "MULTIUSER_TIMEOUT": "1"}):
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                self.assertEqual((await client.get("/edit", headers={"x-test-user": "7"})).status_code, 200)
                clock[0] = 0.9
                self.assertEqual((await client.get("/other", headers={"x-test-user": "7"})).status_code, 200)
                clock[0] = 1.1
                self.assertEqual((await client.get("/edit", headers={"x-test-user": "8"})).status_code, 423)
                # The fake clock advances past the lease's old expiry during a real request.
                active = asyncio.create_task(client.get("/edit?delay=1.2", headers={"x-test-user": "7"}))
                await asyncio.sleep(.2)
                clock[0] = 1.8
                await asyncio.sleep(.2)
                clock[0] = 2.2
                self.assertEqual((await client.get("/edit", headers={"x-test-user": "8"})).status_code, 423)
                self.assertEqual((await active).status_code, 200)
                store.get.return_value = replace(DRAFT, owner=False, editor=False)
                await client.get("/other", headers={"x-test-user": "7"})
                self.assertNotIn("editing_pid", sessions[7])
                self.assertTrue(await leases.touch(11, 8, acquire=True))
                for failure, status in (
                    (False, 423), (HTTPException(503, "Lease service unavailable"), 503),
                ):
                    with self.subTest(status=status):
                        sessions[7].clear()
                        finished.clear()
                        with patch.object(editing, "touch", AsyncMock(side_effect=[True, failure])):
                            response = await client.get("/edit?delay=1.2", headers={"x-test-user": "7"})
                        self.assertEqual(response.status_code, status)
                        self.assertFalse(finished.is_set())


@unittest.skipUnless(os.environ.get("TEST_REDIS_URL"), "Set TEST_REDIS_URL for isolated Redis lease tests")
class RedisLeaseTests(unittest.IsolatedAsyncioTestCase):
    async def test_separate_instances_compete_renew_and_expire_atomically(self) -> None:
        import secrets
        from redis.asyncio import Redis

        pid = secrets.randbits(64)
        url = os.environ["TEST_REDIS_URL"]
        first, second = editing.RedisLeases(url), editing.RedisLeases(url)
        with patch.dict(os.environ, {"MULTIUSER_TIMEOUT": "1"}):
            try:
                results = await asyncio.gather(
                    first.touch(pid, 7, acquire=True), second.touch(pid, 8, acquire=True),
                )
                self.assertEqual(sum(results), 1)
                uid = 7 if results[0] else 8
                self.assertTrue(await second.touch(pid, uid, acquire=False))
                async with Redis.from_url(url) as connection:
                    self.assertGreater(await connection.pttl(f"presto:editing:{pid}"), 500)
                await asyncio.sleep(1.05)
                self.assertTrue(await first.touch(pid, 9, acquire=True))
                await second.release(pid, uid)
                self.assertFalse(await first.touch(pid, uid, acquire=True))
            finally:
                await first.release(pid, 9)


class SharingStoreUnitTests(unittest.IsolatedAsyncioTestCase):
    async def test_accept_locks_user_then_poster_then_invitation(self) -> None:
        invitation = sharing.Invitation(
            11, "grace@example.com", datetime.now(timezone.utc),
            datetime.now(timezone.utc) + timedelta(days=1),
        )
        connection = AsyncMock()
        cursors = [AsyncMock() for _ in range(5)]
        for cursor, row in zip(cursors, [(8,), (11,), (True,), None, None]):
            cursor.fetchone.return_value = row
        connection.execute.side_effect = cursors
        store = sharing.SharingStore()

        with patch.object(store, "_connect", AsyncMock(return_value=connection)):
            self.assertTrue(await store.accept(invitation, 8))

        statements = [call.args[0] for call in connection.execute.await_args_list]
        self.assertIn('FROM "user"', statements[0])
        self.assertIn("FOR UPDATE", statements[0])
        self.assertIn("FROM poster", statements[1])
        self.assertIn("FOR KEY SHARE", statements[1])
        self.assertIn("FOR UPDATE OF s", statements[2])


@unittest.skipUnless(os.environ.get("POSTERS_TEST_DATABASE_URL"), "Set POSTERS_TEST_DATABASE_URL for isolated PostgreSQL tests")
class SharingDatabaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        test_posters.PosterDatabaseTests.setUpClass.__func__(cls)
        cls.shares = sharing.SharingStore("POSTERS_TEST_DATABASE_URL", cls.schema)
        cls.sources = content.SourceStore("POSTERS_TEST_DATABASE_URL", cls.schema)

    @classmethod
    def cleanup_schema(cls) -> None:
        test_posters.PosterDatabaseTests.cleanup_schema.__func__(cls)

    def setUp(self) -> None:
        test_posters.PosterDatabaseTests.setUp(self)
        self.pid = test_posters.PosterDatabaseTests.create(self, "Research")
        self.connection.execute('UPDATE "user" SET verified = now()')

    def grant(self, editor: int) -> None:
        self.connection.execute(
            "INSERT INTO userposter (uid, pid, editor) VALUES (8, %s, %s) "
            "ON CONFLICT (uid, pid) DO UPDATE SET editor = excluded.editor", (self.pid, editor),
        )

    def test_shared_reads_edits_revocation_and_owner_only_actions(self) -> None:
        pid = self.pid
        self.connection.execute(
            "INSERT INTO source (pid, kind, text, size, filename, mimetype) "
            "VALUES (%s, 'text', 'Shared source text', 18, 'source.txt', 'text/plain')", (pid,),
        )
        self.assertIsNone(asyncio.run(self.store.get(8, pid)))
        self.assertEqual(asyncio.run(self.sources.list_sources(8, pid)), [])
        self.grant(0)
        poster = asyncio.run(self.store.get(8, pid))
        self.assertFalse(poster.owner)
        self.assertFalse(poster.editor)
        self.assertEqual([p.pid for p in asyncio.run(self.store.list(8))], [pid])
        self.assertEqual([s.filename for s in asyncio.run(self.sources.list_sources(8, pid))], ["source.txt"])
        self.assertEqual(asyncio.run(self.sources.source_text(8, pid)).text, "Shared source text")
        self.assertFalse(asyncio.run(self.store.save_section(8, pid, "results", "Not allowed")))
        self.grant(1)
        self.assertTrue(asyncio.run(self.store.get(8, pid)).editor)
        self.assertTrue(asyncio.run(self.store.save_section(8, pid, "results", "Shared result")))
        sections, _ = asyncio.run(self.store.content(8, pid))
        self.assertEqual(dict(sections)["results"], "Shared result")
        self.assertTrue(asyncio.run(self.store.set_font_sizing(8, pid, "title", 1.1)))
        self.assertEqual(asyncio.run(self.store.get(7, pid)).font_sizes.title, 1.1)
        self.assertFalse(asyncio.run(self.store.delete(8, pid)))
        self.assertFalse(asyncio.run(self.store.purchase(8, pid, 10, "forbidden")))
        self.assertIsNone(asyncio.run(self.store.unpurchased(8)))
        asyncio.run(self.shares.permission(7, pid, "grace@example.com", False))
        self.assertFalse(asyncio.run(self.store.get(8, pid)).editor)
        self.assertFalse(asyncio.run(self.store.set_font_sizing(8, pid, "title", 1.2)))
        self.connection.execute("DELETE FROM userposter WHERE uid = 8 AND pid = %s", (pid,))
        self.assertIsNone(asyncio.run(self.store.get(8, pid)))
        self.assertEqual(asyncio.run(self.store.content(8, pid)), ([], []))
        self.assertEqual(asyncio.run(self.sources.list_sources(8, pid)), [])

    def test_invitation_expiration_is_not_an_access_expiration(self) -> None:
        expires = datetime.now(timezone.utc) + timedelta(days=1)
        invitation = asyncio.run(self.shares.invite(7, self.pid, "grace@example.com", "Review", expires, True))
        self.assertIsNotNone(invitation)
        self.assertIsNone(asyncio.run(self.shares.invite(8, self.pid, "ada@example.com", "", expires, True)))
        self.assertFalse(asyncio.run(self.shares.accept(invitation, 7)))
        self.assertTrue(asyncio.run(self.shares.accept(invitation, 8)))
        asyncio.run(self.shares.permission(7, self.pid, "grace@example.com", False))
        self.assertTrue(asyncio.run(self.shares.accept(invitation, 8)))
        self.assertFalse(asyncio.run(self.store.get(8, self.pid)).editor)
        self.connection.execute("UPDATE sharing SET expires = now() - interval '1 second'")
        self.assertFalse(asyncio.run(self.shares.valid(invitation)))
        self.assertFalse(asyncio.run(self.shares.accept(invitation, 8)))
        self.assertIsNotNone(asyncio.run(self.store.get(8, self.pid)))

    def test_lists_are_disjoint_sorted_and_pending_privileges_can_change(self) -> None:
        self.grant(1)
        self.connection.execute("""
            INSERT INTO "user" (uid, name, username, email, password, pwd_updated, created, updated)
            VALUES (9, 'alice', 'alice', 'alice@example.com', 'hash', now(), now(), now())
        """)
        expires = datetime.now(timezone.utc) + timedelta(days=1)
        for email in ("grace@example.com", "alice@example.com", "ZED@example.com"):
            asyncio.run(self.shares.invite(7, self.pid, email.lower(), "", expires, False))
        people = asyncio.run(self.shares.people(7, self.pid))
        self.assertEqual([p["name"] for p in people], ["alice", "Grace", "zed@example.com"])
        self.assertEqual(sum(p["email"] == "grace@example.com" for p in people), 1)
        self.assertTrue(next(p for p in people if p["email"] == "grace@example.com")["editor"])
        self.assertFalse(asyncio.run(self.shares.permission(8, self.pid, "alice@example.com", True)))
        self.assertTrue(asyncio.run(self.shares.permission(7, self.pid, "alice@example.com", True)))
        self.assertIsNone(asyncio.run(self.store.get(9, self.pid)))

    def test_purchased_shared_posters_remain_read_only(self) -> None:
        self.grant(1)
        test_posters.PosterDatabaseTests.purchase(self, self.pid)
        self.assertTrue(asyncio.run(self.store.get(8, self.pid)).purchased)
        self.assertFalse(asyncio.run(self.store.save_section(8, self.pid, "results", "Locked")))
        self.assertFalse(asyncio.run(self.store.unprint(8, self.pid)))


class SharingBrowserTests(unittest.IsolatedAsyncioTestCase):
    async def test_drag_and_keyboard_moves_save_then_sort_without_duplicates(self) -> None:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            try:
                page = await browser.new_page()
                await page.set_content("""
                    <form id="sharing-form" data-pid="11">
                      <button type="button" id="sharing-cancel">Cancel</button>
                      <input type="datetime-local" name="expires">
                      <button type="submit">Send</button>
                    </form>
                    <p id="sharing-status"></p>
                    <button type="button" id="sharing-delete" disabled>Delete</button>
                    <ul class="sharing-list" data-editor="false">
                      <li draggable="true" data-email="bob@example.com" data-name="Bob">
                        Bob<button class="sharing-move">Move</button></li>
                    </ul>
                    <ul class="sharing-list" data-editor="true">
                      <li draggable="true" data-email="zoe@example.com" data-name="zoe">
                        zoe<button class="sharing-move">Move</button></li>
                      <li draggable="true" data-email="alice@example.com" data-name="alice">
                        alice<button class="sharing-move">Move</button></li>
                    </ul>
                """)
                await page.evaluate("""() => {
                    window.saved = [];
                    window.backCalls = 0;
                    Object.defineProperty(window.history, "back", {
                        configurable: true, value: () => backCalls++,
                    });
                    window.fetch = async (url, options) => {
                        saved.push({url, data: JSON.parse(options.body)});
                        return {ok: true, json: async () => ({ok: true})};
                    };
                }""")
                await page.add_script_tag(path=str(ROOT / "static/javascript/pages/posters-sharing.js"))
                item = page.locator('[data-email="bob@example.com"]')
                await item.drag_to(page.locator('.sharing-list[data-editor="true"]'))
                await page.wait_for_function("document.getElementById('sharing-status').textContent === 'Sharing privilege saved.'")
                self.assertEqual(
                    await page.locator('.sharing-list[data-editor="true"] > li').evaluate_all(
                        "items => items.map(item => item.dataset.name)",
                    ), ["alice", "Bob", "zoe"],
                )
                self.assertEqual(await page.locator('[data-email="bob@example.com"]').count(), 1)
                self.assertEqual(
                    await item.locator("button").text_content(), "Move to Can view only",
                )
                await item.locator("button").focus()
                await page.keyboard.press("Enter")
                await page.wait_for_function("window.saved.length === 2")
                self.assertEqual(await page.evaluate("window.saved"), [
                    {"url": "/posters/sharing", "data": {"pid": 11, "email": "bob@example.com", "editor": True}},
                    {"url": "/posters/sharing", "data": {"pid": 11, "email": "bob@example.com", "editor": False}},
                ])
                self.assertEqual(
                    await item.locator("button").text_content(), "Move to Can view or edit",
                )
                await page.evaluate("""() => {
                    window.fetch = async () => ({ok: false, json: async () => ({detail: "Save failed"})});
                }""")
                await item.locator("button").click()
                await page.wait_for_function("document.getElementById('sharing-status').textContent === 'Save failed'")
                self.assertEqual(await page.locator('.sharing-list[data-editor="false"] > li').count(), 1)
                await page.locator("#sharing-cancel").click()
                self.assertEqual(await page.evaluate("backCalls"), 1)
            finally:
                await browser.close()

    async def test_delete_retries_and_removes_the_captured_recipient(self) -> None:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            try:
                page = await browser.new_page()
                await page.set_content("""
                    <form id="sharing-form" data-pid="11">
                      <input type="datetime-local" name="expires">
                      <button type="submit">Send</button>
                    </form>
                    <p id="sharing-status"></p>
                    <button type="button" id="sharing-delete" disabled>Delete</button>
                    <ul class="sharing-list" data-editor="false">
                      <li data-email="alice@example.com" data-name="Alice">Alice</li>
                    </ul>
                    <ul class="sharing-list" data-editor="true">
                      <li data-email="bob@example.com" data-name="Bob">Bob</li>
                    </ul>
                """)
                await page.evaluate("""() => {
                    window.fetch = async () => ({
                        ok: false, json: async () => ({detail: "Revoke failed"}),
                    });
                }""")
                await page.add_script_tag(path=str(ROOT / "static/javascript/pages/posters-sharing.js"))
                alice = page.locator('[data-email="alice@example.com"]')
                bob = page.locator('[data-email="bob@example.com"]')
                delete = page.locator("#sharing-delete")
                await alice.click()
                self.assertTrue(await delete.is_enabled())
                await delete.click()
                await page.wait_for_function(
                    "document.getElementById('sharing-status').textContent === 'Revoke failed'",
                )
                self.assertTrue(await delete.is_enabled())
                self.assertEqual(await alice.count(), 1)

                await page.evaluate("""() => {
                    window.fetch = async () => new Promise(resolve => {
                        window.finishRevoke = () => resolve({
                            ok: true, json: async () => ({ok: true}),
                        });
                    });
                }""")
                await delete.click()
                await page.wait_for_function("typeof window.finishRevoke === 'function'")
                await bob.click()
                await page.evaluate("window.finishRevoke()")
                await page.wait_for_function(
                    "document.getElementById('sharing-status').textContent === 'Sharing access deleted.'",
                )
                self.assertEqual(await alice.count(), 0)
                self.assertEqual(await bob.count(), 1)
                self.assertTrue(await delete.is_enabled())
            finally:
                await browser.close()
