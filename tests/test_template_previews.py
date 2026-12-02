import unittest
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent


class TemplatePreviewTests(unittest.TestCase):
    def setUp(self) -> None:
        playwright = sync_playwright().start()
        self.addCleanup(playwright.stop)
        browser = playwright.chromium.launch()
        self.addCleanup(browser.close)
        self.page = browser.new_page()
        self.page.set_default_timeout(5000)
        self.page.route(
            "http://poster.test/**",
            lambda route: route.fulfill(content_type="text/html", body=""),
        )
        self.page.goto("http://poster.test/")
        self.page.unroute("http://poster.test/**")

    def test_selection_forwards_origin_and_navigates(self) -> None:
        posted = []

        def save(route) -> None:
            posted.append(route.request.post_data_json)
            route.fulfill(json={"ok": True, "redirect": "/content/upload"})

        self.page.route("**/layout/template", save)
        self.page.route("**/content/upload", lambda route: route.fulfill(body="Upload"))
        self.page.set_content("""
            <section id="template-selection" data-pid="11" data-from-dimensions="true">
                <button data-template="central" data-available="true" aria-pressed="false">Central</button>
                <p id="template-selection-status"></p>
                <button id="template-selection-continue" disabled>Continue</button>
            </section>
        """)
        self.page.add_script_tag(path=str(ROOT / "static/javascript/pages/layout-template-select.js"))

        continue_button = self.page.locator("#template-selection-continue")
        self.assertTrue(continue_button.is_disabled())
        self.page.get_by_role("button", name="Central").click()
        self.assertEqual(posted, [])
        self.assertEqual(
            self.page.get_by_role("button", name="Central").get_attribute("aria-pressed"),
            "true",
        )
        continue_button.click()
        self.page.wait_for_url("**/content/upload")
        self.assertEqual(posted, [{
            "pid": 11,
            "template": "central",
            "from_dimensions": True,
        }])

    def test_selection_can_change_and_retry_after_failed_save(self) -> None:
        posted = []

        def save(route) -> None:
            posted.append(route.request.post_data_json)
            if len(posted) == 1:
                route.fulfill(status=503, json={"detail": "Template save failed."})
            else:
                route.fulfill(json={"ok": True, "redirect": "/layout/edit"})

        self.page.route("**/layout/template", save)
        self.page.route("**/layout/edit", lambda route: route.fulfill(body="Poster"))
        self.page.set_content("""
            <section id="template-selection" data-pid="11" data-from-dimensions="false">
                <button data-template="central" data-available="true" aria-pressed="true">Central</button>
                <button data-template="vertical" data-available="true" aria-pressed="false">Vertical</button>
                <button data-template="arena" data-available="false" aria-pressed="false" disabled>Arena</button>
                <p id="template-selection-status"></p>
                <button id="template-selection-continue">Return</button>
            </section>
        """)
        self.page.add_script_tag(path=str(ROOT / "static/javascript/pages/layout-template-select.js"))

        continue_button = self.page.locator("#template-selection-continue")
        continue_button.click()
        self.page.get_by_text("Template save failed.").wait_for()
        self.assertTrue(continue_button.is_enabled())
        self.assertTrue(self.page.get_by_role("button", name="Arena").is_disabled())
        self.page.get_by_role("button", name="Vertical").click()
        self.assertEqual(
            self.page.get_by_role("button", name="Central").get_attribute("aria-pressed"),
            "false",
        )
        self.assertEqual(
            self.page.get_by_role("button", name="Vertical").get_attribute("aria-pressed"),
            "true",
        )
        continue_button.click()
        self.page.wait_for_url("**/layout/edit")
        self.assertEqual(posted, [
            {"pid": 11, "template": "central", "from_dimensions": False},
            {"pid": 11, "template": "vertical", "from_dimensions": False},
        ])
