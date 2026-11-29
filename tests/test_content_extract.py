import unittest
from pathlib import Path

from playwright.async_api import async_playwright, expect


ROOT = Path(__file__).resolve().parent.parent


class ContentExtractionPageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        playwright = await async_playwright().start()
        self.addAsyncCleanup(playwright.stop)
        browser = await playwright.chromium.launch()
        self.addAsyncCleanup(browser.close)
        self.page = await browser.new_page()
        await self.page.route("**/*", lambda route: route.fulfill(
            body="<html><body></body></html>", content_type="text/html",
        ))
        await self.page.goto("http://extract.test/content/extract")
        await self.page.set_content("""
            <body class="wikkit-page" data-user-name="&lt;Ada&gt;">
                <p id="extraction-status"></p>
                <button id="retry-extraction" type="button" hidden disabled>Try again</button>
                <script id="extraction-files" type="application/json">
                    [{"sid":1,"filename":"one.pdf"},{"sid":2,"filename":"two.pdf"}]
                </script>
            </body>
        """)
        await self.page.add_style_tag(path=str(ROOT / "static/css/main.css"))
        await self.page.add_style_tag(path=str(ROOT / "static/css/router.css"))
        await self.page.add_style_tag(path=str(ROOT / "static/css/pages/content-extract.css"))
        await self.page.evaluate("""() => {
            window.WebSocket = class extends EventTarget {
                static OPEN = 1;
                static CONNECTING = 0;
                readyState = 1;
                send() {}
                close() {}
            };
            window.calls = [];
            window.results = [];
            window.fetch = async url => {
                calls.push(url);
                const result = results.shift();
                if (result === "wait") {
                    await new Promise(resolve => { window.releaseExtraction = resolve; });
                }
                if (result === "fail") {
                    return new Response(JSON.stringify({detail: "Extraction failed"}), {status: 503});
                }
                if (result === "complete") {
                    return new Response(JSON.stringify({ok: true, redirect: "/content/elucidate"}));
                }
                if (url === "/content/extracted") {
                    return new Response(JSON.stringify({ok: false, say: "More content needed"}), {status: 409});
                }
                return new Response(JSON.stringify({ok: true}));
            };
        }""")
        await self.page.add_script_tag(path=str(ROOT / "static/javascript/common.js"))
        await self.page.add_script_tag(path=str(ROOT / "static/javascript/wikkit.js"))
        await self.page.evaluate("""async () => {
            window.wikkit = connect(() => {});
            await wikkit.execute({does: "configure", payload: {
                CHAT_WORD_INTERVAL: 0, CHAT_WORD_DEVIATION: 0,
            }});
        }""")

    async def start(self, results: list[str]) -> None:
        await self.page.evaluate("results => { window.results = results; }", results)
        await self.page.add_script_tag(path=str(ROOT / "static/javascript/pages/content-extract.js"))

    async def test_button_absent_during_successful_extraction(self) -> None:
        await self.start(["wait"])
        await self.page.wait_for_function("window.releaseExtraction !== undefined")
        self.assertEqual(await self.page.locator('button[data-sends="try again"]').count(), 0)
        await expect(self.page.locator("#retry-extraction")).to_be_hidden()
        await expect(self.page.locator("#retry-extraction")).to_be_disabled()
        await self.page.evaluate("releaseExtraction()")
        await expect(self.page.locator("#extraction-status")).to_have_text(
            "More source content is needed. Return to uploads to add files.",
        )
        self.assertEqual(await self.page.locator('button[data-sends="try again"]').count(), 0)
        await expect(self.page.locator("#retry-extraction")).to_be_hidden()

    async def test_success_redirects_without_offering_a_retry(self) -> None:
        await self.start(["ok", "ok", "complete"])
        await self.page.wait_for_url("**/content/elucidate")
        self.assertEqual(await self.page.locator('button[data-sends="try again"]').count(), 0)

    async def test_retry_waits_for_button_or_typed_input_and_resumes_failed_file(self) -> None:
        await self.start(["ok", "fail", "fail", "wait"])
        retry = self.page.locator('#chatlog button[data-sends="try again"]')
        await expect(retry).to_be_visible()
        await expect(self.page.locator("#retry-extraction")).to_be_visible()
        self.assertEqual(await self.page.evaluate("calls"), [
            "/content/extract/1", "/content/extract/2",
        ])
        self.assertIn(
            "<Ada>, I’m sorry but I had a problem extracting your content. "
            "Please click the button below to try again.",
            await self.page.locator("#chatlog").inner_text(),
        )
        self.assertEqual(await self.page.locator("#chatlog ada").count(), 0)
        await retry.click()
        await expect(retry).to_be_visible()
        await self.page.wait_for_function("calls.length === 3")
        await self.page.locator("#chatinput").fill("not yet")
        await self.page.locator("#chatinput").press("Enter")
        await expect(retry).to_be_visible()
        self.assertEqual(await self.page.evaluate("calls.length"), 3)
        await self.page.locator("#chatinput").fill("Try Again")
        await self.page.locator("#chatinput").press("Enter")
        await self.page.wait_for_function("window.releaseExtraction !== undefined")
        self.assertEqual(await retry.count(), 0)
        await expect(self.page.locator("#retry-extraction")).to_be_hidden()
        await expect(self.page.locator("#retry-extraction")).to_be_disabled()
        self.assertEqual(await self.page.evaluate("calls"), [
            "/content/extract/1", "/content/extract/2", "/content/extract/2", "/content/extract/2",
        ])
        await self.page.evaluate("releaseExtraction()")
        await expect(self.page.locator("#extraction-status")).to_have_text(
            "More source content is needed. Return to uploads to add files.",
        )
        self.assertEqual(await retry.count(), 0)

    async def test_leaving_does_not_restore_a_stale_retry_button(self) -> None:
        await self.start(["fail"])
        await expect(self.page.locator("#retry-extraction")).to_be_visible()
        await self.page.evaluate("window.dispatchEvent(new PageTransitionEvent('pagehide'))")
        self.assertEqual(await self.page.locator('#chatlog button[data-sends="try again"]').count(), 0)
        self.assertNotIn("data-extraction-retry", await self.page.evaluate(
            "sessionStorage.getItem('wikkit.chatbot')",
        ))

    async def test_page_retry_button_submits_wikkit_response(self) -> None:
        await self.start(["fail", "wait"])
        retry = self.page.locator("#retry-extraction")
        await expect(retry).to_be_visible()
        await retry.click()
        await self.page.wait_for_function("window.releaseExtraction !== undefined")
        await expect(retry).to_be_hidden()
        await expect(retry).to_be_disabled()
        self.assertEqual(await self.page.locator('#chatlog button[data-sends="try again"]').count(), 0)
        self.assertEqual(await self.page.evaluate("calls"), ["/content/extract/1", "/content/extract/1"])
        await self.page.evaluate("releaseExtraction()")
        await expect(self.page.locator("#extraction-status")).to_have_text(
            "More source content is needed. Return to uploads to add files.",
        )
