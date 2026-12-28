import unittest
from pathlib import Path

from lxml import etree, html
from playwright.sync_api import sync_playwright

import layout
import posters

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

    def test_preview_uses_complementary_theme_colors(self) -> None:
        document = html.fromstring(layout.render_template_preview("central", "portrait"))
        for script in document.xpath("//script"):
            script.getparent().remove(script)
        for link in document.xpath("//link"):
            href = link.get("href", "")
            if link.get("rel") == "stylesheet" and href.startswith("/static/"):
                style = etree.Element("style")
                style.text = (ROOT / href.lstrip("/")).read_text()
                link.getparent().replace(link, style)
            else:
                link.getparent().remove(link)
        self.page.set_content(html.tostring(document, encoding="unicode"))

        for color in ("#2363a5", "#f6e8ac"):
            with self.subTest(color=color):
                result = self.page.evaluate("""color => {
                    document.body.style.setProperty("--palette-color", color);
                    const reference = document.createElement("div");
                    reference.style.backgroundColor = `oklch(from ${color} l c calc(h + 180))`;
                    reference.style.color = `contrast-color(${color})`;
                    document.body.append(reference);
                    const expected = getComputedStyle(reference).backgroundColor;
                    const expectedForeground = getComputedStyle(reference).color;
                    reference.remove();
                    return {
                        actual: getComputedStyle(document.getElementById("poster-content")).backgroundColor,
                        expected,
                        title: getComputedStyle(document.getElementById("title")).color,
                        authors: getComputedStyle(document.getElementById("authors")).color,
                        expectedForeground,
                    };
                }""", color)
                self.assertNotEqual(result["expected"], "rgba(0, 0, 0, 0)")
                self.assertEqual(result["actual"], result["expected"])
                self.assertEqual(result["title"], result["expectedForeground"])
                self.assertEqual(result["authors"], result["expectedForeground"])

    def test_enlarged_preview_labels_wrap_without_horizontal_clipping(self) -> None:
        syllable_wrapped = False
        for template, orientations in posters.TEMPLATES.items():
            for orientation in orientations:
                width, height = layout.PREVIEW_SIZES[orientation]
                with self.subTest(template=template, orientation=orientation):
                    document = html.fromstring(layout.render_template_preview(template, orientation))
                    for script in document.xpath("//script"):
                        script.getparent().remove(script)
                    for link in document.xpath("//link"):
                        href = link.get("href", "")
                        if link.get("rel") == "stylesheet" and href.startswith("/static/"):
                            style = etree.Element("style")
                            style.text = (ROOT / href.lstrip("/")).read_text()
                            link.getparent().replace(link, style)
                        else:
                            link.getparent().remove(link)
                    self.page.set_viewport_size({"width": 360, "height": round(360 * height / width)})
                    self.page.set_content(html.tostring(document, encoding="unicode"))
                    for script in ("layout-zoom", "layout-authors", "layout-geometry", "layout-resize"):
                        self.page.add_script_tag(path=str(ROOT / f"static/javascript/{script}.js"))
                    self.page.evaluate("() => window.posterSizingReady")
                    measurements = self.page.locator("#layout .section > .header").evaluate_all("""headings =>
                        headings.map(heading => {
                            const tops = new Set();
                            const node = heading.firstChild;
                            for (let index = 0; index < node.length; index++) {
                                const range = document.createRange();
                                range.setStart(node, index);
                                range.setEnd(node, index + 1);
                                if (node.textContent[index] !== '\\u00ad') {
                                    for (const rect of range.getClientRects()) tops.add(Math.round(rect.top));
                                }
                            }
                            return {
                                label: heading.textContent,
                                lines: tops.size,
                                width: heading.clientWidth,
                                scrollWidth: heading.scrollWidth,
                                bottom: heading.getBoundingClientRect().bottom,
                                sectionBottom: heading.closest('.section').getBoundingClientRect().bottom,
                                fontRatio: parseFloat(getComputedStyle(heading).fontSize)
                                    / parseFloat(getComputedStyle(heading.closest('.section')).fontSize),
                            };
                        })
                    """)
                    for measurement in measurements:
                        self.assertGreaterEqual(measurement["fontRatio"], 2, measurement)
                        self.assertLessEqual(measurement["scrollWidth"], measurement["width"] + 1, measurement)
                        self.assertLessEqual(measurement["bottom"], measurement["sectionBottom"] + 1, measurement)
                        syllable_wrapped |= (
                            " " not in measurement["label"] and measurement["lines"] > 1
                        )
        self.assertTrue(syllable_wrapped, "Narrow sections should wrap within a syllabified word.")

    def test_selection_forwards_origin_and_navigates(self) -> None:
        posted = []

        def save(route) -> None:
            posted.append(route.request.post_data_json)
            if len(posted) == 1:
                route.fulfill(status=503, json={"detail": "Template save failed."})
            else:
                route.fulfill(json={"ok": True, "redirect": "/content/upload"})

        self.page.route("**/layout/template", save)
        self.page.route("**/content/upload", lambda route: route.fulfill(body="Upload"))
        self.page.set_content("""
            <section id="template-selection" data-pid="11" data-from-dimensions="true">
                <div class="template-card">
                    <div class="template-preview"></div>
                    <button class="template-card-select" data-template="central"
                            data-available="true" aria-pressed="false">Central</button>
                </div>
                <div class="template-card">
                    <div class="template-preview"></div>
                    <button class="template-card-select" data-template="vertical"
                            data-available="true" aria-pressed="false">Vertical</button>
                </div>
                <p id="template-selection-status"></p>
                <template id="template-selection-chat-action">
                    <button id="template-selection-continue" class="action"
                            data-does="continue-template-selection" disabled>Continue</button>
                </template>
            </section>
        """)
        self.page.evaluate("""() => {
            document.body.dataset.wikkitOffline = "true";
            document.body.classList.add("wikkit-page");
        }""")
        self.page.add_style_tag(path=str(ROOT / "static/css/pages/layout-template-select.css"))
        self.page.add_script_tag(path=str(ROOT / "static/javascript/wikkit.js"))
        self.page.evaluate("window.wikkit = connect(() => {})")
        self.page.add_script_tag(path=str(ROOT / "static/javascript/pages/layout-template-select.js"))

        continue_button = self.page.locator("#chatlog #template-selection-continue")
        self.assertEqual(continue_button.count(), 0)
        self.assertEqual(self.page.locator("#template-selection #template-selection-continue").count(), 0)
        cards = self.page.locator(".template-card")
        background = cards.nth(0).evaluate("el => getComputedStyle(el).backgroundColor")
        border = cards.nth(0).locator(".template-preview").evaluate("el => getComputedStyle(el).borderWidth")
        self.page.get_by_role("button", name="Central").click()
        continue_button.wait_for()
        self.assertEqual(continue_button.inner_text(), "Continue")
        self.assertTrue(continue_button.is_enabled())
        self.assertEqual(posted, [])
        self.assertEqual(
            self.page.get_by_role("button", name="Central").get_attribute("aria-pressed"),
            "true",
        )
        self.assertNotEqual(cards.nth(0).evaluate("el => getComputedStyle(el).backgroundColor"), background)
        self.assertEqual(cards.nth(0).locator(".template-preview").evaluate(
            "el => getComputedStyle(el).borderWidth",
        ), border)
        self.page.get_by_role("button", name="Vertical").click()
        self.assertEqual(continue_button.count(), 1)
        self.assertEqual(cards.nth(0).evaluate("el => getComputedStyle(el).backgroundColor"), background)
        self.assertNotEqual(cards.nth(1).evaluate("el => getComputedStyle(el).backgroundColor"), background)
        continue_button.click()
        self.page.get_by_text("Template save failed.").wait_for()
        self.assertTrue(continue_button.is_enabled())
        self.page.get_by_role("button", name="Central").click()
        continue_button.click()
        self.page.wait_for_url("**/content/upload")
        self.assertEqual(posted, [
            {"pid": 11, "template": "vertical", "from_dimensions": True},
            {"pid": 11, "template": "central", "from_dimensions": True},
        ])

    def test_changing_selection_while_wikkit_is_busy_shows_one_action(self) -> None:
        self.page.set_content("""
            <section id="template-selection" data-pid="11" data-from-dimensions="true">
                <button data-template="central" data-available="true" aria-pressed="false">Central</button>
                <button data-template="vertical" data-available="true" aria-pressed="false">Vertical</button>
                <p id="template-selection-status"></p>
                <template id="template-selection-chat-action">
                    <button id="template-selection-continue" disabled>Continue</button>
                </template>
            </section>
            <div id="chatlog"></div>
        """)
        self.page.evaluate("""() => {
            window.registerWikkitCommands = () => {};
            window.sayCalls = 0;
            window.wikkit = {say: html => {
                window.sayCalls++;
                return new Promise(resolve => {
                    window.showTemplateAction = () => {
                        document.getElementById("chatlog").innerHTML = html;
                        resolve();
                    };
                });
            }};
        }""")
        self.page.add_script_tag(path=str(ROOT / "static/javascript/pages/layout-template-select.js"))
        self.page.get_by_role("button", name="Central").click()
        self.page.get_by_role("button", name="Vertical").click()
        self.assertEqual(self.page.evaluate("window.sayCalls"), 1)
        self.assertEqual(self.page.locator("#chatlog button").count(), 0)
        self.page.evaluate("window.showTemplateAction()")
        self.page.wait_for_function(
            "!document.getElementById('template-selection-continue').disabled",
        )
        self.assertEqual(self.page.locator("#chatlog button").count(), 1)
        self.assertEqual(self.page.get_by_role("button", name="Vertical").get_attribute("aria-pressed"), "true")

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
                <button data-template="central" data-available="true" aria-pressed="false">Central</button>
                <button data-template="vertical" data-available="true" aria-pressed="false">Vertical</button>
                <button data-template="arena" data-available="false" aria-pressed="false" disabled>Arena</button>
                <p id="template-selection-status"></p>
                <button id="template-selection-continue" disabled>Return</button>
            </section>
        """)
        self.page.add_script_tag(path=str(ROOT / "static/javascript/pages/layout-template-select.js"))

        continue_button = self.page.locator("#template-selection-continue")
        self.assertTrue(continue_button.is_disabled())
        self.page.get_by_role("button", name="Central").click()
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
