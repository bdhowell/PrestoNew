import unittest
from pathlib import Path

from playwright.async_api import async_playwright


ROOT = Path(__file__).resolve().parent.parent


class NavigationButtonWidthTests(unittest.IsolatedAsyncioTestCase):
    async def test_navigation_minimum_preserves_editing_button_widths(self) -> None:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            try:
                page = await browser.new_page(viewport={"width": 320, "height": 800})
                await page.set_content("""
                    <button class="navigation-button">Go</button>
                    <div class="evaluation-actions">
                        <button class="navigation-button">Go</button>
                    </div>
                    <div class="dimension-selection-actions">
                        <button class="navigation-button" id="dimension-selection-continue">Go</button>
                    </div>
                    <div class="template-selection-actions">
                        <button class="navigation-button" id="template-selection-continue">Go</button>
                    </div>
                    <button class="sharing-button navigation-button">Go</button>
                    <div id="chatlog"><button class="navigation-button">Go</button></div>
                    <div id="editor-controls"><button id="bold">B</button></div>
                    <button class="graphics-choice" style="width: 32px">X</button>
                """)
                for stylesheet in (
                    "main.css", "layout.css", "graphics.css", "router.css",
                    "pages/content-evaluate.css", "pages/layout-dimensions.css",
                    "pages/layout-template-select.css", "pages/posters-sharing.css",
                ):
                    await page.add_style_tag(path=str(ROOT / "static" / "css" / stylesheet))
                for viewport_width in (320, 1280):
                    await page.set_viewport_size({"width": viewport_width, "height": 800})
                    widths = await page.locator("button.navigation-button").evaluate_all(
                        "buttons => buttons.map(button => button.getBoundingClientRect().width)",
                    )
                    self.assertTrue(all(width >= 84 for width in widths), widths)
                    self.assertLess(await page.locator("#bold").evaluate(
                        "button => button.getBoundingClientRect().width",
                    ), 84)
                    self.assertLess(await page.locator(".graphics-choice").evaluate(
                        "button => button.getBoundingClientRect().width",
                    ), 84)
                self.assertGreaterEqual(await page.locator(".sharing-button").evaluate(
                    "button => button.getBoundingClientRect().width",
                ), 216)
            finally:
                await browser.close()
