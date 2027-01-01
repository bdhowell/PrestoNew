import unittest
import asyncio
import json
import re
import os
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

from fastapi import FastAPI, WebSocket
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient
from playwright.async_api import async_playwright, expect
from starlette.websockets import WebSocketDisconnect

with patch.dict(os.environ, {"SESSION_BACKEND": "none"}):
    from app import app
from llm import IntentDispatchResult
import identity
import editing
import posters
from routers import wikkit
import wikkit as chatbot


def dispatched(handler_result: object) -> IntentDispatchResult[object]:
    return IntentDispatchResult(intent="help", entities=[], handler_result=handler_result)

class ConfiguredTestClient(TestClient):
    @contextmanager
    def websocket_connect(self, *args, **kwargs):
        with super().websocket_connect(*args, **kwargs) as socket:
            configuration = socket.receive_json()
            assert configuration == {
                "command": {"does": "configure", "payload": wikkit.chat_word_timing()},
            }
            yield socket


class WikkitPageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = TestClient(app)

    def test_home_redirects_to_landing_page(self) -> None:
        response = self.client.get("/", follow_redirects=False)
        self.assertEqual(response.status_code, 307)
        self.assertEqual(response.headers["location"], "/wikkit/home")

    def test_landing_and_introduction_routes(self) -> None:
        self.client.cookies.set(identity.NAME_COOKIE, "Ada")
        home = self.client.get("/")
        self.assertEqual(home.status_code, 200)
        self.assertIn("Welcome back to", home.text)
        self.assertIn('action="/account/validate"', home.text)
        self.assertIn('src="/static/javascript/account/router.js"', home.text)
        self.assertIn('href="/wikkit/learn-more">Learn More</a>', home.text)
        self.assertIn('href="/wikkit/introduction">Get Started</a>', home.text)
        learn_more = self.client.get("/wikkit/learn-more")
        self.assertEqual(learn_more.status_code, 200)
        self.assertIn('src="/static/graphics/AIAYN.png"', learn_more.text)
        introduction = self.client.get("/wikkit/introduction")
        self.assertEqual(introduction.status_code, 200)
        self.assertIn('href="/wikkit/magic">I&rsquo;m Ready!</a>', introduction.text)

    def test_signed_in_landing_and_introduction(self) -> None:
        request = wikkit.Request({
            "type": "http", "method": "GET", "path": "/wikkit/home",
            "headers": [], "query_string": b"", "state": {"user_id": 1},
        })
        home = wikkit.render_page(request, "wikkit/home.html", "wikkit-home").body.decode()
        intro = wikkit.render_page(
            request, "wikkit/introduction.html", "wikkit-introduction",
        ).body.decode()
        self.assertNotIn('action="/account/validate"', home)
        self.assertIn('href="/posters/list">My posters</a>', home)
        self.assertIn('href="/posters/list">I&rsquo;m Ready!</a>', intro)

    def test_get_redirects_to_default_page_without_iframe(self) -> None:
        redirect = self.client.get("/wikkit", follow_redirects=False)
        self.assertEqual(redirect.status_code, 303)
        self.assertEqual(redirect.headers["location"], "/wikkit/magic")
        response = self.client.get("/wikkit")
        self.assertEqual(response.status_code, 200)
        self.assertIn('<nav class="basic-menu" aria-label="Main navigation">', response.text)
        self.assertIn('href="/wikkit/pricing">Pricing</a>', response.text)
        self.assertIn('href="/account/signin">Sign in</a>', response.text)
        self.assertNotIn('href="/account/signout">Sign out</a>', response.text)
        self.assertNotIn("<iframe", response.text)
        self.assertNotIn('id="chatbot"', response.text)  # Created by the client.
        self.assertIn('data-socket="/wikkit/ws"', response.text)
        self.assertIn('data-chat-window-transition="440"', response.text)
        self.assertIn('data-chat-input-transition="500"', response.text)
        self.assertIn('src="/static/javascript/wikkit.js"', response.text)
        self.assertIn('href="/static/css/router.css"', response.text)

    def test_chat_window_transition_uses_configured_duration(self) -> None:
        with patch.dict(os.environ, {"CHAT_WINDOW_TRANSITION": "125"}):
            response = self.client.get("/wikkit")
        self.assertEqual(response.status_code, 200)
        self.assertIn('data-chat-window-transition="125"', response.text)

    def test_chat_input_transition_uses_configured_duration(self) -> None:
        with patch.dict(os.environ, {"CHAT_INPUT_TRANSITION": "250"}):
            response = self.client.get("/wikkit")
        self.assertEqual(response.status_code, 200)
        self.assertIn('data-chat-input-transition="250"', response.text)

    def test_chat_word_timing_defaults_and_configuration(self) -> None:
        with patch.dict(os.environ):
            os.environ.pop("CHAT_WORD_INTERVAL", None)
            os.environ.pop("CHAT_WORD_DEVIATION", None)
            self.assertEqual(wikkit.chat_word_timing(), {
                "CHAT_WORD_INTERVAL": 400, "CHAT_WORD_DEVIATION": 100,
            })
        for interval, deviation in ((400, 100), (75, 25), (0, 0)):
            with self.subTest(interval=interval), patch.dict(os.environ, {
                "CHAT_WORD_INTERVAL": str(interval), "CHAT_WORD_DEVIATION": str(deviation),
            }):
                response = self.client.get("/wikkit")
                self.assertNotIn("data-chat-word-timing", response.text)
                self.assertEqual(wikkit.chat_word_timing(), {
                    "CHAT_WORD_INTERVAL": interval, "CHAT_WORD_DEVIATION": deviation,
                })

    def test_invalid_chat_word_timing_is_reported(self) -> None:
        for interval, deviation in (("-1", "0"), ("400", "-1"), ("50", "100"), ("bad", "0")):
            with self.subTest(interval=interval, deviation=deviation), patch.dict(os.environ, {
                "CHAT_WORD_INTERVAL": interval, "CHAT_WORD_DEVIATION": deviation,
            }):
                with self.assertRaises(ValueError):
                    wikkit.chat_word_timing()

    def test_authenticated_user_sees_sign_out_link(self) -> None:
        request = wikkit.Request({
            "type": "http",
            "method": "GET",
            "path": "/wikkit",
            "headers": [],
            "query_string": b"",
            "state": {"user_id": 1},
        })

        response = wikkit.render_page(request, "wikkit/magic.html", "wikkit-magic")
        rendered = response.body.decode()

        self.assertIn('href="/account/signout">Sign out</a>', rendered)
        self.assertNotIn('href="/account/signin">Sign in</a>', rendered)

    def test_post_redirects_to_requested_url(self) -> None:
        response = self.client.post(
            "/wikkit", data={"url": "/poster/create?step=1&a=b"}, follow_redirects=False,
        )
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/poster/create?step=1&a=b")

    def test_wikkit_pages_load_aladin_and_dm_sans(self) -> None:
        response = self.client.get("/wikkit")
        self.assertIn(
            'href="https://fonts.googleapis.com/css2?family=Aladin&family=DM+Sans:'
            'ital,opsz,wght@0,9..40,100..1000;1,9..40,100..1000&display=swap"',
            response.text,
        )
        self.assertNotIn("family=Henny+Penny", response.text)

    def test_post_without_url_loads_default_page(self) -> None:
        response = self.client.post("/wikkit", follow_redirects=False)
        self.assertEqual(response.headers["location"], "/wikkit/magic")

    def test_navigation_url_rejects_non_same_origin_urls(self) -> None:
        for url in [
            "", "https://evil.example", "//evil.example", "/\\evil.example",
            "/\t/evil.example", "javascript:alert(1)", "relative/path",
        ]:
            with self.subTest(url=url):
                self.assertEqual(wikkit.navigation_url(url), wikkit.DEFAULT_URL)
                response = self.client.post("/wikkit", data={"url": url}, follow_redirects=False)
                self.assertEqual(response.headers["location"], wikkit.DEFAULT_URL)
        self.assertEqual(wikkit.navigation_url(" /wikkit/help "), "/wikkit/help")

    def test_post_does_not_render_url_as_html(self) -> None:
        response = self.client.post(
            "/wikkit", data={"url": '/x"><script>alert(1)</script>'}, follow_redirects=False,
        )
        self.assertEqual(response.status_code, 303)
        self.assertNotIn("<script>alert(1)", response.text)
        self.assertNotIn("<script>", response.headers["location"])

    def test_magic_page_loads_wikkit_and_connects(self) -> None:
        response = self.client.get("/wikkit/magic")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.text.count('src="/static/javascript/common.js"'), 1)
        self.assertLess(response.text.index('src="/static/javascript/common.js"'), response.text.index("</head>"))
        self.assertIn('src="/static/javascript/wikkit.js"', response.text)
        self.assertIn("connect(", response.text)
        self.assertNotIn("/static/css/pages/wikkit-magic.css", response.text)
        self.assertNotIn("/static/javascript/pages/wikkit-magic.js", response.text)

    def test_page_assets_are_included_when_present(self) -> None:
        with TemporaryDirectory() as temporary_directory:
            static_dir = Path(temporary_directory)
            css_dir = static_dir / "css" / "pages"
            javascript_dir = static_dir / "javascript" / "pages"
            css_dir.mkdir(parents=True)
            javascript_dir.mkdir(parents=True)
            (css_dir / "wikkit-magic.css").touch()
            (javascript_dir / "wikkit-magic.js").touch()
            (javascript_dir / "wikkit-magic.does").write_text(
                "registerWikkitCommands({commands: {}});", encoding="utf-8"
            )

            with patch.object(wikkit, "STATIC_DIR", static_dir):
                response = self.client.get("/wikkit/magic")
            asset_app = FastAPI()
            asset_app.mount("/static", StaticFiles(directory=static_dir))
            asset_response = TestClient(asset_app).get(
                "/static/javascript/pages/wikkit-magic.does"
            )

        self.assertIn(
            'href="/static/css/pages/wikkit-magic.css"',
            response.text,
        )
        self.assertIn(
            '<script src="/static/javascript/pages/wikkit-magic.js" defer></script>',
            response.text,
        )
        self.assertIn(
            '<script src="/static/javascript/pages/wikkit-magic.does" defer></script>',
            response.text,
        )
        self.assertLess(
            response.text.index('src="/static/javascript/wikkit.js"'),
            response.text.index('src="/static/javascript/pages/wikkit-magic.does"'),
        )
        self.assertEqual(asset_response.status_code, 200)
        self.assertTrue(asset_response.headers["content-type"].startswith("text/javascript"))

    def test_each_optional_asset_is_independent(self) -> None:
        for asset_type, extension, key in (
            ("css", "css", "css"),
            ("javascript", "js", "javascript"),
            ("javascript", "does", "does"),
        ):
            with self.subTest(extension=extension), TemporaryDirectory() as directory:
                static_dir = Path(directory)
                asset = static_dir / asset_type / "pages" / f"wikkit-magic.{extension}"
                asset.parent.mkdir(parents=True)
                asset.touch()
                with patch.object(wikkit, "STATIC_DIR", static_dir):
                    assets = wikkit.page_assets("wikkit-magic")
                    for method in (self.client.get, self.client.post):
                        response = method("/wikkit")
                        self.assertIn(f"/static/{asset_type}/pages/wikkit-magic.{extension}", response.text)
                self.assertEqual(
                    {name for name, url in assets.items() if url is not None}, {key}
                )

    def test_invalid_page_asset_name_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            wikkit.page_assets("../secret")

    def test_static_client_assets_are_served(self) -> None:
        script = self.client.get("/static/javascript/wikkit.js")
        self.assertEqual(script.status_code, 200)
        self.assertIn("window.connect", script.text)
        stylesheet = self.client.get("/static/css/router.css")
        self.assertEqual(stylesheet.status_code, 200)
        self.assertIn("text/css", stylesheet.headers["content-type"])
        self.assertIn("#chatbot {", stylesheet.text)
        self.assertIn("z-index: 9999;", stylesheet.text)
        self.assertNotIn("#wikkit-frame", stylesheet.text)
        self.assertIn("#chatbot.chat-hidden {", stylesheet.text)
        self.assertIn('"hide-chat"', script.text)
        self.assertIn('"show-chat"', script.text)
        self.assertIn('"close-input"', script.text)
        self.assertIn('"open-input"', script.text)
        self.assertIn("#chatbot.input-closed #chatinput {", stylesheet.text)

    def test_public_pages_include_overlay_assets_and_menu(self) -> None:
        for path in ("/wikkit/magic", "/wikkit/help", "/wikkit/pricing", "/account/signin"):
            with self.subTest(path=path), patch.object(
                wikkit.pricing_store, "plans", new=AsyncMock(return_value=[]),
            ):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertNotIn("<iframe", response.text)
                self.assertIn('src="/static/javascript/wikkit.js"', response.text)
                self.assertIn('href="/static/css/router.css"', response.text)
                self.assertIn('<nav class="basic-menu"', response.text)
                self.assertIn('data-socket="/wikkit/ws"', response.text)
                self.assertIn("window.wikkit = connect(", response.text)


class IntroductionBrowserTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        playwright = await async_playwright().start()
        self.addAsyncCleanup(playwright.stop)
        browser = await playwright.chromium.launch()
        self.addAsyncCleanup(browser.close)
        self.page = await browser.new_page(viewport={"width": 1440, "height": 900})
        client = TestClient(app)
        self.addCleanup(client.close)
        self.submissions = []

        async def serve(route) -> None:
            url = urlsplit(route.request.url)
            if url.netloc != "wikkit.test":
                await route.abort()
            elif url.path == "/account/validate":
                self.submissions.append(route.request.post_data_json)
                await route.fulfill(json={"ok": False, "errors": {"email": "Invalid email"}})
            else:
                response = client.get(url.path)
                await route.fulfill(
                    status=response.status_code, body=response.content,
                    content_type=response.headers["content-type"],
                )

        await self.page.route("**/*", serve)
        await self.page.route_web_socket("**/wikkit/ws", lambda socket: None)

    async def test_home_brand_and_signin_layout(self) -> None:
        await self.page.context.add_cookies([{
            "name": identity.NAME_COOKIE, "value": "Ada", "domain": "wikkit.test", "path": "/",
        }])
        await self.page.goto("http://wikkit.test/wikkit/home")
        for width in (1440, 1280, 800):
            with self.subTest(width=width):
                await self.page.set_viewport_size({"width": width, "height": 900})
                await self.page.evaluate("() => document.fonts.ready")
                layout = await self.page.evaluate("""() => {
                    const box = selector => {
                        const rect = document.querySelector(selector).getBoundingClientRect();
                        return {left: rect.left, right: rect.right, top: rect.top, bottom: rect.bottom};
                    };
                    const lineCount = element => {
                        const range = document.createRange();
                        range.selectNodeContents(element);
                        return new Set([...range.getClientRects()].map(rect => Math.round(rect.top))).size;
                    };
                    const copyRange = document.createRange();
                    copyRange.selectNodeContents(document.querySelector(".landing-copy > div > p").firstChild);
                    return {
                        brand: box(".landing-header .brand"),
                        logo: box(".landing-header .brand-logo"),
                        name: box(".landing-header .brand-name"),
                        panel: box(".landing-header .panel"),
                        copyLeft: copyRange.getClientRects()[0].left,
                        lines: [...document.querySelectorAll(
                            ".landing-header .panel > h2, .landing-header .panel > p, "
                            + ".landing-header .account-form .actions button"
                        )].map(lineCount),
                    };
                }""")
                self.assertGreaterEqual(layout["name"]["top"], layout["logo"]["bottom"])
                if width > 800:
                    self.assertGreaterEqual(layout["panel"]["left"], layout["brand"]["right"] - 1)
                    self.assertAlmostEqual(layout["panel"]["left"], layout["copyLeft"], delta=1)
                else:
                    self.assertGreaterEqual(layout["panel"]["top"], layout["brand"]["bottom"])
                self.assertAlmostEqual(
                    (layout["name"]["left"] + layout["name"]["right"]) / 2,
                    (layout["logo"]["left"] + layout["logo"]["right"]) / 2, delta=1,
                )
                self.assertTrue(all(lines == 1 for lines in layout["lines"]), layout["lines"])

    async def test_learn_more_columns_and_actions(self) -> None:
        await self.page.goto("http://wikkit.test/wikkit/learn-more")
        image_link = self.page.locator(".learn-more-image")
        await expect(image_link).to_have_attribute("href", "/static/graphics/AIAYN.pdf")
        await expect(image_link).to_contain_text("Click to view the printable PDF")
        await self.page.locator(".learn-more-copy-inner").evaluate("""element => {
            const extra = document.createElement("p");
            extra.textContent = "Additional poster information. ".repeat(100);
            element.append(extra);
        }""")

        for width in (1440, 375):
            with self.subTest(width=width):
                await self.page.set_viewport_size({"width": width, "height": 900})
                bounds = await self.page.evaluate("""() => {
                    const rect = selector => {
                        const box = document.querySelector(selector).getBoundingClientRect();
                        return {left: box.left, right: box.right, top: box.top, bottom: box.bottom};
                    };
                    const copy = document.querySelector(".learn-more-copy-inner");
                    return {
                        layout: rect(".learn-more"), image: rect(".learn-more-graphic"),
                        message: rect(".learn-more-image span"), copy: rect(".learn-more-copy"),
                        last: rect(".learn-more-copy-inner p:last-child"),
                        actions: rect(".learn-more > .introduction-actions"),
                        buttons: [...document.querySelectorAll(".learn-more > .introduction-actions a")]
                            .map(element => {
                                const box = element.getBoundingClientRect();
                                return {left: box.left, right: box.right, top: box.top};
                            }),
                        scrollHeight: copy.scrollHeight, clientHeight: copy.clientHeight,
                        pageWidth: document.documentElement.scrollWidth,
                    };
                }""")
                self.assertLessEqual(bounds["message"]["bottom"], bounds["image"]["top"] + 1)
                self.assertAlmostEqual(
                    (bounds["message"]["left"] + bounds["message"]["right"]) / 2,
                    (bounds["image"]["left"] + bounds["image"]["right"]) / 2, delta=1,
                )
                self.assertGreater(bounds["copy"]["bottom"], bounds["image"]["bottom"])
                self.assertLessEqual(bounds["scrollHeight"], bounds["clientHeight"] + 1)
                self.assertGreaterEqual(
                    bounds["actions"]["top"], max(bounds["copy"]["bottom"], bounds["image"]["bottom"]),
                )
                self.assertAlmostEqual(
                    (bounds["actions"]["left"] + bounds["actions"]["right"]) / 2,
                    (bounds["layout"]["left"] + bounds["layout"]["right"]) / 2, delta=1,
                )
                first, last = bounds["buttons"]
                center = (bounds["layout"]["left"] + bounds["layout"]["right"]) / 2
                if abs(first["top"] - last["top"]) < 1:
                    self.assertAlmostEqual((first["left"] + last["right"]) / 2, center, delta=1)
                else:
                    for button in bounds["buttons"]:
                        self.assertAlmostEqual((button["left"] + button["right"]) / 2, center, delta=1)
                self.assertLessEqual(bounds["pageWidth"], width)
                if width > 768:
                    self.assertGreaterEqual(bounds["copy"]["left"], bounds["image"]["right"])
                    self.assertGreaterEqual(bounds["last"]["left"], bounds["copy"]["left"])
                else:
                    self.assertGreaterEqual(bounds["copy"]["top"], bounds["image"]["bottom"])

    async def test_landing_layout_signin_and_navigation(self) -> None:
        await self.page.goto("http://wikkit.test/")
        brand = await self.page.locator(".landing-header .brand").bounding_box()
        signin = await self.page.get_by_role("region", name="Sign in").bounding_box()
        self.assertGreater(signin["x"], brand["x"] + brand["width"] - 1)
        await self.page.get_by_label("Email").fill("ada@example.com")
        await self.page.get_by_label("Password").fill("bad-password")
        await self.page.get_by_role("button", name="Sign in", exact=True).click()
        await expect(self.page.get_by_label("Email")).to_have_attribute("aria-invalid", "")
        self.assertEqual(self.submissions, [{"email": "ada@example.com", "password": "bad-password"}])
        await self.page.get_by_role("link", name="Learn More").click()
        self.assertIn("Aladin", await self.page.locator(".learn-more-copy").evaluate(
            "element => getComputedStyle(element).fontFamily"
        ))
        await self.page.get_by_role("link", name="More Information").click()
        await expect(self.page.locator("#overview")).to_be_visible()
        await expect(self.page.locator("#conference")).to_be_hidden()
        for panel in (
            "conference", "sources", "examine", "draft", "graphics", "preview",
            "created", "edits",
        ):
            await self.page.locator(f'label[for="step-{panel}"]').click()
            await expect(self.page.locator(f"#{panel}")).to_be_visible()
            await expect(self.page.locator("#overview")).to_be_hidden()
        await expect(self.page.get_by_role("link", name="I’m Ready!")).to_have_attribute(
            "href", "/wikkit/magic",
        )

    async def test_mobile_layout_and_keyboard_selection(self) -> None:
        await self.page.set_viewport_size({"width": 375, "height": 812})
        await self.page.goto("http://wikkit.test/")
        brand = await self.page.locator(".landing-header .brand").bounding_box()
        signin = await self.page.get_by_role("region", name="Sign in").bounding_box()
        self.assertGreaterEqual(signin["y"], brand["y"] + brand["height"])
        await self.page.get_by_role("link", name="Get Started").click()
        await expect(self.page.locator("#chatbot")).to_be_hidden()
        introduction = await self.page.locator(".introduction").bounding_box()
        self.assertGreater(introduction["width"], 300)
        await self.page.get_by_role("radio", name="Overview").focus()
        await self.page.keyboard.press("ArrowDown")
        await expect(self.page.locator("#conference")).to_be_visible()
        self.assertLessEqual(
            await self.page.evaluate("document.documentElement.scrollWidth"),
            await self.page.evaluate("window.innerWidth"),
        )

    async def test_step_categories_remain_distinct_when_selected(self) -> None:
        await self.page.goto("http://wikkit.test/wikkit/introduction")
        overview = self.page.locator('label[for="step-overview"]')
        user = self.page.locator('label[for="step-conference"]')
        application = self.page.locator('label[for="step-examine"]')

        async def background(label):
            return await label.evaluate("element => getComputedStyle(element).backgroundColor")

        await user.click()
        self.assertEqual(len({await background(overview), await background(application)}), 2)
        user_selected = await background(user)
        await application.click()
        self.assertNotEqual(await background(user), await background(overview))
        self.assertNotEqual(await background(user), await background(application))
        self.assertNotEqual(user_selected, await background(application))


class WikkitBrowserTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        playwright = await async_playwright().start()
        self.addAsyncCleanup(playwright.stop)
        browser = await playwright.chromium.launch()
        self.addAsyncCleanup(browser.close)
        self.page = await browser.new_page()
        self.errors = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        request = wikkit.Request({
            "type": "http", "method": "GET", "path": "/layout/dimensions",
            "headers": [], "query_string": b"", "state": {"user_id": 7},
        })
        self.word_interval = 0
        self.word_deviation = 0
        self.prompt_on_connect = True
        self.clear_chat = None
        self.omit_clear_chat = False
        self.messages = []
        self.current_poster = posters.Poster(11, "Poster", None, 48, 36, None, None, False, None, units="in")
        dimension_pairs = json.loads(
            (Path(__file__).resolve().parent.parent / "stipulations" / "sizes.json").read_text()
        )["poster_dimension_pairs"]
        client = TestClient(app)
        self.addCleanup(client.close)

        async def serve(route) -> None:
            path = urlsplit(route.request.url).path
            if path == "/layout/dimensions":
                from_editor = parse_qs(urlsplit(route.request.url).query).get("from") == ["editor"]
                rendered = wikkit.render_page(
                    request, "layout/dimensions.html", "layout-dimensions",
                    dimension_pairs=dimension_pairs, from_editor=from_editor, poster=self.current_poster,
                    wikkit_workflow="layout-dimensions-edit" if from_editor else "layout-dimensions",
                    **({"clear_chat": self.clear_chat} if self.clear_chat is not None else {}),
                )
                body = rendered.body
                if self.omit_clear_chat:
                    body = re.sub(rb'data-clear-chat="(?:true|false)"', b"", body)
                await route.fulfill(body=body, content_type="text/html")
            elif path.startswith("/static/"):
                response = client.get(path)
                await route.fulfill(
                    status=response.status_code, body=response.content,
                    content_type=response.headers["content-type"],
                )
            else:
                await route.abort()

        def connect(socket) -> None:
            self.socket = socket
            socket.send(json.dumps({"command": {"does": "configure", "payload": {
                "CHAT_WORD_INTERVAL": self.word_interval,
                "CHAT_WORD_DEVIATION": self.word_deviation,
            }}}))

            def receive(message) -> None:
                self.messages.append(message)
                if (self.prompt_on_connect and message.startswith("{")
                        and json.loads(message).get("page") == "layout-dimensions"):
                    socket.send(json.dumps({
                        "say": "<p>Enter your poster height x width.</p>",
                        "command": {"does": "request-response"},
                    }))
            socket.on_message(receive)

        await self.page.route("**/*", serve)
        await self.page.route_web_socket("**/wikkit/ws", connect)

    async def test_standard_page_loads_common_script(self) -> None:
        await self.page.goto("http://wikkit.test/layout/dimensions")
        self.assertEqual(await self.page.evaluate("numberToWords(3)"), "three")
        self.assertEqual(self.errors, [])

    async def test_poster_conference_search_cancel_and_confirm(self) -> None:
        self.prompt_on_connect = False
        requests = []
        request = wikkit.Request({
            "type": "http", "method": "GET", "path": "/posters/list",
            "headers": [], "query_string": b"", "state": {"user_id": 7},
        })
        rendered = wikkit.render_page(
            request, "posters/list.html", "posters-list", items=[self.current_poster],
            q="", sort="name", direction="asc", view="list", notice=None,
        )

        async def list_page(route) -> None:
            await route.fulfill(body=rendered.body, content_type="text/html")

        async def conference_api(route) -> None:
            requests.append((urlsplit(route.request.url).path, route.request.post_data_json))
            if route.request.url.endswith("/search"):
                await route.fulfill(json={"search_id": "token", "conferences": [
                    {"name": "Science <Meeting>", "location": "Boston", "purpose": "Research",
                     "starts": "2028-01-02", "ends": "2028-01-03"},
                ]})
            else:
                await route.fulfill(json={"conference": {"name": "Science <Meeting>"}})

        await self.page.route("**/posters/list", list_page)
        await self.page.route("**/conferences/poster/11/*", conference_api)
        await self.page.goto("http://wikkit.test/posters/list")
        for action in ("Cancel", "OK"):
            await self.page.get_by_role("button", name="Set conference for Poster").click()
            await expect(self.page.locator("#chatinput")).to_be_visible()
            await self.page.locator("#chatinput").fill("science in Boston")
            await self.page.locator("#chatinput").press("Enter")
            dialog = self.page.locator("#conference-results")
            await expect(dialog).to_be_visible()
            await expect(dialog).to_contain_text("Science <Meeting>")
            if action == "OK":
                await expect(dialog.get_by_role("button", name="OK")).to_be_disabled()
                await dialog.get_by_role("radio").check()
            await dialog.get_by_role("button", name=action).click()
            await expect(dialog).to_be_hidden()
            if action == "Cancel":
                self.assertEqual(len(requests), 1)
        await expect(self.page.locator('[data-poster-id="11"] .poster-conference')).to_have_text("Science <Meeting>")
        self.assertEqual(requests[-1], (
            "/conferences/poster/11/select", {"index": 0, "search_id": "token"},
        ))
        self.assertEqual(self.errors, [])

    async def test_poster_card_fits_narrow_viewport(self) -> None:
        self.prompt_on_connect = False
        request = wikkit.Request({
            "type": "http", "method": "GET", "path": "/posters/list",
            "headers": [], "query_string": b"", "state": {"user_id": 7},
        })
        rendered = wikkit.render_page(
            request, "posters/list.html", "posters-list", items=[self.current_poster],
            q="", sort="name", direction="asc", view="list", notice=None,
        )
        await self.page.route("**/posters/list", lambda route: route.fulfill(
            body=rendered.body, content_type="text/html",
        ))
        await self.page.set_viewport_size({"width": 320, "height": 800})
        await self.page.goto("http://wikkit.test/posters/list")
        card = self.page.locator(".poster-card")
        self.assertLessEqual(
            await card.evaluate("element => element.getBoundingClientRect().right"),
            await self.page.evaluate("window.innerWidth"),
        )

    async def test_continue_buttons_are_centered_with_a_blank_line(self) -> None:
        self.prompt_on_connect = False
        await self.page.goto("http://wikkit.test/layout/dimensions")
        await self.page.evaluate("""async () => {
            await window.wikkit.say('<p><span>First message.</span><button>Continue</button><button>Other</button></p>');
            await window.wikkit.say('<p><span>Previous message.</span></p>');
            await window.wikkit.say('<button>Continue</button>');
        }""")
        layout = await self.page.evaluate("""() => {
            const buttons = [...document.querySelectorAll("#chatlog button.continue-action")];
            return buttons.map((button, index) => {
                const text = document.querySelectorAll("#chatlog span")[index];
                const range = document.createRange();
                range.selectNodeContents(text);
                const buttonRect = button.getBoundingClientRect();
                const parentRect = button.parentElement.getBoundingClientRect();
                return {
                    alignment: (buttonRect.left + buttonRect.right - parentRect.left - parentRect.right) / 2,
                    gap: buttonRect.top - range.getBoundingClientRect().bottom,
                    lineHeight: parseFloat(getComputedStyle(document.querySelector("#chatbot")).lineHeight),
                };
            });
        }""")
        self.assertEqual(len(layout), 2)
        for item in layout:
            self.assertAlmostEqual(item["alignment"], 0, delta=1)
            self.assertGreaterEqual(item["gap"], item["lineHeight"])
        self.assertEqual(self.errors, [])

    async def test_upload_finish_button_is_centered_and_redirects(self) -> None:
        from routers import content as content_routes
        from tests.test_content import ITEM

        request = wikkit.Request({
            "type": "http", "method": "GET", "path": "/content/upload",
            "headers": [], "query_string": b"", "state": {"user_id": 7},
        })
        prompt = content_routes.UPLOAD_PROMPT.format(finish_button=content_routes.FINISH_BUTTON)
        rendered = wikkit.render_page(
            request, "content/upload.html", "content-upload", prompt,
            items=[ITEM], accept=".pdf", finish_prompt=prompt,
        )
        posted = []

        async def finish(route) -> None:
            posted.append(route.request.post_data_json)
            await route.fulfill(json={"ok": True, "redirect": "/content/extract"})

        await self.page.route("**/content/upload", lambda route: route.fulfill(
            body=rendered.body, content_type="text/html",
        ))
        await self.page.route("**/content/finished", finish)
        await self.page.route("**/content/extract", lambda route: route.fulfill(body="Extract"))
        self.prompt_on_connect = False
        await self.page.goto("http://wikkit.test/content/upload")
        button = self.page.locator('#chatlog button[data-does="finished-uploading"]')
        await expect(button).to_be_visible()
        await expect(button).to_have_text("Continue")
        alignment = await button.evaluate("""button => {
            const buttonRect = button.getBoundingClientRect();
            const parentRect = button.parentElement.getBoundingClientRect();
            return (buttonRect.left + buttonRect.right - parentRect.left - parentRect.right) / 2;
        }""")
        self.assertAlmostEqual(alignment, 0, delta=1)
        await button.click()
        await self.page.wait_for_url("**/content/extract")
        self.assertEqual(posted, [{}])
        self.assertEqual(self.errors, [])

    async def test_standard_page_content_uses_dm_sans(self) -> None:
        await self.page.goto("http://wikkit.test/layout/dimensions")
        for selector in ("body", "main"):
            self.assertEqual(
                await self.page.locator(selector).evaluate("element => getComputedStyle(element).fontFamily"),
                '"DM Sans", system-ui, sans-serif',
            )
        self.assertEqual(self.errors, [])

    async def test_dimension_choice_saves_only_when_continued(self) -> None:
        posted = []

        async def dimensions(route) -> None:
            if route.request.method != "POST":
                await route.fallback()
                return
            posted.append(route.request.post_data_json)
            await route.fulfill(json={"ok": True, "redirect": "/layout/template?from=dimensions"})

        await self.page.route("**/layout/dimensions", dimensions)
        await self.page.route("**/layout/template*", lambda route: route.fulfill(body="Templates"))
        await self.page.goto("http://wikkit.test/layout/dimensions")
        await expect(self.page.locator("#dimension-selection-continue")).to_have_count(0)
        choice = self.page.get_by_role("button", name="36 by 24 in, width by height")
        await choice.click()
        await expect(choice).to_have_attribute("aria-pressed", "true")
        await expect(self.page.get_by_role("button", name="48 by 36 in, width by height")).to_have_attribute(
            "aria-pressed", "false",
        )
        self.assertEqual(posted, [])
        await expect(self.page.locator("#chatlog #dimension-selection-continue")).to_have_text("Continue")
        await self.page.locator("#dimension-selection-continue").click()
        await self.page.wait_for_url("**/layout/template?from=dimensions", timeout=2000)
        self.assertEqual(posted, [{"dimensions": "24 in x 36 in"}])
        self.assertEqual(self.errors, [])

    async def test_dimension_continue_requires_a_selection_without_saved_dimensions(self) -> None:
        self.current_poster = posters.Poster(11, "Poster", None, None, None, None, None, False, None, units="in")
        await self.page.goto("http://wikkit.test/layout/dimensions")
        next_button = self.page.locator("#dimension-selection-continue")
        await expect(next_button).to_have_count(0)
        choice = self.page.get_by_role("button", name="36 by 24 in, width by height")
        await choice.click()
        await expect(next_button).to_be_enabled()
        await self.page.get_by_role("button", name="portrait", exact=True).click()
        await self.page.get_by_role("button", name="landscape", exact=True).click()
        await expect(choice).to_have_attribute("aria-pressed", "true")
        self.assertEqual(self.errors, [])

    async def test_dimension_choice_cancels_pending_custom_save(self) -> None:
        posted = []

        async def dimensions(route) -> None:
            if route.request.method != "POST":
                await route.fallback()
                return
            posted.append(route.request.post_data_json)
            await route.fulfill(json={"ok": True, "redirect": "/layout/template?from=dimensions"})

        await self.page.route("**/layout/dimensions", dimensions)
        await self.page.route("**/layout/template*", lambda route: route.fulfill(body="Templates"))
        await self.page.goto("http://wikkit.test/layout/dimensions")
        await self.page.evaluate("""() => {
            const input = document.querySelector("#poster-dimensions");
            input.value = "20 in x 40 in";
            input.dispatchEvent(new Event("input", {bubbles: true}));
            document.querySelector('[aria-label="36 by 24 in, width by height"]').click();
        }""")
        await self.page.wait_for_timeout(500)
        self.assertEqual(posted, [])
        await self.page.locator("#dimension-selection-continue").click()
        await self.page.wait_for_url("**/layout/template?from=dimensions")
        self.assertEqual(posted, [{"dimensions": "24 in x 36 in"}])
        self.assertEqual(self.errors, [])

    async def test_saved_square_dimensions_keep_available_filters(self) -> None:
        self.current_poster = posters.Poster(11, "Poster", None, 100, 100, None, None, False, None, units="cm")
        await self.page.route("**/layout/template*", lambda route: route.fulfill(body="Templates"))
        await self.page.goto("http://wikkit.test/layout/dimensions")
        await expect(self.page.locator('[data-orientation="landscape"]')).to_have_attribute("aria-pressed", "true")
        await self.page.get_by_role("button", name="portrait", exact=True).click()
        await expect(self.page.locator("#dimension-sizes button").first).to_be_visible()
        await expect(self.page.locator("#dimension-selection-continue")).to_have_count(0)
        await self.page.locator("#dimension-sizes button").first.click()
        await expect(self.page.locator("#chatlog #dimension-selection-continue")).to_be_enabled()
        self.assertEqual(self.errors, [])

    async def test_editor_dimensions_highlight_current_and_return(self) -> None:
        self.prompt_on_connect = False
        await self.page.route("**/layout/edit", lambda route: route.fulfill(body="Poster"))
        await self.page.goto("http://wikkit.test/layout/dimensions?from=editor")
        await expect(self.page.locator("#current-dimensions")).to_contain_text("48 x 36 in")
        await expect(self.page.locator('[data-unit="in"]')).to_have_class("current-dimension")
        await expect(self.page.locator('[data-orientation="landscape"]')).to_have_class("current-dimension")
        current = self.page.get_by_role("button", name="48 by 36 in, width by height")
        await expect(current).to_have_attribute("aria-current", "true")
        await self.page.get_by_role("button", name="cm", exact=True).click()
        await expect(self.page.locator('[data-unit="in"]')).to_have_class("current-dimension")
        await expect(self.page.locator("#dimension-selection-continue")).to_have_text("Return to poster layout")
        await self.page.locator("#dimension-selection-continue").click()
        await self.page.wait_for_url("**/layout/edit")
        self.assertEqual(self.errors, [])

    async def test_editor_square_and_custom_dimensions_and_picker_save(self) -> None:
        self.prompt_on_connect = False
        self.current_poster = posters.Poster(11, "Poster", None, 100, 100, None, None, False, None, units="cm")
        posted = []

        async def dimensions(route) -> None:
            if route.request.method != "POST":
                await route.fallback()
                return
            posted.append(route.request.post_data_json)
            await route.fulfill(json={"ok": True, "redirect": "/layout/edit"})

        await self.page.route("**/layout/dimensions", dimensions)
        await self.page.route("**/layout/edit", lambda route: route.fulfill(body="Poster"))
        await self.page.goto("http://wikkit.test/layout/dimensions?from=editor")
        await expect(self.page.locator('[data-orientation="square"]')).to_have_class("current-dimension")
        await expect(self.page.get_by_role("button", name="100 by 100 cm, width by height")).to_have_attribute(
            "aria-current", "true",
        )
        await self.page.get_by_role("button", name="100 by 100 cm, width by height").click()
        self.assertEqual(posted, [])
        await expect(self.page.locator("#dimension-selection-continue")).to_have_text("Return to poster layout")
        await self.page.locator("#dimension-selection-continue").click()
        await self.page.wait_for_url("**/layout/edit")
        self.assertEqual(posted, [{"dimensions": "100 cm x 100 cm", "from_editor": True}])
        self.current_poster = posters.Poster(11, "Poster", None, 101.5, 97, None, None, False, None, units="cm")
        await self.page.goto("http://wikkit.test/layout/dimensions?from=editor")
        await expect(self.page.locator("#current-dimensions")).to_contain_text("101.5 x 97 cm")
        await expect(self.page.locator("#dimension-sizes [aria-current]")).to_have_count(0)
        self.assertEqual(self.errors, [])

    async def test_editor_wikkit_return_button_sends_response(self) -> None:
        self.prompt_on_connect = False
        await self.page.route("**/layout/edit", lambda route: route.fulfill(body="Poster"))
        await self.page.goto("http://wikkit.test/layout/dimensions?from=editor")
        self.socket.send(json.dumps({
            "say": '<button data-sends="return">Return to Poster</button>',
            "command": {"does": "request-response"},
        }))
        await self.page.locator('#chatlog button[data-sends="return"]').click()
        async with asyncio.timeout(2):
            while "return" not in self.messages:
                await asyncio.sleep(0.01)
        self.socket.send(json.dumps({"command": {"does": "redirect", "payload": "/layout/edit"}}))
        await self.page.wait_for_url("**/layout/edit")
        self.assertEqual(self.errors, [])

    async def test_maximum_button_shows_continue_before_redirect(self) -> None:
        self.prompt_on_connect = False
        await self.page.route("**/layout/template*", lambda route: route.fulfill(body="Templates"))
        await self.page.goto("http://wikkit.test/layout/dimensions")
        self.socket.send(json.dumps({
            "say": '<p>Set the maximum dimensions?</p>'
                   '<button class="action" data-sends="ok">Set the dimensions to maximum</button>',
            "command": {"does": "request-response"},
        }))
        maximum = self.page.get_by_role("button", name="Set the dimensions to maximum")
        await maximum.click()
        await expect(maximum).to_be_disabled()
        async with asyncio.timeout(2):
            while "ok" not in self.messages:
                await asyncio.sleep(0.01)
        self.assertIn("ok", self.messages)
        self.socket.send(json.dumps({
            "command": {"does": "maximum-dimensions-ready"},
        }))
        await expect(self.page.locator("#chatlog #dimension-selection-continue")).to_have_text("Continue")
        self.assertIn("/layout/dimensions", self.page.url)
        await self.page.locator("#chatlog #dimension-selection-continue").click()
        await self.page.wait_for_url("**/layout/template?from=dimensions")
        self.assertEqual(self.errors, [])

    async def test_invalid_dimension_choice_shows_error_and_allows_retry(self) -> None:
        posted = []

        async def dimensions(route) -> None:
            if route.request.method != "POST":
                await route.fallback()
                return
            posted.append(route.request.post_data_json)
            if len(posted) == 1:
                await route.fulfill(status=422, json={
                    "errors": ["Poster width is too big."],
                    "preview": {"width": 36, "height": 24, "units": "in"},
                })
            else:
                await route.fulfill(json={"ok": True, "redirect": "/layout/template?from=dimensions"})

        await self.page.route("**/layout/dimensions", dimensions)
        await self.page.route("**/layout/template*", lambda route: route.fulfill(body="Templates"))
        await self.page.goto("http://wikkit.test/layout/dimensions")
        choice = self.page.get_by_role("button", name="36 by 24 in, width by height")
        await choice.click()
        await self.page.locator("#dimension-selection-continue").click()
        await expect(self.page.locator("#dimension-picker-status")).to_have_text("Poster width is too big.")
        await expect(self.page.locator("#dimension-correction")).to_be_visible()
        await expect(self.page.locator("#poster-dimensions")).to_have_value("24 in x 36 in")
        await expect(choice).to_be_enabled()
        await self.page.locator("#dimension-selection-continue").click()
        await self.page.wait_for_url("**/layout/template?from=dimensions")
        self.assertEqual(posted, [{"dimensions": "24 in x 36 in"}] * 2)
        self.assertEqual(self.errors, [])

    async def test_continue_submits_correction_edited_before_debounce(self) -> None:
        posted = []

        async def dimensions(route) -> None:
            if route.request.method != "POST":
                await route.fallback()
                return
            posted.append(route.request.post_data_json)
            if len(posted) == 1:
                await route.fulfill(status=422, json={
                    "errors": ["Poster width is too big."],
                    "preview": {"width": 36, "height": 24, "units": "in"},
                })
            else:
                await route.fulfill(json={"ok": True, "redirect": "/layout/template?from=dimensions"})

        await self.page.route("**/layout/dimensions", dimensions)
        await self.page.route("**/layout/template*", lambda route: route.fulfill(body="Templates"))
        await self.page.goto("http://wikkit.test/layout/dimensions")
        await self.page.get_by_role("button", name="36 by 24 in, width by height").click()
        await self.page.locator("#dimension-selection-continue").click()
        await expect(self.page.locator("#dimension-picker-status")).to_have_text("Poster width is too big.")
        await self.page.locator("#poster-dimensions").evaluate("""input => {
            input.value = "20 in x 30 in";
            input.dispatchEvent(new Event("input", { bubbles: true }));
            document.querySelector("#dimension-selection-continue").click();
        }""")
        await self.page.wait_for_url("**/layout/template?from=dimensions")
        self.assertEqual(posted, [
            {"dimensions": "24 in x 36 in"},
            {"dimensions": "20 in x 30 in"},
        ])
        self.assertEqual(self.errors, [])

    async def test_every_dimension_size_can_be_selected(self) -> None:
        posted = []

        async def reject_size(route) -> None:
            if route.request.method != "POST":
                await route.fallback()
                return
            posted.append(route.request.post_data_json["dimensions"])
            await route.fulfill(status=422, json={"errors": ["Size is not allowed."]})

        await self.page.route("**/layout/dimensions", reject_size)
        await self.page.goto("http://wikkit.test/layout/dimensions")
        sizes = self.page.locator("#dimension-sizes button")
        await expect(self.page.locator("#dimension-accept")).to_have_count(0)
        for unit in ("in", "cm", "mm"):
            await self.page.get_by_role("button", name=unit, exact=True).click()
            for orientation in ("landscape", "portrait"):
                await self.page.get_by_role("button", name=orientation, exact=True).click()
                for index in range(await sizes.count()):
                    choice = sizes.nth(index)
                    width, height_and_unit = (await choice.inner_text()).split(" × ")
                    height, label_unit = height_and_unit.split()
                    await choice.click(timeout=2000)
                    await expect(choice).to_have_attribute("aria-pressed", "true")
                    await self.page.locator("#dimension-selection-continue").click()
                    self.assertEqual(posted[-1], f"{height} {label_unit} x {width} {label_unit}")
                    await expect(self.page.locator("#dimension-picker-status")).to_have_text("Size is not allowed.")
                    await expect(self.page.locator("#dimension-correction")).to_be_visible()
        self.assertEqual(self.errors, [])

    async def test_dimension_sizes_are_accessible_after_closing_chat_on_small_screen(self) -> None:
        async def reject_size(route) -> None:
            if route.request.method != "POST":
                await route.fallback()
                return
            await route.fulfill(status=422, json={"errors": ["Size is not allowed."]})

        await self.page.route("**/layout/dimensions", reject_size)
        await self.page.set_viewport_size({"width": 390, "height": 844})
        await self.page.goto("http://wikkit.test/layout/dimensions")
        await self.page.locator("#chatlog").get_by_text("Enter your poster height x width.").wait_for()
        await self.page.get_by_role("button", name="Close Wikkit").click()
        sizes = self.page.locator("#dimension-sizes button")
        for index in range(await sizes.count()):
            choice = sizes.nth(index)
            await choice.evaluate("""button => {
                const menuBottom = document.querySelector(".basic-menu").getBoundingClientRect().bottom;
                window.scrollBy(0, button.getBoundingClientRect().top - menuBottom - 8);
            }""")
            await choice.click(timeout=2000)
            await expect(choice).to_be_enabled()
        self.assertEqual(self.errors, [])

    async def test_dimension_picker_shows_exact_source_sizes_and_proportions(self) -> None:
        await self.page.goto("http://wikkit.test/layout/dimensions")
        pairs = json.loads(
            (Path(__file__).resolve().parent.parent / "stipulations" / "sizes.json").read_text()
        )["poster_dimension_pairs"]
        for unit in ("in", "cm", "mm"):
            await self.page.get_by_role("button", name=unit, exact=True).click()
            for orientation in ("landscape", "portrait"):
                await self.page.get_by_role("button", name=orientation, exact=True).click()
                expected = []
                for pair in pairs:
                    for width, height, source_unit, *_ in pair:
                        if (source_unit == "in") != (unit == "in"):
                            continue
                        if not (width > height if orientation == "landscape" else height > width):
                            continue
                        factor = 1 if source_unit == unit else 10 if unit == "mm" else 0.1
                        expected.append((width * factor, height * factor))
                rectangles = await self.page.locator(".dimension-size").evaluate_all("""buttons =>
                    buttons.map(button => ({
                        label: button.getAttribute('aria-label'),
                        width: parseFloat(button.firstElementChild.style.width),
                        height: parseFloat(button.firstElementChild.style.height),
                        buttonRect: button.getBoundingClientRect().toJSON(),
                        posterRect: button.firstElementChild.getBoundingClientRect().toJSON(),
                        labelRect: button.lastElementChild.getBoundingClientRect().toJSON(),
                        paddingTop: parseFloat(getComputedStyle(button).paddingTop),
                        gap: parseFloat(getComputedStyle(button).rowGap),
                    }))
                """)
                self.assertEqual(len(rectangles), len(expected))
                for rectangle, (width, height) in zip(rectangles, expected):
                    self.assertEqual(rectangle["label"], f"{width:g} by {height:g} {unit}, width by height")
                    self.assertAlmostEqual(rectangle["width"] / rectangle["height"], width / height, places=5)
                    button = rectangle["buttonRect"]
                    poster = rectangle["posterRect"]
                    label = rectangle["labelRect"]
                    self.assertAlmostEqual(poster["x"] + poster["width"] / 2,
                                           button["x"] + button["width"] / 2, delta=1)
                    self.assertAlmostEqual(poster["y"] + poster["height"] / 2,
                                           (button["y"] + rectangle["paddingTop"] + label["y"]
                                            - rectangle["gap"]) / 2, delta=1)
        self.assertEqual(self.errors, [])

    async def test_chatbot_fixed_panel_restores_legacy_content_and_animates(self) -> None:
        self.prompt_on_connect = False
        self.clear_chat = False
        await self.page.add_init_script("""(() => {
            sessionStorage.setItem('wikkit.chatbot', JSON.stringify({
                content: '<header class="chatbot-handle">Wikkit</header>'
                    + '<div id="chatlog"><div class="chat">Saved conversation<button>Continue</button></div></div>'
                    + '<div id="chatinput"></div><span class="chatbot-resize"></span>',
                geometry: {left: 100, top: 100, width: 400, height: 300},
            }));
        })()""")
        await self.page.goto("http://wikkit.test/layout/dimensions")
        chatbot = self.page.locator("#chatbot")
        await expect(chatbot).to_be_visible()
        await expect(chatbot.locator("#chatlog")).to_contain_text("Saved conversation")
        await expect(chatbot.locator("#chatlog button.continue-action")).to_have_count(1)
        await expect(chatbot.locator(".chatbot-resize")).to_have_count(0)
        viewport = self.page.viewport_size
        menu_bottom = await self.page.locator(".basic-menu").evaluate(
            "element => element.getBoundingClientRect().bottom",
        )
        box = await chatbot.bounding_box()
        self.assertAlmostEqual(box["x"], viewport["width"] - 256, delta=0.1)
        self.assertAlmostEqual(box["y"], menu_bottom, delta=0.1)
        self.assertAlmostEqual(box["width"], 256, delta=0.1)
        self.assertAlmostEqual(box["height"], viewport["height"] - menu_bottom, delta=0.1)
        header = await chatbot.locator(".chatbot-handle").bounding_box()
        await self.page.mouse.move(header["x"] + 40, header["y"] + 20)
        await self.page.mouse.down()
        await self.page.mouse.move(header["x"] - 60, header["y"] + 60)
        await self.page.mouse.up()
        self.assertEqual((await chatbot.bounding_box())["x"], viewport["width"] - 256)

        transitions = await self.page.evaluate("""async () => {
            const bot = document.querySelector('#chatbot');
            const samples = [];
            for (const command of ['hide-chat', 'show-chat']) {
                await window.wikkit.execute({does: command});
                const frames = [];
                const start = performance.now();
                do {
                    await new Promise(requestAnimationFrame);
                    const rect = bot.getBoundingClientRect();
                    frames.push({width: rect.width, right: rect.right});
                } while (performance.now() - start < 550);
                samples.push(frames);
            }
            return samples;
        }""")
        for frames in transitions:
            self.assertTrue(all(abs(frame["right"] - viewport["width"]) < 1 for frame in frames))
        self.assertGreater(transitions[0][0]["width"], transitions[0][-1]["width"] + 100)
        self.assertAlmostEqual(transitions[0][-1]["width"], 0, delta=1)
        self.assertGreater(transitions[1][-1]["width"], transitions[1][0]["width"] + 100)
        self.assertAlmostEqual(transitions[1][-1]["width"], 256, delta=1)

        await self.page.set_viewport_size({"width": 200, "height": 400})
        await self.page.wait_for_function("""() =>
            Math.abs(document.querySelector('#chatbot').getBoundingClientRect().top
                - Math.min(innerHeight, document.querySelector('.basic-menu').getBoundingClientRect().bottom)) < 0.1
        """)
        menu_bottom = await self.page.locator(".basic-menu").evaluate(
            "element => Math.min(innerHeight, element.getBoundingClientRect().bottom)",
        )
        box = await chatbot.bounding_box()
        self.assertAlmostEqual(box["x"], 0, delta=0.1)
        self.assertAlmostEqual(box["y"], menu_bottom, delta=0.1)
        self.assertAlmostEqual(box["width"], 200, delta=0.1)
        self.assertAlmostEqual(box["height"], 400 - menu_bottom, delta=0.1)
        midpoint = await self.page.evaluate("""async () => {
            await window.wikkit.execute({does: 'hide-chat'});
            await new Promise(resolve => setTimeout(resolve, 220));
            const rect = document.querySelector('#chatbot').getBoundingClientRect();
            return {width: rect.width, right: rect.right};
        }""")
        self.assertGreater(midpoint["width"], 0)
        self.assertLess(midpoint["width"], 200)
        self.assertAlmostEqual(midpoint["right"], 200, delta=1)
        self.assertNotIn("geometry", await self.page.evaluate(
            "JSON.parse(sessionStorage.getItem('wikkit.chatbot'))",
        ))
        self.assertEqual(self.errors, [])

    async def test_chatbot_tracks_menu_height_changes(self) -> None:
        self.prompt_on_connect = False
        await self.page.goto("http://wikkit.test/layout/dimensions")
        await self.page.locator(".basic-menu").evaluate(
            "element => element.style.paddingBottom = '70px'",
        )
        await self.page.wait_for_function("""() =>
            Math.abs(document.querySelector('#chatbot').getBoundingClientRect().top
                - document.querySelector('.basic-menu').getBoundingClientRect().bottom) < 0.1
        """)
        menu_bottom = await self.page.locator(".basic-menu").evaluate(
            "element => element.getBoundingClientRect().bottom",
        )
        box = await self.page.locator("#chatbot").bounding_box()
        self.assertAlmostEqual(box["y"], menu_bottom, delta=0.1)
        self.assertAlmostEqual(box["height"] + box["y"], self.page.viewport_size["height"], delta=0.1)
        self.assertEqual(self.errors, [])

    async def test_main_content_tracks_chatbot_during_transitions(self) -> None:
        self.prompt_on_connect = False
        await self.page.goto("http://wikkit.test/layout/dimensions")
        for width in (900, 200):
            with self.subTest(width=width):
                await self.page.set_viewport_size({"width": width, "height": 600})
                for _ in range(5):
                    edges = await self.page.evaluate("""() => ({
                        panelLeft: document.querySelector('#chatbot').getBoundingClientRect().left,
                        contentRight: document.querySelector('main').getBoundingClientRect().right,
                    })""")
                    self.assertAlmostEqual(edges["panelLeft"], edges["contentRight"], delta=1)
                    await self.page.wait_for_timeout(30)
                await self.page.wait_for_timeout(500)
                frames = await self.page.evaluate("""async () => {
                    const bot = document.querySelector('#chatbot');
                    const main = document.querySelector('main');
                    const samples = [];
                    for (const command of ['hide-chat', 'show-chat']) {
                        await window.wikkit.execute({does: command});
                        const frames = [];
                        const start = performance.now();
                        do {
                            await new Promise(requestAnimationFrame);
                            frames.push({
                                panelLeft: bot.getBoundingClientRect().left,
                                contentRight: main.getBoundingClientRect().right,
                            });
                        } while (performance.now() - start < 550);
                        samples.push(frames);
                    }
                    return samples;
                }""")
                for transition in frames:
                    self.assertGreater(len(transition), 2)
                    for frame in transition:
                        self.assertAlmostEqual(frame["panelLeft"], frame["contentRight"], delta=1)
                self.assertAlmostEqual(frames[0][-1]["contentRight"], width, delta=1)
                self.assertAlmostEqual(frames[1][-1]["contentRight"], max(width - 256, 0), delta=1)
        await self.page.set_viewport_size({"width": 900, "height": 600})
        await self.page.wait_for_timeout(500)
        frames = await self.page.evaluate("""async () => {
            document.body.style.setProperty('--chat-window-transition', '150ms');
            await wikkit.execute({does: 'hide-chat'});
            await new Promise(resolve => setTimeout(resolve, 50));
            await wikkit.execute({does: 'show-chat'});
            const frames = [];
            const start = performance.now();
            do {
                await new Promise(requestAnimationFrame);
                frames.push({
                    panelLeft: document.querySelector('#chatbot').getBoundingClientRect().left,
                    contentRight: document.querySelector('main').getBoundingClientRect().right,
                });
            } while (performance.now() - start < 200);
            return frames;
        }""")
        for frame in frames:
            self.assertAlmostEqual(frame["panelLeft"], frame["contentRight"], delta=1)
        self.assertAlmostEqual(frames[-1]["contentRight"], 644, delta=1)
        self.assertEqual(self.errors, [])

    async def test_chatbot_close_and_reopen_controls_restore_focus_and_state(self) -> None:
        self.prompt_on_connect = False
        await self.page.goto("http://wikkit.test/layout/dimensions")
        chatbot = self.page.locator("#chatbot")
        close = self.page.get_by_role("button", name="Close Wikkit")
        launcher = self.page.get_by_role("button", name="Open Wikkit")
        await close.click()
        await expect(launcher).to_be_focused()
        self.assertTrue(await chatbot.evaluate("element => element.inert"))
        await self.page.wait_for_function(
            "JSON.parse(sessionStorage.getItem('wikkit.chatbot'))['chat-hidden'] === true"
        )
        await self.page.reload()
        await expect(launcher).to_be_visible()
        await expect(launcher.locator(".fa-solid.fa-hat-wizard")).to_have_attribute("aria-hidden", "true")
        self.assertTrue(await chatbot.evaluate("element => element.inert"))
        await launcher.click()
        await expect(close).to_be_focused()
        self.assertFalse(await chatbot.evaluate("element => element.inert"))
        self.assertEqual(self.errors, [])

    async def test_chatlog_resizes_without_overlapping_input_during_transitions(self) -> None:
        self.prompt_on_connect = False
        await self.page.goto("http://wikkit.test/layout/dimensions")
        for height in (448, 192, 120):
            with self.subTest(height=height):
                samples = await self.page.evaluate("""async height => {
                    const bot = document.querySelector('#chatbot');
                    const log = document.querySelector('#chatlog');
                    const input = document.querySelector('#chatinput');
                    Object.assign(bot.style, {height: `${height}px`, minHeight: '0'});
                    log.textContent = 'A long conversation. '.repeat(100);
                    input.textContent = 'A long response. '.repeat(40);
                    const sample = () => {
                        const logRect = log.getBoundingClientRect();
                        const inputRect = input.getBoundingClientRect();
                        const botRect = bot.getBoundingClientRect();
                        return {logBottom: logRect.bottom, logHeight: logRect.height,
                                inputTop: inputRect.top, inputHeight: inputRect.height,
                                inputBottom: inputRect.bottom, botBottom: botRect.bottom};
                    };
                    const transitions = [];
                    await window.wikkit.execute({does: 'open-input'});
                    await new Promise(resolve => setTimeout(resolve, 600));
                    for (const command of ['close-input', 'open-input']) {
                        await window.wikkit.execute({does: command});
                        const frames = [];
                        const start = performance.now();
                        do {
                            await new Promise(requestAnimationFrame);
                            frames.push(sample());
                        } while (performance.now() - start < 600);
                        transitions.push(frames);
                    }
                    return transitions;
                }""", height)
                for command, frames in zip(("close-input", "open-input"), samples):
                    self.assertGreater(len(frames), 2)
                    for frame in frames:
                        self.assertLessEqual(frame["logBottom"], frame["inputTop"] + 0.1)
                        self.assertLessEqual(frame["inputBottom"], frame["botBottom"] + 0.1)
                    direction = 1 if command == "close-input" else -1
                    self.assertGreater(direction * (frames[-1]["logHeight"] - frames[0]["logHeight"]), 1)
                    self.assertGreater(direction * (frames[0]["inputHeight"] - frames[-1]["inputHeight"]), 1)
        self.assertEqual(self.errors, [])

    async def test_chatlog_ends_within_viewport_without_layout_controls(self) -> None:
        self.prompt_on_connect = False
        await self.page.goto("http://wikkit.test/layout/dimensions")
        self.assertEqual(await self.page.locator("#controls").count(), 0)
        bot_bottom = await self.page.locator("#chatbot").evaluate(
            "element => element.getBoundingClientRect().bottom",
        )
        self.assertAlmostEqual(bot_bottom, await self.page.evaluate("window.innerHeight"), delta=1)
        self.assertLessEqual(
            await self.page.locator("#chatlog").evaluate(
                "element => element.getBoundingClientRect().bottom"
            ),
            bot_bottom,
        )
        self.assertEqual(self.errors, [])

    async def test_signout_waits_for_login_button_without_a_socket(self) -> None:
        client = TestClient(app)
        self.addCleanup(client.close)
        client.cookies.set("presto_user", "Ada")
        response = client.get("/account/signout")
        await self.page.route(
            "**/account/signout",
            lambda route: route.fulfill(body=response.content, content_type="text/html"),
        )
        await self.page.route(
            "**/account/signin",
            lambda route: route.fulfill(body="<h1>Sign in</h1>", content_type="text/html"),
        )
        await self.page.add_init_script("""() => {
            sessionStorage.setItem('wikkit.chatbot', JSON.stringify({
                content: '<header class="chatbot-handle">Wikkit</header>'
                    + '<div id="chatlog"><div class="chat">'
                    + '<button data-sends="login" disabled>Sign in again</button>'
                    + '</div></div><div id="chatinput"></div>',
                geometry: {left: 0, top: 0, width: 400, height: 300},
            }));
        }""")
        await self.page.clock.install()
        await self.page.goto("http://testserver/account/signout")
        await self.page.clock.run_for(15000)
        button = self.page.locator('#chatlog button[data-sends="login"]')
        await expect(button).to_be_enabled()
        await expect(button).to_be_focused()
        await expect(self.page.locator("#chatlog")).to_contain_text(
            "Okay, Ada, I’ve signed you out",
        )
        self.assertFalse(hasattr(self, "socket"))
        self.assertEqual(
            await self.page.locator("main a").get_attribute("href"), "/account/signin",
        )
        await self.page.clock.run_for(180000)
        await expect(button).to_be_enabled()
        await expect(self.page.locator("#chatlog")).to_contain_text("Are you still there?")
        await button.click()
        await self.page.wait_for_url("**/account/signin")
        self.assertEqual(self.errors, [])

    async def test_signout_waits_for_login_button_before_redirecting(self) -> None:
        client = TestClient(app)
        self.addCleanup(client.close)
        response = client.get("/account/signout")
        await self.page.route(
            "**/account/signout",
            lambda route: route.fulfill(body=response.content, content_type="text/html"),
        )
        await self.page.route(
            "**/account/signin",
            lambda route: route.fulfill(body="<h1>Sign in</h1>", content_type="text/html"),
        )
        self.prompt_on_connect = False
        await self.page.goto("http://testserver/account/signout")
        button = self.page.locator('#chatlog button[data-sends="login"]')
        await expect(button).to_be_enabled()
        await expect(self.page.locator("#chatlog [aria-busy]")).to_have_count(0, timeout=15000)
        self.assertEqual(self.page.url, "http://testserver/account/signout")
        self.assertFalse(hasattr(self, "socket"))
        await button.click()
        await self.page.wait_for_url("**/account/signin")
        self.assertEqual(self.errors, [])

    async def test_input_starts_closed_on_later_pages(self) -> None:
        client = TestClient(app)
        self.addCleanup(client.close)
        signout = client.get("/account/signout")
        await self.page.route(
            "**/account/signout",
            lambda route: route.fulfill(body=signout.content, content_type="text/html"),
        )
        self.prompt_on_connect = False
        # Offline pages keep the default word timing; skip past the animation.
        await self.page.clock.install()
        await self.page.goto("http://wikkit.test/account/signout")
        await self.page.clock.run_for(15000)
        await expect(self.page.locator('#chatlog button[data-sends="login"]')).to_be_focused()
        # Without a socket, the sign-out page closes its own input while it waits.
        await expect(self.page.locator("#chatbot")).to_have_class(re.compile(r"\binput-closed\b"))
        self.assertTrue(await self.page.evaluate(
            "JSON.parse(sessionStorage.getItem('wikkit.chatbot'))['input-closed']"
        ))
        await self.page.goto("http://wikkit.test/layout/dimensions")
        chatbot = self.page.locator("#chatbot")
        await expect(chatbot).to_have_class(re.compile(r"\binput-closed\b"))
        chatinput = self.page.locator("#chatinput")
        await expect(chatinput).to_be_hidden()
        self.assertTrue(await chatinput.evaluate("element => element.inert"))
        await expect(chatinput).to_have_attribute("aria-hidden", "true")
        self.assertEqual(self.errors, [])

    async def test_new_page_does_not_restore_open_input(self) -> None:
        self.prompt_on_connect = False
        await self.page.goto("http://wikkit.test/layout/dimensions")
        await expect(self.page.locator("#chatinput")).to_be_hidden()
        self.assertTrue(await self.page.locator("#chatinput").evaluate("element => element.inert"))
        await self.page.evaluate("window.wikkit.execute({does: 'open-input'})")
        await self.page.wait_for_function(
            "JSON.parse(sessionStorage.getItem('wikkit.chatbot'))['input-closed'] === false"
        )
        await self.page.reload()
        await expect(self.page.locator("#chatbot")).to_have_class(re.compile(r"\binput-closed\b"))
        await expect(self.page.locator("#chatinput")).to_be_hidden()
        self.assertTrue(await self.page.locator("#chatinput").evaluate("element => element.inert"))

    async def test_log_buttons_close_input_before_running_their_action(self) -> None:
        self.prompt_on_connect = False
        await self.page.goto("http://wikkit.test/layout/dimensions")
        await self.page.evaluate("""async () => {
            registerWikkitCommands({commands: {checkInput: {does: () => {
                window.inputWasClosed = document.querySelector('#chatinput').inert;
            }}}});
            await wikkit.say('<p>Text</p><button data-does="checkInput"><span>Choose</span></button>');
            await wikkit.execute({does: 'open-input'});
        }""")
        chatinput = self.page.locator("#chatinput")
        await chatinput.fill("Draft")
        await self.page.locator("#chatlog p").click()
        await self.assert_response_available()
        await self.page.locator("#chatlog button span").click()
        await expect(chatinput).to_be_hidden()
        self.assertTrue(await chatinput.evaluate("element => element.inert"))
        await expect(chatinput).to_have_attribute("aria-hidden", "true")
        self.assertEqual(await chatinput.text_content(), "Draft")
        await self.page.wait_for_function("window.inputWasClosed === true")
        self.assertEqual(self.errors, [])

    async def test_embedded_ok_closes_input_and_button_can_reopen_it(self) -> None:
        self.prompt_on_connect = False
        await self.page.goto("http://wikkit.test/layout/dimensions")
        await self.page.evaluate("""async () => {
            await wikkit.say('<input><button data-does="open-input">Reopen</button>');
            await wikkit.execute({does: 'open-input'});
        }""")
        await self.page.locator("#chatlog button.embedded-ok").click()
        await expect(self.page.locator("#chatinput")).to_be_hidden()
        await self.page.locator('#chatlog button[data-does="open-input"]').click()
        await self.assert_response_available()
        self.assertEqual(self.errors, [])

    async def test_startup_commands_open_input_after_immediate_output(self) -> None:
        self.prompt_on_connect = False
        await self.page.goto("http://wikkit.test/layout/dimensions")
        await self.page.clock.install()
        await self.page.evaluate("""() => {
            wikkit.execute({does: 'configure', payload: {CHAT_WORD_INTERVAL: 400, CHAT_WORD_DEVIATION: 0}});
        }""")
        for command in ("request-response", "open-input"):
            with self.subTest(command=command):
                await self.page.evaluate("window.wikkit.execute({does: 'close-input'})")
                self.socket.send(json.dumps({
                    "say": "First second",
                    "command": {"does": command},
                }))
                await expect(self.page.locator("#chatlog [aria-busy]")).to_have_count(1)
                await expect(self.page.locator("#chatinput")).to_be_hidden()
                await self.page.clock.run_for(500)
                await self.assert_response_available()
        await self.page.evaluate("""async () => {
            await wikkit.execute({does: 'close-input'});
            wikkit.say('Local startup output');
        }""")
        self.socket.send(json.dumps({"command": {"does": "open-input"}}))
        await expect(self.page.locator("#chatlog [aria-busy]")).to_have_count(1)
        self.assertTrue(await self.page.locator("#chatinput").evaluate("element => element.inert"))
        await self.page.clock.run_for(1000)
        await self.assert_response_available()
        self.assertEqual(self.errors, [])

    async def start_timed_output(self) -> None:
        self.word_interval = 400
        self.word_deviation = 100
        self.prompt_on_connect = False
        await self.page.goto("http://wikkit.test/layout/dimensions")
        await self.page.clock.install()
        await self.page.clock.pause_at(datetime.now() + timedelta(seconds=1))

    async def test_output_preserves_html_whitespace_and_queues_commands(self) -> None:
        await self.start_timed_output()
        await self.page.evaluate("window.wikkit.execute({does: 'open-input'})")
        markup = '  First\t <strong>second</strong>\n\nthird  <button data-sends="ok">Done</button> '
        self.socket.send(json.dumps({
            "say": markup, "command": {"does": "close-input"},
        }))
        await self.page.locator("#chatlog .chat").wait_for()
        await self.page.wait_for_function(
            "document.querySelector('#chatlog .chat').textContent.includes('First')"
        )
        self.assertEqual(await self.page.locator("#chatlog .chat").text_content(), "  First\t Done")
        self.assertTrue(await self.page.locator("#chatlog .chat").evaluate("el => el.inert"))
        await self.page.clock.fast_forward(299)
        self.assertEqual(await self.page.locator("#chatlog strong").text_content(), "")
        await self.page.clock.fast_forward(201)
        self.assertEqual(await self.page.locator("#chatlog strong").text_content(), "second")
        self.assertFalse(await self.page.locator("#chatbot").evaluate(
            "el => el.classList.contains('input-closed')"
        ))
        self.socket.send(json.dumps({"say": "<p>Next message</p>"}))
        await self.page.clock.run_for(2000)
        await expect(self.page.locator("#chatlog .chat")).to_have_count(2)
        await self.page.clock.run_for(1000)
        await expect(self.page.locator("#chatlog [aria-busy]")).to_have_count(0)
        self.assertEqual(
            await self.page.locator("#chatlog .chat").first.text_content(),
            "  First\t second\n\nthird  Done ",
        )
        self.assertEqual(await self.page.locator("#chatlog strong").text_content(), "second")
        self.assertEqual(await self.page.locator("#chatlog button").get_attribute("data-sends"), "ok")
        self.assertEqual(await self.page.locator("#chatlog .chat").last.text_content(), "Next message")
        self.assertFalse(await self.page.locator("#chatlog .chat").first.evaluate("el => el.inert"))
        await expect(self.page.locator("#chatbot")).to_have_class("input-closed")
        self.assertEqual(self.errors, [])

    async def test_embedded_controls_render_in_full_before_text_finishes(self) -> None:
        await self.start_timed_output()
        await self.page.evaluate("""() => {
            window.wikkit.say(
                '<p>First second third</p>'
                + '<button data-sends="ok"><strong>Use these</strong> dimensions</button>'
                + '<label>Poster name <input value="My poster"></label>'
                + '<textarea>Full initial text</textarea>'
                + '<select><option>First option</option><option>Second option</option></select>'
            );
        }""")
        await expect(self.page.locator("#chatlog .chat")).to_have_attribute("aria-busy", "true")
        self.assertEqual(await self.page.locator("#chatlog p").text_content(), "First ")
        self.assertEqual(
            await self.page.locator("#chatlog button[data-sends]").text_content(),
            "Use these dimensions",
        )
        self.assertEqual(await self.page.locator("#chatlog input").input_value(), "My poster")
        self.assertEqual(await self.page.locator("#chatlog label").text_content(), "Poster name OK")
        self.assertEqual(await self.page.locator("#chatlog textarea").input_value(), "Full initial text")
        self.assertEqual(
            await self.page.locator("#chatlog option").all_text_contents(),
            ["First option", "Second option"],
        )
        self.assertEqual(await self.page.locator("#chatlog button.embedded-ok").all_text_contents(), ["OK", "OK"])
        await self.page.clock.run_for(1000)
        self.assertEqual(await self.page.locator("#chatlog p").text_content(), "First second third")
        await expect(self.page.locator("#chatlog [aria-busy]")).to_have_count(0)
        self.assertEqual(self.errors, [])

    async def test_word_delay_reaches_configured_jitter_bounds(self) -> None:
        await self.start_timed_output()
        for random, delay in ((0, 300), (0.5, 400), (0.999999, 500)):
            with self.subTest(random=random):
                await self.page.evaluate("""random => {
                    Math.random = () => random;
                    window.wikkit.say('one  \\t\\ntwo');
                }""", random)
                message = self.page.locator("#chatlog .chat").last
                await expect(message).to_have_attribute("aria-busy", "true")
                self.assertEqual(await message.text_content(), "one  \t\n")
                await self.page.clock.run_for(delay - 1)
                self.assertEqual(await message.text_content(), "one  \t\n")
                await self.page.clock.run_for(1)
                self.assertEqual(await message.text_content(), "one  \t\ntwo")
                self.assertIsNone(await message.get_attribute("aria-busy"))

    async def test_configure_updates_current_output_without_waiting_for_queue(self) -> None:
        await self.page.add_init_script("""{
            const OriginalWebSocket = WebSocket;
            window.WebSocket = class extends OriginalWebSocket {
                constructor(...args) {
                    super(...args);
                    this.addEventListener('message', event => {
                        const command = JSON.parse(event.data).command;
                        if (command?.does === 'configure') window.lastConfiguration = command.payload;
                    });
                }
            };
        }""")
        await self.start_timed_output()
        await self.page.evaluate("""() => {
            Math.random = () => 0.5;
            window.wikkit.say('one two three four');
        }""")
        message = self.page.locator("#chatlog .chat")
        self.assertEqual(await message.text_content(), "one ")
        self.socket.send(json.dumps({"command": {"does": "configure", "payload": {
            "CHAT_WORD_INTERVAL": 100, "CHAT_WORD_DEVIATION": 0,
        }}}))
        await self.page.wait_for_function("window.lastConfiguration?.CHAT_WORD_INTERVAL === 100")
        # The pending delay retains its original duration; later delays use the update.
        await self.page.clock.run_for(400)
        self.assertEqual(await message.text_content(), "one two ")
        await self.page.clock.run_for(99)
        self.assertEqual(await message.text_content(), "one two ")
        await self.page.clock.run_for(1)
        self.assertEqual(await message.text_content(), "one two three ")
        await self.page.evaluate("window.wikkit.execute({does: 'configure', payload: {CHAT_WORD_INTERVAL: 0}})")
        await self.page.clock.run_for(100)
        self.assertEqual(await message.text_content(), "one two three four")
        await self.page.evaluate("window.wikkit.say('five six seven')")
        await expect(self.page.locator("#chatlog .chat").last).to_have_text("five six seven")
        self.assertEqual(self.errors, [])

    async def test_configure_validates_updates_atomically_and_retains_other_values(self) -> None:
        await self.start_timed_output()
        for payload in (None, [], {"CHAT_WORD_INTERVAL": -1}, {"CHAT_WORD_INTERVAL": "100"},
                        {"CHAT_WORD_DEVIATION": 500}, {"CHAT_WORD_INTERVAL": 1.5}):
            with self.subTest(payload=payload):
                result = await self.page.evaluate("""async payload => {
                    try {
                        await window.wikkit.execute({does: 'configure', payload});
                        return 'accepted';
                    } catch (error) {
                        return error.name;
                    }
                }""", payload)
                self.assertIn(result, ("TypeError", "RangeError"))
        await self.page.evaluate("""async () => {
            await window.wikkit.execute({does: 'configure', payload: {custom: {enabled: true}}});
            Math.random = () => 0.5;
            window.wikkit.say('one two');
        }""")
        await self.page.clock.run_for(399)
        self.assertEqual(await self.page.locator("#chatlog .chat").text_content(), "one ")
        await self.page.clock.run_for(1)
        self.assertEqual(await self.page.locator("#chatlog .chat").text_content(), "one two")

    async def test_whitespace_only_and_inline_word_fragments(self) -> None:
        await self.start_timed_output()
        for markup, expected in ((" \t\n ", " \t\n "), ("hel<strong>lo</strong> \tworld", "hello \t")):
            with self.subTest(markup=markup):
                await self.page.evaluate("window.wikkit.execute({does: 'clear-chat'})")
                await self.page.evaluate("markup => { window.wikkit.say(markup); }", markup)
                self.assertEqual(await self.page.locator("#chatlog .chat").text_content(), expected)
                await self.page.clock.run_for(500)
        self.assertEqual(await self.page.locator("#chatlog .chat").text_content(), "hello \tworld")

    async def test_page_response_request_waits_for_prompt(self) -> None:
        await self.start_timed_output()
        await self.page.evaluate("""() => {
            window.wikkit.say('First second');
            window.response = window.wikkit.requestResponse();
        }""")
        self.assertEqual(await self.page.locator("#chatlog .chat").text_content(), "First ")
        self.assertFalse(await self.page.locator("#chatinput").evaluate(
            "el => document.activeElement === el"
        ))
        await self.page.clock.run_for(500)
        self.assertTrue(await self.page.locator("#chatinput").evaluate(
            "el => document.activeElement === el"
        ))
        await self.page.locator("#chatinput").fill("Okay")
        await self.page.locator("#chatinput").press("Enter")
        self.assertEqual(await self.page.evaluate("window.response"), "Okay")

    async def test_navigation_persists_complete_output_without_replaying(self) -> None:
        self.clear_chat = False
        await self.start_timed_output()
        await self.page.evaluate("() => { window.wikkit.say('one two three'); }")
        self.assertEqual(await self.page.locator("#chatlog .chat").text_content(), "one ")
        await self.page.reload()
        self.assertEqual(await self.page.locator("#chatlog .chat").text_content(), "one two three")
        await expect(self.page.locator("#chatlog [aria-busy]")).to_have_count(0)
        self.assertFalse(await self.page.locator("#chatlog .chat").evaluate("el => el.inert"))

    async def test_reload_and_navigation_clear_chat_by_default(self) -> None:
        self.prompt_on_connect = False
        await self.page.goto("http://wikkit.test/layout/dimensions")
        for omit_attribute in (False, True):
            with self.subTest(omit_attribute=omit_attribute):
                await self.page.evaluate("window.wikkit.say('Previous conversation')")
                await expect(self.page.locator("#chatlog")).to_contain_text("Previous conversation")
                self.omit_clear_chat = omit_attribute
                if omit_attribute:
                    await self.page.goto("http://wikkit.test/layout/dimensions?from=editor")
                else:
                    await self.page.reload()
                await expect(self.page.locator("#chatlog")).not_to_contain_text("Previous conversation")
        self.assertEqual(self.errors, [])

    async def test_zero_timing_outputs_immediately(self) -> None:
        self.prompt_on_connect = False
        await self.page.goto("http://wikkit.test/layout/dimensions")
        await self.page.evaluate("window.wikkit.say('one  two\\nthree')")
        self.assertEqual(await self.page.locator("#chatlog .chat").text_content(), "one  two\nthree")
        await expect(self.page.locator("#chatlog [aria-busy]")).to_have_count(0)

    async def test_all_output_paths_use_word_animation(self) -> None:
        await self.start_timed_output()
        await self.page.evaluate("Math.random = () => 0")
        for kind in ("say", "user", "page", "echo", "notice"):
            with self.subTest(kind=kind):
                await self.page.evaluate("window.wikkit.execute({does: 'clear-chat'})")
                if kind in ("say", "user"):
                    self.socket.send(json.dumps({kind: "first second"}))
                elif kind == "page":
                    await self.page.evaluate("() => { window.wikkit.say('first second'); }")
                elif kind == "echo":
                    await self.page.evaluate("window.wikkit.command('{\"value\": \"second\"}', true)")
                else:
                    self.socket.send(json.dumps({"command": {"does": "unknown-command"}}))
                message = self.page.locator("#chatlog .chat")
                await expect(message).to_have_attribute("aria-busy", "true")
                initial = await message.text_content()
                await self.page.clock.run_for(299)
                self.assertEqual(await message.text_content(), initial)
                await self.page.clock.run_for(5000)
                await expect(message).not_to_have_attribute("aria-busy")
                self.assertGreater(len(await message.text_content()), len(initial))
        self.assertEqual(self.errors, [])

    async def assert_response_available(self) -> None:
        chatbot = self.page.locator("#chatbot")
        await expect(chatbot).to_be_visible()
        self.assertFalse(await chatbot.evaluate("element => element.inert"))
        self.assertIsNone(await chatbot.get_attribute("aria-hidden"))
        chatinput = self.page.locator("#chatinput")
        await expect(chatinput).to_be_visible()
        self.assertFalse(await chatinput.evaluate("element => element.inert"))
        self.assertIsNone(await chatinput.get_attribute("aria-hidden"))
        self.assertEqual(self.errors, [])

    async def test_dimensions_prompt_reopens_persisted_hidden_chat(self) -> None:
        await self.page.goto("http://wikkit.test/layout/dimensions")
        await self.page.locator("#chatlog").get_by_text("Enter your poster height x width.").wait_for()
        await self.page.evaluate("window.wikkit.execute({does: 'hide-close'})")
        await self.page.wait_for_function(
            "JSON.parse(sessionStorage.getItem('wikkit.chatbot'))['chat-hidden'] === true"
        )
        await self.page.reload()
        await self.page.wait_for_function(
            "document.querySelectorAll('#chatlog .chat').length === 1"
        )
        await self.assert_response_available()

    async def test_request_aliases_reopen_hidden_chat_and_closed_input(self) -> None:
        await self.page.goto("http://wikkit.test/layout/dimensions")
        for command in ("request-response", "request"):
            with self.subTest(command=command):
                await self.page.evaluate("""async command => {
                    await window.wikkit.execute({does: 'hide-close'});
                    await window.wikkit.execute({does: command});
                }""", command)
                await self.assert_response_available()

    async def test_new_output_reveals_chat_without_reopening_input(self) -> None:
        await self.page.goto("http://wikkit.test/layout/dimensions")
        await self.page.locator("#chatlog").get_by_text("Enter your poster height x width.").wait_for()
        for output in ("say", "user", "page", "echo", "notice"):
            with self.subTest(output=output):
                await self.page.evaluate("window.wikkit.execute({does: 'hide-close'})")
                if output in ("say", "user"):
                    self.socket.send(json.dumps({output: f"<p>{output} output</p>"}))
                elif output == "page":
                    await self.page.evaluate("window.wikkit.say('<p>Page output</p>')")
                elif output == "echo":
                    await self.page.evaluate("window.wikkit.command('{}', true)")
                else:
                    self.socket.send(json.dumps({"command": {"does": "unknown-command"}}))
                chatbot = self.page.locator("#chatbot")
                await expect(chatbot).not_to_have_class("chat-hidden input-closed")
                await expect(chatbot).to_be_visible()
                self.assertFalse(await chatbot.evaluate("element => element.inert"))
                self.assertIsNone(await chatbot.get_attribute("aria-hidden"))
                await expect(chatbot).to_have_class("input-closed")
        self.assertEqual(self.errors, [])


class WikkitReplyTests(unittest.IsolatedAsyncioTestCase):
    def test_redirect_becomes_client_command(self) -> None:
        reply = chatbot.client_reply(dispatched({"type": "redirect", "url": "/wikkit/help"}))
        self.assertEqual(reply, {"command": {"does": "redirect", "payload": "/wikkit/help"}})

    def test_canonical_and_legacy_handler_results(self) -> None:
        for result in [
            {"say": "Hello", "command": {"does": "highlight", "payload": [{"id": 1}]}},
            {"user": "Hello", "client": {"action": "highlight", "payload": [{"id": 1}]}},
        ]:
            with self.subTest(result=result):
                self.assertEqual(chatbot.client_reply(dispatched(result)), {
                    "say": "Hello",
                    "command": {"does": "highlight", "payload": [{"id": 1}]},
                })

    def test_responses_are_selected_randomly(self) -> None:
        with patch.object(chatbot.random, "choice", return_value="Second") as choose:
            reply = chatbot.client_reply(dispatched({"responses": ["First", "Second"]}))
        choose.assert_called_once_with(["First", "Second"])
        self.assertEqual(reply, {"say": "Second"})

    def test_omitted_payload_is_not_changed_to_null(self) -> None:
        self.assertEqual(
            chatbot.client_reply(dispatched({"command": {"does": "highlight"}})),
            {"command": {"does": "highlight"}},
        )

    def test_invalid_results_raise_explicit_errors(self) -> None:
        for result in [
            {"responses": []}, {"say": 42}, {"command": "execute"},
            {"command": {"does": " "}},
        ]:
            with self.subTest(result=result), self.assertRaises((TypeError, ValueError)):
                chatbot.client_reply(dispatched(result))

    def test_unhandled_and_unsupported_results_tell_user(self) -> None:
        self.assertEqual(chatbot.client_reply(None), {"say": chatbot.UNHANDLED_MESSAGE})
        with self.assertLogs("wikkit", "WARNING"):
            reply = chatbot.client_reply(dispatched("<b>raw</b>"))
        self.assertEqual(reply, {"say": chatbot.UNHANDLED_MESSAGE})

    async def test_dispatch_failure_tells_user(self) -> None:
        stack = chatbot.IntentStack()
        with patch.object(stack, "dispatch", side_effect=RuntimeError("down")):
            with self.assertLogs("wikkit", "ERROR"):
                self.assertEqual(
                    await chatbot.respond(stack, "help"),
                    {"say": chatbot.FAILURE_MESSAGE},
                )

    async def test_overlong_message_is_not_dispatched(self) -> None:
        stack = chatbot.IntentStack()
        with patch.object(stack, "dispatch") as dispatch:
            reply = await chatbot.respond(stack, "x" * (chatbot.MAX_MESSAGE_LENGTH + 1))
        dispatch.assert_not_called()
        self.assertEqual(reply, {"say": chatbot.TOO_LONG_MESSAGE})


class WikkitSocketTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = ConfiguredTestClient(app)

    def test_socket_sends_configuration_before_output(self) -> None:
        with patch.dict(os.environ, {"CHAT_WORD_INTERVAL": "80", "CHAT_WORD_DEVIATION": "20"}):
            with TestClient(app).websocket_connect("/wikkit/ws") as socket:
                self.assertEqual(socket.receive_json(), {"command": {
                    "does": "configure",
                    "payload": {"CHAT_WORD_INTERVAL": 80, "CHAT_WORD_DEVIATION": 20},
                }})

    def test_editor_page_opens_input(self) -> None:
        with self.client.websocket_connect("/wikkit/ws") as socket:
            socket.send_json({"page": "layout-edit"})
            self.assertEqual(socket.receive_json(), {"command": {"does": "open-input"}})

    def test_memory_frame_stores_before_response_and_accepts_length_limit(self) -> None:
        async def workflow(session: chatbot.Chatbot, message: str) -> None:
            response = await session.request_response("Your answer?")
            await session.send({"say": f"{session.short_term_memory['answer']}: {response}"})

        with patch.object(chatbot.Chatbot, "handle_message", workflow):
            with self.client.websocket_connect("/wikkit/ws") as socket:
                socket.send_text("start")
                self.assertEqual(socket.receive_json()["say"], "Your answer?")
                socket.send_json({"memory": {
                    "id": 1, "scope": "session", "name": "answer", "value": "Ada",
                }})
                self.assertEqual(socket.receive_json(), {"memory": {"id": 1, "ok": True}})
                socket.send_text("Ada")
                self.assertEqual(socket.receive_json(), {"say": "Ada: Ada"})
            with self.client.websocket_connect("/wikkit/ws") as socket:
                socket.send_json({"memory": {
                    "id": 2, "scope": "session", "name": "answer", "value": "x" * 2000,
                }})
                self.assertEqual(socket.receive_json(), {"memory": {"id": 2, "ok": True}})
                socket.send_text("start")
                socket.receive_json()
                socket.send_text("Grace")
                self.assertEqual(socket.receive_json(), {"say": f"{'x' * 2000}: Grace"})

    def test_socket_dispatches_messages_through_one_intent_stack(self) -> None:
        stacks: list[chatbot.IntentStack] = []
        original_dispatch = chatbot.IntentStack.dispatch

        async def fake_dispatch(stack: chatbot.IntentStack, message: str):
            stacks.append(stack)
            if message == "help me":
                return dispatched({"type": "redirect", "url": "/wikkit/help"})
            return None

        with patch.object(chatbot.IntentStack, "dispatch", fake_dispatch):
            with self.client.websocket_connect("/wikkit/ws") as socket:
                socket.send_text("   ")
                socket.send_text("  help me  ")
                self.assertEqual(
                    socket.receive_json(),
                    {"command": {"does": "redirect", "payload": "/wikkit/help"}},
                )
                socket.send_text("undo")
                self.assertEqual(socket.receive_json(), {"say": chatbot.UNHANDLED_MESSAGE})
        self.assertIs(chatbot.IntentStack.dispatch, original_dispatch)
        self.assertEqual(len(stacks), 2)
        self.assertIs(stacks[0], stacks[1])

    def test_socket_closes_on_binary_message(self) -> None:
        with self.client.websocket_connect("/wikkit/ws") as socket:
            socket.send_bytes(b"\x00")
            with self.assertRaises(WebSocketDisconnect) as closed:
                socket.receive_text()
        self.assertEqual(closed.exception.code, 1003)

    def test_workflow_waits_for_response_before_continuing(self) -> None:
        async def workflow(session: chatbot.Chatbot, message: str) -> None:
            response = await session.request_response("Which conference?")
            await session.send({"say": f"{message}: {response}"})

        with patch.object(chatbot.Chatbot, "handle_message", workflow):
            with self.client.websocket_connect("/wikkit/ws") as socket:
                socket.send_text("start")
                self.assertEqual(socket.receive_json(), {
                    "say": "Which conference?",
                    "command": {"does": "request-response"},
                })
                socket.send_text("  ")
                socket.send_text("x" * (chatbot.MAX_MESSAGE_LENGTH + 1))
                self.assertEqual(socket.receive_json(), {
                    "say": chatbot.TOO_LONG_MESSAGE,
                    "command": {"does": "request-response"},
                })
                socket.send_text("  Example Conference  ")
                self.assertEqual(socket.receive_json(), {"say": "start: Example Conference"})

    def test_server_can_send_before_user_input(self) -> None:
        original_run = chatbot.Chatbot.run

        async def run(session: chatbot.Chatbot) -> None:
            await session.send({"command": {"does": "highlight", "payload": {"id": 1}}})
            await original_run(session)

        with patch.object(chatbot.Chatbot, "run", run):
            with self.client.websocket_connect("/wikkit/ws") as socket:
                self.assertEqual(socket.receive_json(), {
                    "command": {"does": "highlight", "payload": {"id": 1}},
                })

    def test_disconnect_cancels_waiting_workflow(self) -> None:
        cancelled = []

        async def workflow(session: chatbot.Chatbot, message: str) -> None:
            try:
                await session.request_response()
            except asyncio.CancelledError:
                cancelled.append(True)
                raise

        with patch.object(chatbot.Chatbot, "handle_message", workflow):
            with self.client.websocket_connect("/wikkit/ws") as socket:
                socket.send_text("start")
                self.assertEqual(socket.receive_json(), {"command": {"does": "request-response"}})
        self.assertEqual(cancelled, [True])


class WikkitAsyncTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.websocket = WebSocket({"type": "websocket", "state": {
            "user_id": 7, "poster_id": 11,
            "user": {"name": "Ada", "active": False, "count": 0},
            "poster": SimpleNamespace(title="A poster", author={"name": "Grace"}),
            "session": {"id": 42},
        }}, receive=AsyncMock(), send=AsyncMock())
        self.session = chatbot.Chatbot(self.websocket)
        store = AsyncMock()
        store.get.return_value = SimpleNamespace(editor=True, purchased=False)
        self.poster_store = store
        mocked = patch.object(posters, "store", return_value=store)
        mocked.start()
        self.addCleanup(mocked.stop)
        mocked = patch.object(editing, "_local", editing.LocalLeases())
        mocked.start()
        self.addCleanup(mocked.stop)

    async def test_embedded_memory_scopes_and_acknowledgements(self) -> None:
        self.session.user_memory = AsyncMock()
        self.session.long_term_memory = AsyncMock()
        with patch.object(self.websocket, "send_json", new_callable=AsyncMock) as send:
            for request_id, scope in enumerate(("session", "user", "poster"), 1):
                self.assertTrue(await self.session._remember_control(json.dumps({
                    "memory": {"id": request_id, "scope": scope, "name": "answer", "value": "Ada"},
                })))
                send.assert_awaited_with({"memory": {"id": request_id, "ok": True}})
        self.assertEqual(self.session.short_term_memory["answer"], "Ada")
        self.session.user_memory.set.assert_awaited_once_with("answer", "Ada")
        self.session.long_term_memory.set.assert_awaited_once_with("answer", "Ada")

    async def test_embedded_memory_rejects_invalid_frames_without_writes(self) -> None:
        valid = {"id": 1, "scope": "session", "name": "answer", "value": "Ada"}
        invalid = [
            None, {}, {**valid, "id": True}, {**valid, "scope": "other"},
            {**valid, "name": ""}, {**valid, "name": "x" * 2001},
            {**valid, "value": ""}, {**valid, "value": 42},
            {**valid, "value": "x" * 2001}, {**valid, "user_id": 5},
        ]
        with patch.object(self.websocket, "send_json", new_callable=AsyncMock) as send:
            for data in invalid:
                with self.subTest(data=data), self.assertLogs("wikkit", "WARNING"):
                    self.assertTrue(await self.session._remember_control(json.dumps({"memory": data})))
                    self.assertFalse(send.await_args.args[0]["memory"]["ok"])
        self.assertEqual(self.session.short_term_memory, {})

    async def test_poster_memory_requires_edit_privilege_and_edit_lease(self) -> None:
        self.session.long_term_memory = AsyncMock()
        frame = json.dumps({"memory": {
            "id": 1, "scope": "poster", "name": "answer", "value": "Ada",
        }})
        with patch.object(self.websocket, "send_json", new_callable=AsyncMock) as send:
            self.poster_store.get.return_value = SimpleNamespace(editor=False, purchased=False)
            await self.session._remember_control(frame)
            self.assertFalse(send.await_args.args[0]["memory"]["ok"])
            self.poster_store.get.return_value = SimpleNamespace(editor=True, purchased=False)
            await editing._local.touch(11, 8, acquire=True)
            await self.session._remember_control(frame)
            self.assertIn("another user", send.await_args.args[0]["memory"]["error"])
        self.session.long_term_memory.set.assert_not_awaited()

    async def test_poster_memory_rejects_missing_poster_identity(self) -> None:
        self.session.long_term_memory = AsyncMock()
        del self.websocket.state.poster_id
        frame = json.dumps({"memory": {
            "id": 1, "scope": "poster", "name": "answer", "value": "Ada",
        }})
        with patch.object(self.websocket, "send_json", new_callable=AsyncMock) as send:
            await self.session._remember_control(frame)
            self.assertFalse(send.await_args.args[0]["memory"]["ok"])
            self.assertIn("not available", send.await_args.args[0]["memory"]["error"])
        self.poster_store.get.assert_not_awaited()
        self.session.long_term_memory.set.assert_not_awaited()

    async def test_embedded_memory_unavailable_and_storage_failures_are_reported(self) -> None:
        with patch.object(self.websocket, "send_json", new_callable=AsyncMock) as send:
            for scope in ("user", "poster"):
                frame = json.dumps({"memory": {
                    "id": 1, "scope": scope, "name": "answer", "value": "Ada",
                }})
                with self.assertLogs("wikkit", "WARNING"):
                    await self.session._remember_control(frame)
                self.assertIn("unavailable", send.await_args.args[0]["memory"]["error"])
            self.session.long_term_memory = AsyncMock()
            for error in (RuntimeError("private database details"), ValueError("private schema details")):
                self.session.long_term_memory.set.side_effect = error
                with self.assertLogs("wikkit", "ERROR"):
                    await self.session._remember_control(frame)
                self.assertEqual(send.await_args.args[0]["memory"], {
                    "id": 1, "ok": False,
                    "error": "Wikkit could not store that value. Please try again.",
                })

    async def test_embedded_memory_does_not_consume_workflow_response(self) -> None:
        self.websocket._receive = AsyncMock(return_value={"type": "websocket.connect"})
        await self.websocket.accept()
        waiting = asyncio.create_task(self.session.request_response())
        await asyncio.sleep(0)
        self.websocket.receive = AsyncMock(side_effect=[
            {"type": "websocket.receive", "text": json.dumps({"memory": {
                "id": 1, "scope": "session", "name": "answer", "value": "Ada",
            }})},
            {"type": "websocket.receive", "text": "Ada"},
            {"type": "websocket.disconnect"},
        ])
        await self.session._receive()
        self.assertEqual(await waiting, "Ada")
        self.assertEqual(self.session.short_term_memory["answer"], "Ada")
        self.assertTrue(self.session._messages.empty())

    async def test_ordinary_text_and_json_are_not_memory_frames(self) -> None:
        for text in ("Ada", '{"page":"help"}', '{"memory": {}, "other": 1}', "[]"):
            self.assertFalse(await self.session._remember_control(text))

    async def test_substitute_reads_mapping_and_object_fields(self) -> None:
        self.assertEqual(
            self.session.substitute(
                "{{user.name}}: {{poster.title}} by {{poster.author.name}} "
                "({{ session.id }}) {{user.active}}/{{user.count}}/{{user.name}}"
            ),
            "Ada: A poster by Grace (42) False/0/Ada",
        )

    async def test_substitute_leaves_unavailable_values_unchanged(self) -> None:
        self.websocket.state.user = None
        self.websocket.state.poster = {"title": None}
        del self.websocket.state.session
        text = "{{user.name}} {{poster.title}} {{session.id}}"
        with self.assertLogs("wikkit", "WARNING"):
            self.assertEqual(self.session.substitute(text), text)

    async def test_substitute_leaves_missing_fields_and_methods_unchanged(self) -> None:
        text = "{{user.missing}} {{poster.missing.name}} {{user.name.upper}}"
        with self.assertLogs("wikkit", "WARNING"):
            self.assertEqual(self.session.substitute(text), text)

    async def test_substitute_does_not_evaluate_or_recurse(self) -> None:
        self.websocket.state.user = {"name": "{{session.id}}"}
        text = "{{other.name}} {{user.__class__}} {{user.name.upper()}} {{user}}"
        self.assertEqual(self.session.substitute(text), text)
        self.assertEqual(self.session.substitute("{{user.name}}"), "{{session.id}}")
        self.assertEqual(self.session.substitute("Plain text {user.name}"), "Plain text {user.name}")
        self.assertEqual(self.session.substitute(""), "")

    async def test_send_substitutes_only_say_without_mutating_reply(self) -> None:
        reply = {
            "say": "Hello {{user.name}}",
            "command": {"does": "highlight", "payload": "{{poster.title}}"},
        }
        with patch.object(self.websocket, "send_json", new_callable=AsyncMock) as send:
            await self.session.send(reply)
            send.assert_awaited_once_with({
                "say": "Hello Ada",
                "command": {"does": "highlight", "payload": "{{poster.title}}"},
            })
        self.assertEqual(reply["say"], "Hello {{user.name}}")

    async def test_send_uses_current_conversation_state(self) -> None:
        with patch.object(self.websocket, "send_json", new_callable=AsyncMock) as send:
            await self.session.send({"say": "{{user.name}}"})
            self.websocket.state.user = {"name": "Grace"}
            await self.session.send({"say": "{{user.name}}"})
        self.assertEqual(
            [call.args[0] for call in send.await_args_list],
            [{"say": "Ada"}, {"say": "Grace"}],
        )

    async def test_send_rejects_non_string_say(self) -> None:
        with patch.object(self.websocket, "send_json", new_callable=AsyncMock) as send:
            with self.assertRaisesRegex(TypeError, "say must be a string"):
                await self.session.send({"say": 42})
            send.assert_not_awaited()

    async def test_substitute_keeps_conversations_isolated(self) -> None:
        other = chatbot.Chatbot(WebSocket({
            "type": "websocket", "state": {"user": {"name": "Grace"}},
        }, receive=AsyncMock(), send=AsyncMock()))
        self.assertEqual(other.substitute("Hi {{user.name}}"), "Hi Grace")
        self.assertEqual(self.session.substitute("Hi {{user.name}}"), "Hi Ada")

    async def test_random_replies_are_substituted(self) -> None:
        with patch.object(self.websocket, "send_json", new_callable=AsyncMock) as send:
            await self.session.replies(["Hi {{user.name}}"])
            send.assert_awaited_once_with({"say": "Hi Ada"})

    async def test_response_prompt_is_substituted(self) -> None:
        with patch.object(self.websocket, "send_json", new_callable=AsyncMock) as send:
            waiting = asyncio.create_task(self.session.request_response("Hi {{user.name}}"))
            await asyncio.sleep(0)
            try:
                send.assert_awaited_once_with({
                    "say": "Hi Ada", "command": {"does": "request-response"},
                })
            finally:
                waiting.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await waiting

    async def test_intent_responses_are_substituted(self) -> None:
        with (
            patch.object(self.session.stack, "dispatch", return_value=dispatched({
                "responses": ["Hi {{user.name}}"],
            })),
            patch.object(self.websocket, "send_json", new_callable=AsyncMock) as send,
        ):
            await self.session.handle_message("hello")
            send.assert_awaited_once_with({"say": "Hi Ada"})

    async def test_send_after_close_fails_explicitly(self) -> None:
        session = chatbot.Chatbot(AsyncMock())
        session._closed = True
        with self.assertRaisesRegex(RuntimeError, "closed"):
            await session.send({"say": "Hello"})

    async def test_only_one_response_wait_can_be_active(self) -> None:
        session = chatbot.Chatbot(AsyncMock())
        waiting = asyncio.create_task(session.request_response())
        await asyncio.sleep(0)
        try:
            with self.assertRaisesRegex(RuntimeError, "already waiting"):
                await session.request_response()
        finally:
            waiting.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await waiting
        self.assertIsNone(session._response)


class WikkitRouterPageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = TestClient(app)

    def test_magic_page_shows_brand_for_new_visitors(self) -> None:
        response = self.client.get("/wikkit/magic")
        self.assertEqual(response.status_code, 200)
        self.assertIn('src="/static/graphics/wizard.svg"', response.text)
        self.assertIn('class="brand-name"', response.text)
        self.assertIn('data-page="wikkit-magic"', response.text)
        self.assertIn('src="/static/javascript/pages/wikkit-magic.does"', response.text)
        self.assertEqual(self.client.get("/static/graphics/wizard.svg").status_code, 200)

    def test_magic_page_sends_returning_visitors_to_sign_in(self) -> None:
        self.client.cookies.set(identity.NAME_COOKIE, "Ada")
        response = self.client.get("/wikkit/magic", follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/account/signin")

    def test_pricing_and_help_greet_by_escaped_name(self) -> None:
        self.client.cookies.set(identity.NAME_COOKIE, "%3Ci%3EAda%3C%2Fi%3E")
        for path, page in (("/wikkit/pricing", "wikkit-pricing"), ("/wikkit/help", "wikkit-help")):
            with self.subTest(path=path), patch.object(
                wikkit.pricing_store, "plans", new=AsyncMock(return_value=[]),
            ):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertIn(f'data-page="{page}"', response.text)
                self.assertIn(r"\u0026lt;i\u0026gt;Ada\u0026lt;/i\u0026gt;", response.text)
                self.assertNotIn("<i>Ada</i>", response.text)
        self.assertIn('href="/account/recover"', self.client.get("/wikkit/help").text)

    def test_pricing_shows_active_plans(self) -> None:
        plans = [{
            "prid": 1, "name": "Example", "price": 19.5, "posters": 1,
            "eligibility": "general", "description": "Example plan",
        }]
        with patch.object(wikkit.pricing_store, "plans", new=AsyncMock(return_value=plans)):
            self.assertIn("$19.50", self.client.get("/wikkit/pricing").text)
        with patch.object(wikkit.pricing_store, "plans", new=AsyncMock(return_value=[])):
            self.assertIn("No plans are currently available", self.client.get("/wikkit/pricing").text)

    def test_remember_name_sets_cookie_from_json_only(self) -> None:
        self.assertEqual(self.client.post("/wikkit/name", data={"name": "Ada"}).status_code, 415)
        self.assertEqual(self.client.post("/wikkit/name", json={"name": " "}).status_code, 422)
        response = self.client.post("/wikkit/name", json={"name": "  Ada   Lovelace "})
        self.assertEqual(response.json(), {"ok": True})
        cookie = response.headers["set-cookie"]
        self.assertIn(f"{identity.NAME_COOKIE}=Ada%20Lovelace", cookie)
        self.assertIn("HttpOnly", cookie)
        self.assertIn("samesite=lax", cookie.lower())

    def test_extract_name(self) -> None:
        for reply, name in (
            ("Ada", "Ada"), ("  my name is Ada Lovelace. ", "Ada Lovelace"),
            ("Call me Ada!", "Ada"), ("Hi, I'm Jean-Luc", "Jean-Luc"),
            ("Hello Ada", "Ada"), ("Imogen", "Imogen"), ("Zoë O'Brien", "Zoë O'Brien"),
            ("no", None), ("idk", None), ("???", None), ("<b>Ada</b>", None),
            ("r2d2", None), ("I would rather not say that", None), ("hi", None),
        ):
            with self.subTest(reply=reply):
                self.assertEqual(wikkit.extract_name(reply), name)


class WikkitWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = ConfiguredTestClient(app)

    def open_page(self, socket, page: str) -> None:
        socket.send_text(json.dumps({"page": page}))

    def test_page_events_are_parsed_strictly(self) -> None:
        self.assertEqual(chatbot.page_event('{"page": "wikkit-help"}'), "wikkit-help")
        for message in ('{"page": 1}', '{"page": "x", "y": 1}', "page", "{nope", '["page"]'):
            with self.subTest(message=message):
                self.assertIsNone(chatbot.page_event(message))

    def test_magic_workflow_learns_and_remembers_name(self) -> None:
        with self.client.websocket_connect("/wikkit/ws") as socket:
            self.open_page(socket, "wikkit-magic")
            self.assertIn("Can I have your name to start?", socket.receive_json()["say"])
            self.assertEqual(socket.receive_json(), {"command": {"does": "request-response"}})
            socket.send_text("no")
            retry = socket.receive_json()
            self.assertIn("Could you please tell it to me?", retry["say"])
            self.assertEqual(retry["command"], {"does": "request-response"})
            socket.send_text("Call me Ada.")
            self.assertIn("Nice to meet you, Ada!", socket.receive_json()["say"])
            self.assertEqual(socket.receive_json(), {
                "command": {"does": "remember-name", "payload": {"name": "Ada"}},
            })
            self.assertEqual(socket.receive_json(), {
                "command": {"does": "redirect", "payload": "/account/register"},
            })

    def test_magic_workflow_calls_unnamed_visitors_friend(self) -> None:
        with self.client.websocket_connect("/wikkit/ws") as socket:
            self.open_page(socket, "wikkit-magic")
            socket.receive_json()
            socket.receive_json()
            for _ in range(2):
                socket.send_text("?")
                socket.receive_json()
            socket.send_text("no")
            self.assertIn("For now I&rsquo;ll call you <em>Friend</em>.", socket.receive_json()["say"])
            self.assertEqual(socket.receive_json()["command"]["payload"], {"name": "Friend"})

    def test_new_page_cancels_previous_workflow(self) -> None:
        with patch.object(chatbot.IntentStack, "dispatch", return_value=None) as dispatch:
            with self.client.websocket_connect("/wikkit/ws") as socket:
                self.open_page(socket, "wikkit-magic")
                socket.receive_json()
                socket.receive_json()
                self.open_page(socket, "wikkit-help")
                socket.send_text("Ada")
                self.assertEqual(socket.receive_json(), {"say": chatbot.UNHANDLED_MESSAGE})
        dispatch.assert_called_once()
        self.assertEqual(dispatch.call_args.args[-1], "Ada")

    def test_pricing_workflow_answers_follow_up_questions(self) -> None:
        with patch.object(chatbot.IntentStack, "dispatch", return_value=dispatched(
            {"type": "redirect", "url": "/account/register"}
        )) as dispatch:
            with self.client.websocket_connect("/wikkit/ws") as socket:
                self.open_page(socket, "wikkit-pricing")
                self.assertEqual(socket.receive_json(), {"command": {"does": "request-response"}})
                socket.send_text("yes")
                follow_up = socket.receive_json()
                self.assertIn("what else would you like to know?", follow_up["say"])
                socket.send_text("How do I sign up?")
                self.assertEqual(socket.receive_json(), {
                    "command": {"does": "redirect", "payload": "/account/register"},
                })
                self.open_page(socket, "wikkit-pricing")
                socket.receive_json()
                socket.send_text("nope")
                self.assertIn("Okay!", socket.receive_json()["say"])
        dispatch.assert_called_once()
        self.assertEqual(dispatch.call_args.args[-1], "How do I sign up?")

    def test_failed_workflow_tells_user(self) -> None:
        async def broken(_bot: chatbot.Chatbot) -> None:
            raise RuntimeError("boom")

        with patch.dict(wikkit.WORKFLOWS, {"broken": broken}):
            with self.client.websocket_connect("/wikkit/ws") as socket:
                with self.assertLogs("wikkit", "ERROR"):
                    self.open_page(socket, "broken")
                    self.assertEqual(socket.receive_json(), {"say": chatbot.FAILURE_MESSAGE})


class WikkitSubstitutionEscapingTests(unittest.TestCase):
    def test_substituted_values_are_html_escaped_and_hyphenated_fields_work(self) -> None:
        websocket = WebSocket({"type": "websocket", "state": {
            "user": {"user-name": "<script>x</script>"},
        }}, receive=AsyncMock(), send=AsyncMock())
        self.assertEqual(
            chatbot.Chatbot(websocket).substitute("Hi {{user.user-name}}"),
            "Hi &lt;script&gt;x&lt;/script&gt;",
        )


if __name__ == "__main__":
    unittest.main()
