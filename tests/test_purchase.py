import hashlib
import os
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import ANY, AsyncMock, patch

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from lxml import html
from playwright.async_api import Browser, Error as PlaywrightError, Page, async_playwright
import pypdfium2
from starlette.requests import HTTPConnection

import layout
import poster_rendering
import posters
from routers import account, system
from routers import posters as poster_routes


DRAFT = posters.Poster(11, "Research", None, 36, 48, None, None, False, None, units="in")
PURCHASED = replace(DRAFT, purchased=True)


class PurchaseRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.session = {"poster_id": 11}
        self.store = AsyncMock()
        self.store.get.return_value = DRAFT
        self.store.purchase.return_value = True
        self.store.record_download.return_value = True
        self.store.download_retry_at.return_value = None
        self.store_patch = patch.object(posters, "store", return_value=self.store)
        self.store_patch.start()
        self.addCleanup(self.store_patch.stop)

        async def identity(connection: HTTPConnection) -> None:
            connection.state.user_id = 7
            connection.state.user = {"user-name": "Ada"}
            connection.scope["session"] = self.session

        application = FastAPI(dependencies=[Depends(identity)])
        application.include_router(account.router)
        application.include_router(system.router)
        self.client = TestClient(
            application,
            base_url="http://localhost",
            client=("127.0.0.1", 50000),
        )

    def test_purchase_page_offers_credit_and_pricing(self) -> None:
        response = self.client.get("/account/purchase")
        self.assertEqual(response.status_code, 200)
        self.assertIn("Use one purchased poster credit", response.text)
        self.assertIn('href="/wikkit/pricing"', response.text)
        self.assertIn('id="buy-poster"', response.text)

    def test_confirmed_purchase_uses_a_credit(self) -> None:
        response = self.client.post("/account/purchase", json={"pid": 11})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ok": True, "redirect": "/layout/edit"})
        self.store.purchase.assert_awaited_once_with(7, 11, Decimal("0"), ANY)
        self.assertEqual(self.session["poster_id"], 11)
        self.assertEqual(self.session["purchase_download"], 11)

    def test_purchase_requires_credit(self) -> None:
        self.store.purchase.return_value = False
        response = self.client.post("/account/purchase", json={"pid": 11})
        self.assertEqual(response.status_code, 409)
        self.assertIn("poster credit", response.json()["detail"])
        self.assertNotIn("purchase_download", self.session)

    def test_repeat_purchase_is_idempotent(self) -> None:
        self.store.get.return_value = PURCHASED
        with patch.dict(os.environ, {}, clear=True):
            response = self.client.post("/account/purchase", json={"pid": 11})
        self.assertEqual(response.status_code, 200)
        self.store.purchase.assert_not_awaited()

    def test_download_renders_pdf_and_records_download_hash(self) -> None:
        self.store.get.return_value = PURCHASED
        layout = AsyncMock(return_value="<html><body>saved editor layout</body></html>")
        with (
            patch.object(account.layout_routes, "layout", layout),
            patch.object(poster_rendering, "poster_pdf", new=AsyncMock(return_value=b"%PDF-test")),
        ):
            response = self.client.get("/account/download")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"%PDF-test")
        self.assertEqual(response.headers["content-type"], "application/pdf")
        self.assertEqual(response.headers["content-disposition"], 'attachment; filename="poster-11.pdf"')
        layout.assert_awaited_once_with("arena", 11, uid=7, request=ANY)
        self.store.record_download.assert_awaited_once_with(
            7, 11, hashlib.sha256(b"%PDF-test").hexdigest(), 1
        )

    def test_cooldown_notifies_user_and_prevents_rendering(self) -> None:
        self.store.get.return_value = PURCHASED
        self.store.download_retry_at.return_value = datetime.now(timezone.utc) + timedelta(seconds=90)
        with (
            patch.object(account, "PRINT_INTERVAL", 2),
            patch.dict(os.environ, {"PRINT_INTERVAL_THRESHOLD": "3"}),
        ):
            with patch.object(account.layout_routes, "layout", AsyncMock()) as layout:
                response = self.client.get("/account/download")
        self.assertEqual(response.status_code, 429)
        self.assertIn("Ada, you have to wait two minutes, or until ", response.json()["say"])
        self.assertIn("UTC", response.json()["say"])
        self.assertGreater(int(response.headers["retry-after"]), 0)
        layout.assert_not_awaited()
        self.store.record_download.assert_not_awaited()

    def test_cooldown_hides_time_at_threshold_and_handles_render_race(self) -> None:
        self.store.get.return_value = PURCHASED
        self.store.record_download.side_effect = posters.DownloadCooldown(
            datetime.now(timezone.utc) + timedelta(seconds=30),
        )
        with (
            patch.object(account, "PRINT_INTERVAL", 3),
            patch.dict(os.environ, {"PRINT_INTERVAL_THRESHOLD": "3"}),
            patch.object(account.layout_routes, "layout", AsyncMock(return_value="<html></html>")),
            patch.object(poster_rendering, "poster_pdf", AsyncMock(return_value=b"%PDF-test")),
        ):
            response = self.client.get("/account/download")
        self.assertEqual(response.status_code, 429)
        self.assertIn("wait one minute before", response.json()["say"])
        self.assertNotIn("until", response.json()["say"])

    def test_browser_navigation_during_cooldown_redirects_to_wikkit(self) -> None:
        self.store.get.return_value = PURCHASED
        self.store.download_retry_at.return_value = datetime.now(timezone.utc) + timedelta(seconds=30)
        response = self.client.get(
            "/account/download?pid=11", headers={"Accept": "text/html"}, follow_redirects=False,
        )
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/posters/list?download=11")

    def test_invalid_cooldown_settings_fail_explicitly(self) -> None:
        self.store.get.return_value = PURCHASED
        with patch.object(account, "PRINT_INTERVAL", 0):
            response = self.client.get("/account/download")
        self.assertEqual(response.status_code, 503)

    def test_unpurchased_poster_cannot_be_downloaded(self) -> None:
        self.store.get.return_value = replace(DRAFT, pid=12)
        with patch.dict(os.environ, {"POSTER_PRICE": "12.50"}):
            response = self.client.get("/account/download?pid=12")
        self.assertEqual(response.status_code, 200)
        self.assertIn('id="buy-poster"', response.text)
        self.assertIn('data-pid="12"', response.text)
        self.assertEqual(self.session["poster_id"], 12)
        self.store.purchase.assert_not_awaited()
        self.store.record_download.assert_not_awaited()

    def test_pdf_request_for_reversed_purchase_requires_checkout(self) -> None:
        response = self.client.get("/account/download?pid=11", headers={"Accept": "application/pdf"})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["redirect"], "/account/download?pid=11")
        self.store.purchase.assert_not_awaited()
        self.store.record_download.assert_not_awaited()

    def test_unprint_reverses_only_selected_owned_poster_and_clears_pending_download(self) -> None:
        self.session["purchase_download"] = 11
        self.store.unprint.return_value = True
        response = self.client.post("/system/unprint", json={"pid": 99})
        self.assertEqual(response.json(), {"ok": True, "redirect": "/layout/edit"})
        self.store.unprint.assert_awaited_once_with(7, 11)
        self.assertNotIn("purchase_download", self.session)

    def test_unprint_requires_selected_purchase_and_same_origin_json(self) -> None:
        self.store.unprint.return_value = False
        self.assertEqual(self.client.post("/system/unprint", json={}).status_code, 409)
        self.assertEqual(self.client.get("/system/unprint").status_code, 405)
        self.assertEqual(self.client.post("/system/unprint", content="").status_code, 415)
        self.assertEqual(self.client.post(
            "/system/unprint", json={}, headers={"Origin": "https://other.test"},
        ).status_code, 403)
        self.session.clear()
        self.assertEqual(self.client.post("/system/unprint", json={}).status_code, 409)

    def test_local_unpurchase_requires_no_auth_or_json_body(self) -> None:
        self.store.unpurchase_last.return_value = (11, 7)
        with patch.dict(os.environ, {"SYSTEM_PURGE_ENABLED": "true"}):
            response = self.client.post("/system/unpurchase")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {"ok": True, "pid": 11, "uid": 7, "redirect": "/layout/edit"},
        )
        self.store.unpurchase_last.assert_awaited_once_with()


class PurchaseBrowserAndPdfTests(unittest.IsolatedAsyncioTestCase):
    async def test_list_buy_uses_selected_draft_and_editor_confirmation(self) -> None:
        session = {"poster_id": 99}
        store = AsyncMock()
        store.list.return_value = [DRAFT, replace(DRAFT, pid=13, name="Second"), replace(PURCHASED, pid=12)]
        store.get.side_effect = lambda uid, pid: replace(DRAFT, pid=pid)

        async def identity(connection: HTTPConnection) -> None:
            connection.state.user_id = 7
            connection.state.user = {"user-name": "Ada <img src=x>"}
            connection.scope["session"] = session

        application = FastAPI(dependencies=[Depends(identity)])
        application.include_router(poster_routes.router)
        application.include_router(account.router)
        with (
            patch.object(posters, "store", return_value=store),
            patch.dict(os.environ, {"POSTER_PRICE": "12.50"}),
            TestClient(application) as client,
        ):
            response = client.get("/posters/list")
            document = html.fromstring(response.text)
            items = html.tostring(document.xpath('//*[contains(@class, "poster-items")]')[0], encoding="unicode")
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch()
                try:
                    page = await browser.new_page(viewport={"width": 1280, "height": 900})

                    async def serve(route):
                        path = route.request.url.split("https://presto.test", 1)[1]
                        if path == "/posters/list":
                            await route.fulfill(content_type="text/html", body="<html></html>")
                        else:
                            result = client.get(path)
                            await route.fulfill(
                                status=result.status_code, headers=dict(result.headers), body=result.content,
                            )

                    await page.route("https://presto.test/**", serve)
                    await page.goto("https://presto.test/posters/list")
                    await page.set_content(
                        '<body class="wikkit-page" data-user-name="Ada &lt;img src=x&gt;">'
                        '<button data-new-poster>New</button><p class="poster-message"></p>'
                        '<div id="chatlog"></div>' + items + '</body>',
                    )
                    for stylesheet in ("main.css", "router.css", "pages/posters-list.css"):
                        await page.add_style_tag(path=str(poster_rendering.ROOT / "static/css" / stylesheet))
                    await page.evaluate("""() => {
                        window.messages = [];
                        window.wikkit = {
                            say: text => {
                                messages.push(text);
                                document.getElementById("chatlog").innerHTML = text;
                            },
                            requestResponse: () => new Promise(resolve => { window.answer = resolve; }),
                        };
                        document.getElementById("chatlog").addEventListener("click", event => {
                            if (event.target.dataset.sends) window.answer(event.target.dataset.sends);
                        });
                    }""")
                    await page.add_script_tag(path=str(poster_rendering.ROOT / "static/javascript/poster-download.js"))
                    await page.add_script_tag(path=str(poster_rendering.ROOT / "static/javascript/posters/router.js"))
                    for width in (320, 1280):
                        await page.set_viewport_size({"width": width, "height": 900})
                        for mode in ("list", "grid"):
                            await page.locator(".poster-items").evaluate(
                                "(element, mode) => { element.className = 'poster-items ' + mode; }", mode,
                            )
                            cards = [await page.locator(f'[data-poster-id="{pid}"]').bounding_box()
                                     for pid in (11, 13, 12)]
                            for card_bounds in cards:
                                self.assertAlmostEqual(card_bounds["width"], 320, delta=0.1)
                            if width == 1280:
                                for left, right in zip(cards, cards[1:]):
                                    self.assertAlmostEqual(right["x"] - (left["x"] + left["width"]), 20, delta=0.1)
                                    self.assertEqual(left["y"], right["y"])
                            else:
                                self.assertGreater(cards[1]["y"], cards[0]["y"])
                            for pid in (11, 12):
                                card = page.locator(f'[data-poster-id="{pid}"]')
                                bounds = await card.bounding_box()
                                buttons = card.locator(".poster-actions button")
                                first = await buttons.first.bounding_box()
                                last = await buttons.last.bounding_box()
                                self.assertAlmostEqual((first["x"] + last["x"] + last["width"]) / 2,
                                                       bounds["x"] + bounds["width"] / 2, delta=0.1)
                            unpurchased = page.locator('[data-poster-id="11"] .poster-unpurchased')
                            self.assertEqual(await unpurchased.evaluate(
                                "element => getComputedStyle(element).fontStyle",
                            ), "italic")
                            text_bounds = await unpurchased.evaluate("""element => {
                                const range = document.createRange();
                                range.selectNodeContents(element);
                                const rect = range.getBoundingClientRect();
                                return {x: rect.x, width: rect.width};
                            }""")
                            self.assertAlmostEqual(text_bounds["x"] + text_bounds["width"] / 2,
                                                   cards[0]["x"] + cards[0]["width"] / 2, delta=0.1)
                            for pid in (11, 13):
                                card = page.locator(f'[data-poster-id="{pid}"]')
                                bounds = await card.bounding_box()
                                thumbnail = await card.locator(".poster-thumbnail").bounding_box()
                                self.assertAlmostEqual(thumbnail["x"] + thumbnail["width"] / 2,
                                                       bounds["x"] + bounds["width"] / 2, delta=0.1)
                                share = await card.locator("[data-share-poster]").bounding_box()
                                delete = await card.locator("[data-delete-poster]").bounding_box()
                                buy = await card.locator("[data-buy-poster]").bounding_box()
                                self.assertAlmostEqual(delete["x"] - (share["x"] + share["width"]), 10, delta=0.1)
                                self.assertAlmostEqual(buy["x"] - (delete["x"] + delete["width"]), 20, delta=0.1)
                                self.assertEqual(share["y"], delete["y"])
                                self.assertEqual(delete["y"], buy["y"])

                    await page.locator('[data-buy-poster="11"]').click()
                    self.assertTrue(await page.locator('[data-buy-poster="13"]').is_disabled())
                    self.assertTrue(await page.locator('[data-delete-poster="11"]').is_disabled())
                    self.assertEqual(await page.locator("#chatlog button").all_text_contents(),
                                     ["I'm Ready to Download", "My Poster Isn't Finished"])
                    self.assertIn("Ada &lt;img src=x&gt;, are you ready to purchase",
                                  (await page.evaluate("messages"))[0])
                    style = """button => {
                        const css = getComputedStyle(button);
                        return [css.fontFamily, css.fontSize, css.fontWeight, css.lineHeight,
                                css.padding, css.border, css.color, css.backgroundColor];
                    }"""
                    list_style = await page.locator("#chatlog button").first.evaluate(style)
                    await page.locator("body").evaluate("body => body.classList.remove('wikkit-page')")
                    editor_style = await page.locator("#chatlog button").first.evaluate(style)
                    await page.locator("body").evaluate("body => body.classList.add('wikkit-page')")
                    self.assertEqual(list_style, editor_style)
                    await page.locator('#chatlog [data-sends="cancel"]').click()
                    await page.wait_for_function("messages.length === 2")
                    self.assertIn("Keep working on your poster", (await page.evaluate("messages"))[1])
                    self.assertEqual(session["poster_id"], 99)
                    self.assertTrue(await page.locator('[data-buy-poster="13"]').is_enabled())

                    await page.locator('[data-buy-poster="13"]').click()
                    await page.locator('#chatlog [data-sends="ready"]').click()
                    await page.wait_for_url("**/account/download?pid=13")
                    self.assertEqual(session["poster_id"], 13)
                    self.assertEqual(await page.locator("#buy-poster").get_attribute("data-pid"), "13")
                    store.purchase.assert_not_awaited()
                finally:
                    await browser.close()

    async def test_buy_redirects_downloads_thanks_and_print_does_not_repurchase(self) -> None:
        session = {"poster_id": 11}
        store = AsyncMock()
        store.get.return_value = DRAFT
        store.record_download.return_value = True
        store.download_retry_at.return_value = None

        async def purchase(*args):
            store.get.return_value = PURCHASED
            return True

        store.purchase.side_effect = purchase

        async def identity(connection: HTTPConnection) -> None:
            connection.state.user_id = 7
            connection.state.user = {"user-name": "Ada <img src=x>"}
            connection.scope["session"] = session

        application = FastAPI(dependencies=[Depends(identity)])
        application.include_router(account.router)
        application.include_router(layout.router)
        rendered = """
            <html><head><script src="/static/javascript/wikkit.js"></script>
            <script src="/static/javascript/poster-download.js" defer></script>
            <script src="/static/javascript/layout-editor.js" defer></script>
            <script>document.addEventListener("DOMContentLoaded", () => {
                window.wikkit = connect();
            });</script></head>
            <body data-purchased="true" data-user-name="Ada &lt;img src=x&gt;">
                <div id="editor-controls"><button id="download">Download Poster</button></div>
                <div id="layout" data-pid="11"></div>
            </body></html>
        """
        with (
            patch.object(posters, "store", return_value=store),
            patch.dict(os.environ, {"POSTER_PRICE": "12.50"}),
            patch.object(layout, "layout", AsyncMock(return_value=rendered)),
            patch.object(account.graphics, "embed_sources", AsyncMock(side_effect=lambda text, *_: text)),
            patch.object(poster_rendering, "poster_pdf", AsyncMock(return_value=b"%PDF-test")),
            TestClient(application) as client,
        ):
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch()
                try:
                    page = await browser.new_page(accept_downloads=True)
                    errors = []
                    page.on("pageerror", lambda error: errors.append(str(error)))

                    async def serve(route):
                        url = route.request.url
                        path = url.split("https://presto.test", 1)[1]
                        if path == "/static/javascript/wikkit.js":
                            await route.fulfill(content_type="text/javascript", body="""
                                window.messages = [];
                                window.connect = () => ({say: text => messages.push(text)});
                            """)
                        elif path.startswith("/static/"):
                            file = poster_rendering.ROOT / path.lstrip("/")
                            await route.fulfill(
                                content_type="text/css" if file.suffix == ".css" else "text/javascript",
                                body=file.read_bytes(),
                            )
                        else:
                            response = client.request(
                                route.request.method, path, content=route.request.post_data,
                                headers={"Content-Type": "application/json",
                                         "Accept": route.request.headers.get("accept", "")},
                            )
                            await route.fulfill(
                                status=response.status_code, headers=dict(response.headers),
                                body=response.content,
                            )

                    await page.route("https://presto.test/**", serve)
                    await page.route("https://fonts.googleapis.com/**", lambda route: route.fulfill(
                        content_type="text/css", body="",
                    ))
                    await page.goto("https://presto.test/account/download")
                    button = page.locator("#buy-poster")
                    bounds = await button.bounding_box()
                    viewport = page.viewport_size
                    self.assertAlmostEqual(bounds["x"] + bounds["width"] / 2, viewport["width"] / 2, delta=1)
                    self.assertAlmostEqual(bounds["y"] + bounds["height"] / 2, viewport["height"] / 2, delta=1)
                    self.assertIn("Aladin", await button.evaluate("element => getComputedStyle(element).fontFamily"))
                    store.purchase.assert_not_awaited()
                    async with page.expect_download() as downloaded:
                        await button.click()
                    await page.wait_for_url("**/layout/edit")
                    self.assertEqual((await downloaded.value).suggested_filename, "poster-11.pdf")
                    self.assertEqual(await page.evaluate("messages"), [
                        "<p>Thank you, Ada &lt;img src=x&gt;, for purchasing your poster!</p>",
                    ])
                    store.purchase.assert_awaited_once()
                    async with page.expect_download():
                        await page.locator("#download").click()
                    store.purchase.assert_awaited_once()
                    self.assertEqual(store.record_download.await_count, 2)
                    self.assertEqual(errors, [])
                    store.get.return_value = DRAFT
                    await page.locator("#download").click()
                    await page.wait_for_url("**/account/download?pid=11")
                    self.assertTrue(await page.locator("#buy-poster").is_visible())
                    store.purchase.assert_awaited_once()
                finally:
                    await browser.close()

    async def test_cooldown_is_spoken_by_wikkit(self) -> None:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            try:
                page = await browser.new_page()
                await page.route("https://presto.test/posters/list", lambda route: route.fulfill(
                    content_type="text/html", body="<html><body></body></html>",
                ))
                await page.goto("https://presto.test/posters/list")
                await page.set_content(
                    '<button data-new-poster>New</button><p class="poster-message"></p>'
                    '<a href="/account/download?pid=11" data-download-poster>Poster</a>'
                )
                await page.evaluate("window.messages = []; window.wikkit = {say: async text => messages.push(text)}")
                await page.route("https://presto.test/account/download?pid=11", lambda route: route.fulfill(
                    status=429, content_type="application/json",
                    body='{"detail":"Wait", "say":"<p>Ada, wait one minute.</p>"}',
                ))
                await page.add_script_tag(path=str(
                    poster_rendering.ROOT / "static/javascript/poster-download.js",
                ))
                await page.add_script_tag(path=str(
                    poster_rendering.ROOT / "static/javascript/posters/router.js",
                ))
                await page.locator("[data-download-poster]").click()
                await page.wait_for_function("messages.length === 1")
                self.assertEqual(await page.evaluate("messages"), ["<p>Ada, wait one minute.</p>"])
                self.assertEqual(await page.locator(".poster-message").text_content(), "")
            finally:
                await browser.close()

    async def test_paid_poster_download_confirms_only_after_success(self) -> None:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            try:
                page = await browser.new_page(accept_downloads=True)
                await page.route("https://presto.test/posters/list*", lambda route: route.fulfill(
                    content_type="text/html", body="<html><body></body></html>",
                ))
                for automatic, success, button in (
                    (False, True, False), (True, True, False), (False, False, False),
                    (False, True, True), (False, False, True),
                ):
                    with self.subTest(automatic=automatic, success=success, button=button):
                        await page.goto("https://presto.test/posters/list?download=11")
                        await page.set_content(
                            '<button data-new-poster>New</button><p class="poster-message"></p>'
                            + ('<button type="button" data-download-url="/account/download?pid=11" '
                               if button else '<a href="/account/download?pid=11" ')
                            + 'data-download-poster '
                            'data-poster-name="&lt;Research&gt;" '
                            + ('data-auto-download ' if automatic else '')
                            + ('>Print</button>' if button else '>Poster</a>')
                        )
                        await page.evaluate("""() => {
                            window.messages = [];
                            window.wikkit = {say: async text => messages.push(text)};
                        }""")
                        await page.route("https://presto.test/account/download?pid=11", lambda route: route.fulfill(
                            status=200 if success else 503,
                            content_type="application/pdf" if success else "application/json",
                            body=b"%PDF-test" if success else b'{"detail":"Download unavailable."}',
                        ))
                        if success:
                            async with page.expect_download() as downloaded:
                                await page.add_script_tag(path=str(
                                    poster_rendering.ROOT / "static/javascript/poster-download.js",
                                ))
                                await page.add_script_tag(path=str(
                                    poster_rendering.ROOT / "static/javascript/posters/router.js",
                                ))
                                if not automatic:
                                    await page.locator("[data-download-poster]").click()
                            self.assertEqual((await downloaded.value).suggested_filename, "poster-11.pdf")
                            await page.wait_for_function("messages.length === 1")
                            self.assertEqual(await page.evaluate("messages"), [
                                "<p>I&rsquo;ve downloaded a copy of &lt;Research&gt;.</p>",
                            ])
                            if automatic:
                                self.assertNotIn("download=", page.url)
                        else:
                            await page.add_script_tag(path=str(
                                poster_rendering.ROOT / "static/javascript/poster-download.js",
                            ))
                            await page.add_script_tag(path=str(
                                poster_rendering.ROOT / "static/javascript/posters/router.js",
                            ))
                            await page.locator("[data-download-poster]").click()
                            await page.wait_for_function(
                                "document.querySelector('.poster-message').textContent === 'Download unavailable.'",
                            )
                            self.assertEqual(await page.evaluate("messages"), [])
                        await page.unroute("https://presto.test/account/download?pid=11")
            finally:
                await browser.close()

    async def test_pdf_rejects_failed_font_stylesheets_and_font_files(self) -> None:
        rendered = """
            <html><head>
                <link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter">
            </head><body>
                <article class="poster-document" data-width="3456" data-height="4608">
                    Poster text
                </article>
            </body></html>
        """
        new_page = Browser.new_page
        for failed_asset in ("stylesheet", "font"):
            with self.subTest(asset=failed_asset):
                async def configure_page(browser, *args, **kwargs):
                    page = await new_page(browser, *args, **kwargs)
                    if failed_asset == "stylesheet":
                        await page.route("https://fonts.googleapis.com/**", lambda route: route.abort())
                    else:
                        await page.route("https://fonts.googleapis.com/**", lambda route: route.fulfill(
                            content_type="text/css",
                            body="""
                                @font-face {
                                    font-family: BrokenPosterFont;
                                    src: url(data:font/woff2;base64,aW52YWxpZA==);
                                }
                                .poster-document { font-family: BrokenPosterFont; }
                            """,
                        ))
                    return page

                with patch.object(Browser, "new_page", configure_page), patch.object(
                    Page, "pdf", new_callable=AsyncMock,
                ) as pdf:
                    with self.assertRaisesRegex(
                        (ValueError, PlaywrightError), "Poster font.*could not be loaded",
                    ):
                        await poster_rendering.poster_pdf(rendered)
                    pdf.assert_not_awaited()

    async def test_pdf_preserves_custom_geometry_and_font_metrics_with_bleed(self) -> None:
        geometry = {
            "scale": 0.3, "header": 0.2, "layout": 0.8,
            "columns": [0.25, 0.5, 0.25], "rows": [0.7, 0.3],
            "vertical": {"pane0": [0.4, 0.6], "pane1": [1], "pane2": [1]},
            "horizontal": {"pane3": [0.3, 0.3, 0.4]},
        }
        poster = replace(
            DRAFT, template="arena", fonts="modern", theme="blue",
            layout_geometry={"arena": geometry},
            layout_settings={"arena": {
                "left": 0.1, "right": 0.05, "bottom": 0.08,
                "introduction": 0.65, "sections": {"pane3": [0.4, 0.3, 0.3]},
            }},
            font_sizing={"sections": 1.2, "title": 1.3, "authors": 0.8},
        )
        store = AsyncMock()
        store.get.return_value = poster
        store.section_aliases.return_value = {}
        store.content.return_value = ([
            ("title", "Customized poster"),
            ("introduction", "<p>Introduction text.</p>"),
            ("materials and methods", "<p>Methods text.</p>"),
            ("results", "<p>Results text.</p>"),
        ], [
            ("Ada Lovelace", "Institute"),
            ("Grace Hopper", "University"),
            ("Katherine Johnson", "Laboratory"),
        ])
        store.conference_details.return_value = ("", {})
        with patch.object(posters, "store", return_value=store), patch.object(
            layout, "balance_header_widths", AsyncMock(return_value={"#title": 80, "#authors": 90}),
        ):
            rendered = await layout.layout("arena", 11, uid=7)

        measure = """() => {
            const canvas = document.getElementById("poster-canvas").getBoundingClientRect();
            return Object.fromEntries(["poster-content", "title", "authors", "layout",
                "pane0", "pane1", "pane2", "pane3", "introduction", "methods",
                "citations", "acknowledgements", "information"].map(id => {
                const element = document.getElementById(id);
                const rect = element.getBoundingClientRect();
                const style = getComputedStyle(element);
                return [id, {
                    x: (rect.x - canvas.x) / canvas.width,
                    y: (rect.y - canvas.y) / canvas.height,
                    width: rect.width / canvas.width, height: rect.height / canvas.height,
                    family: style.fontFamily, size: style.fontSize, weight: style.fontWeight,
                }];
            }));
        }"""
        new_page = Browser.new_page
        pdf = Page.pdf
        snapshots = []
        requests = []

        async def configured_page(browser, *args, **kwargs):
            page = await new_page(browser, *args, **kwargs)
            # Use a deterministic font stylesheet without depending on Google's availability.
            await page.route("https://fonts.googleapis.com/**", lambda route: route.fulfill(
                content_type="text/css",
                body=".modern { --body-font-face: monospace; --heading-font-face: monospace; }",
            ))
            page.on("request", lambda request: requests.append(request.url))
            return page

        async def measured_pdf(page, *args, **kwargs):
            await page.emulate_media(media="print")
            snapshots.append(await page.evaluate(measure))
            self.assertEqual(await page.locator(".resize-overlay").count(), 0)
            return await pdf(page, *args, **kwargs)

        with patch.object(Browser, "new_page", configured_page):
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch()
                try:
                    page = await browser.new_page(viewport={"width": 1000, "height": 900})
                    document = html.document_fromstring(rendered)
                    for script in document.xpath("//script"):
                        script.getparent().remove(script)
                    for link in document.xpath("//link[@rel='stylesheet']"):
                        if link.get("href", "").startswith("/static/"):
                            style = html.Element("style")
                            style.text = (poster_rendering.ROOT / link.get("href").lstrip("/")).read_text()
                            link.getparent().replace(link, style)
                    await page.set_content(html.tostring(document, encoding="unicode"))
                    for name in ("layout-zoom", "layout-authors", "layout-geometry", "layout-resize"):
                        await page.add_script_tag(
                            path=str(poster_rendering.ROOT / f"static/javascript/{name}.js"),
                        )
                    await page.evaluate("() => window.posterGeometryReady")
                    await page.wait_for_function(
                        "() => document.querySelectorAll('.resize-gutter').length === 6",
                    )
                    expected = await page.evaluate(measure)
                finally:
                    await browser.close()
            requests.clear()
            with patch.object(Page, "pdf", measured_pdf):
                result = await poster_rendering.poster_pdf(rendered)
        self.assertTrue(result.startswith(b"%PDF-"))
        self.assertTrue(any(url.startswith("https://fonts.googleapis.com/") for url in requests))
        self.assertFalse(any("/layout/" in url for url in requests))
        self.assertEqual(len(snapshots), 1)
        for id, values in expected.items():
            for name, value in values.items():
                with self.subTest(element=id, metric=name):
                    if isinstance(value, float):
                        self.assertAlmostEqual(snapshots[0][id][name], value, delta=0.0001)
                    else:
                        self.assertEqual(snapshots[0][id][name], value)

    async def test_editor_checkout_uses_the_displayed_poster(self) -> None:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            try:
                page = await browser.new_page()
                await page.route("https://presto.test/**", lambda route: route.fulfill(
                    content_type="text/html", body="<html><body></body></html>",
                ))
                await page.goto("https://presto.test/layout/edit")
                await page.set_content(
                    '<body><div id="editor-controls"><button id="download">Download</button></div>'
                    '<div id="layout" data-pid="11"></div></body>'
                )
                await page.evaluate("""() => {
                    window.wikkit = {say: () => {}, requestResponse: async () => "ready"};
                    window.flushPosterContent = async () => { window.saved = true; };
                }""")
                await page.add_script_tag(path=str(Path("static/javascript/poster-download.js").resolve()))
                await page.add_script_tag(path=str(Path("static/javascript/layout-editor.js").resolve()))
                await page.locator("#download").click()
                await page.wait_for_url("**/account/download*")
                self.assertEqual(page.url, "https://presto.test/account/download?pid=11")
            finally:
                await browser.close()

    async def test_download_button_waits_for_choice_and_cancel_keeps_editing(self) -> None:
        controls = "".join(
            f'<button id="{name}"></button>'
            for name in (
                "bold", "italic", "underline", "strikethrough", "superscript",
                "subscript", "ullist", "ollist", "code", "plaintext", "cut",
                "copy", "paste",
            )
        )
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            try:
                page = await browser.new_page()
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                await page.set_content(
                    '<body data-user-name="Ada &lt;img src=x&gt;">'
                    '<div id="editor-controls"><button id="download">Download Poster</button>'
                    f"{controls}</div><div id=\"layout\" data-pid=\"11\"></div>"
                    '<output id="content-save-status"></output></body>'
                )
                await page.evaluate(
                    """() => {
                        window.messages = [];
                        window.wikkit = {
                            say: message => window.messages.push(message),
                            requestResponse: () => Promise.resolve("cancel"),
                        };
                    }"""
                )
                await page.add_script_tag(
                    path=str(Path("static/javascript/poster-download.js").resolve())
                )
                await page.add_script_tag(
                    path=str(Path("static/javascript/layout-editor.js").resolve())
                )
                await page.locator("#download").click()
                await page.wait_for_function("window.messages.length === 2")
                messages = await page.evaluate("window.messages")
                self.assertIn("Ada &lt;img src=x&gt;", messages[0])
                self.assertIn('data-sends="ready"', messages[0])
                self.assertIn('data-sends="cancel"', messages[0])
                self.assertIn("Keep working on your poster", messages[1])
                self.assertEqual(errors, [])
                await page.evaluate(
                    """() => {
                        window.purchaseEvents = [];
                        window.wikkit.requestResponse = () => Promise.resolve("ready");
                        window.flushPosterContent = async () => {
                            purchaseEvents.push("flush");
                            throw new Error("stop before navigation");
                        };
                        window.fetch = async () => {
                            purchaseEvents.push("purchase");
                            throw new Error("stop before navigation");
                        };
                    }"""
                )
                await page.locator("#download").click()
                await page.wait_for_function(
                    "window.purchaseEvents.length === 1 && window.messages.length === 4"
                )
                self.assertEqual(
                    await page.evaluate("window.purchaseEvents"), ["flush"]
                )
            finally:
                await browser.close()

    async def test_poster_pdf_rejects_editor_document_without_body(self) -> None:
        document = html.Element("html")
        container = html.Element("div", id="poster-container")
        stage = html.Element("div", id="poster-stage")
        canvas = html.Element("div", id="poster-canvas", style="width:100px;height:100px")
        document.append(container)
        container.append(stage)
        stage.append(canvas)

        with patch.object(poster_rendering.dom, "document_fromstring", return_value=document):
            with self.assertRaisesRegex(ValueError, "Poster document has no body"):
                await poster_rendering.poster_pdf("unused")

    async def test_poster_pdf_has_bleed_and_crop_marks(self) -> None:
        geometry = (
            '{"scale":1,"header":0.2,"layout":0.8,"columns":[0.2,0.5,0.3],'
            '"rows":[0.7,0.3],"vertical":{"pane0":[0.4,0.6],"pane1":[1],'
            '"pane2":[1]},"horizontal":{"pane3":[0.3,0.3,0.4]}}'
        )
        rendered = """
        <!doctype html>
        <html><head>
            <link rel="stylesheet" href="/static/css/main.css">
            <link rel="stylesheet" href="/static/css/layout.css">
            <link rel="stylesheet" href="/static/css/layouts/arena.css">
            <link rel="stylesheet" href="/static/css/themes.css">
            <link rel="stylesheet" href="/static/css/fonts.css">
        </head><body class="blue">
            <div>Before poster content</div>
            <div id="poster-container">
                <div id="poster-stage">
                    <div id="poster-canvas" style="width:3456px;height:4608px;--poster-font-scale:1">
                        <div id="poster-content">
                            <header id="poster-header" class="poster-header"><div id="authors"></div></header>
                            <div id="layout" class="layout three-column"
                                 data-resize-settings='{"left":0,"right":0,"bottom":0,"introduction":null,"sections":{}}'
                                 data-initial-geometry='REPLACE_GEOMETRY'>
                                <div id="pane0" class="pane">
                                    <div id="first" class="section"><h2>First</h2></div>
                                    <div id="second" class="section"><h2>Second</h2></div>
                                </div>
                                <div id="pane1" class="pane"><div class="section"><h2>Third</h2></div></div>
                                <div id="pane2" class="pane"><div class="section"><h2>Fourth</h2></div></div>
                                <div id="pane3" class="pane horizontal">
                                    <div class="section"><h2>Fifth</h2></div>
                                    <div class="section"><h2>Sixth</h2></div>
                                    <div class="section"><h2>Seventh</h2></div>
                                </div>
                            </div>
                            <div style="position:absolute;right:0;bottom:0;width:48px;height:48px;
                                       background:#ff0000"></div>
                        </div>
                    </div>
                </div>
            </div>
            <div>After poster content</div>
        </body></html>
        """.replace("REPLACE_GEOMETRY", geometry)
        pdf = await poster_rendering.poster_pdf(rendered)
        self.assertTrue(pdf.startswith(b"%PDF-"))
        document = pypdfium2.PdfDocument(pdf)
        try:
            self.assertEqual(len(document), 1)
            self.assertEqual(document[0].get_size(), (2664, 3528))
            self.assertEqual(document[0].get_trimbox(), (36, 36, 2628, 3492))
            self.assertEqual(document[0].get_bleedbox(), (18, 18, 2646, 3510))
            text = document[0].get_textpage().get_text_range()
            self.assertNotIn("Before poster content", text)
            self.assertNotIn("After poster content", text)
            self.assertEqual(
                [word for word in (
                    "First", "Second", "Third", "Fourth", "Fifth", "Sixth", "Seventh",
                )
                 if word in text],
                ["First", "Second", "Third", "Fourth", "Fifth", "Sixth", "Seventh"],
            )
            image = document[0].render(scale=1 / 3).to_pil().convert("RGB")
            for point in (
                (7, 18), (image.width - 8, 18),
                (18, 7), (18, image.height - 8),
            ):
                with self.subTest(bleed=point):
                    self.assertEqual(image.getpixel(point), (234, 243, 255))
            self.assertEqual(image.getpixel((874, 1162)), (255, 0, 0))
            for x, y in (
                (12, 3), (image.width - 12, 3),
                (12, image.height - 4), (image.width - 12, image.height - 4),
                (3, 12), (3, image.height - 12),
                (image.width - 4, 12), (image.width - 4, image.height - 12),
            ):
                with self.subTest(mark=(x, y)):
                    self.assertLess(min(image.getpixel((x + dx, y + dy))[0]
                                        for dx in (-1, 0) for dy in (-1, 0)), 240)
        finally:
            document.close()

        invalid = rendered.replace('"vertical":{"pane0"', '"vertical":{"missing-pane"')
        with self.assertRaisesRegex(PlaywrightError, "children"):
            await poster_rendering.poster_pdf(invalid)
