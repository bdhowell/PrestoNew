import unittest
from io import BytesIO
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, patch

from lxml import html
from playwright.async_api import Error as PlaywrightError, async_playwright
from PIL import Image, ImageChops

import layout
import posters
import source_processing
from poster_rendering import balance_header_widths, balance_text_width, poster_thumbnail
from tests.test_layout import DRAFT

ROOT = Path(__file__).resolve().parent.parent

LINE_WIDTHS = """element => {
    const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT);
    const lines = new Map();
    while (walker.nextNode()) {
        const range = document.createRange();
        range.selectNodeContents(walker.currentNode);
        for (const rect of range.getClientRects()) {
            if (!rect.width) continue;
            const key = Math.round(rect.top);
            const line = lines.get(key) || {left: rect.left, right: rect.right};
            line.left = Math.min(line.left, rect.left);
            line.right = Math.max(line.right, rect.right);
            lines.set(key, line);
        }
    }
    return Array.from(lines.values(), line => line.right - line.left);
}"""


def imbalance(widths: list[float]) -> float:
    mean = sum(widths) / len(widths)
    return sum((width - mean) ** 2 for width in widths) / (len(widths) * mean ** 2)


class TextBalancingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.playwright = await async_playwright().start()
        self.addAsyncCleanup(self.playwright.stop)
        self.browser = await self.playwright.chromium.launch()
        self.addAsyncCleanup(self.browser.close)
        self.page = await self.browser.new_page(viewport={"width": 640, "height": 900})

    async def load(self, text: str, width: int = 420) -> None:
        await self.page.set_content(f"""
            <style>
                * {{ box-sizing: border-box; margin: 0; padding: 0; }}
                body {{ width: {width}px; }}
                #text {{
                    width: 100%; margin-inline: auto; text-align: center;
                    font: 20px/1.6 monospace; overflow-wrap: anywhere;
                }}
            </style>
            <div id="text">{text}</div>
        """)

    async def test_balances_rendered_lines_and_preserves_line_count(self) -> None:
        await self.load("A detailed investigation of cells and their response to treatment", width=500)
        element = self.page.locator("#text")
        original = await element.evaluate(LINE_WIDTHS)
        percentage = await balance_text_width(self.page, "#text")
        balanced = await element.evaluate(LINE_WIDTHS)
        self.assertEqual(len(balanced), len(original))
        self.assertLess(imbalance(balanced), imbalance(original))
        self.assertLess(imbalance(balanced), 0.02)
        self.assertGreater(percentage, 0)
        self.assertLess(percentage, 100)
        bounds = await element.bounding_box()
        self.assertIsNotNone(bounds)
        self.assertAlmostEqual(bounds["x"] + bounds["width"] / 2, 250, delta=0.1)

        # Compare with every available CSS-pixel width, not just the baseline.
        score = imbalance(balanced)
        for width in range(1, 501):
            await element.evaluate("(element, width) => element.style.width = `${width}px`", width)
            candidate = await element.evaluate(LINE_WIDTHS)
            if len(candidate) == len(original):
                self.assertLessEqual(score, imbalance(candidate) + 1e-8)

    async def test_inline_markup_nonbreaking_author_names_and_unicode(self) -> None:
        for text in (
            "<strong>A detailed investigation</strong> of cells and their response to treatment",
            "Ada&nbsp;Lovelace&nbsp;(Institute), Grace&nbsp;Hopper&nbsp;(University), "
            "Ren&eacute;&nbsp;Descartes&nbsp;(Laboratory)",
            "研究者の共同研究と結果についての報告：細胞の反応を詳しく調べる研究",
            "First explicit line<br>Another line with several more words to wrap",
        ):
            with self.subTest(text=text):
                await self.load(text)
                element = self.page.locator("#text")
                original = await element.evaluate(LINE_WIDTHS)
                markup = await element.inner_html()
                await balance_text_width(self.page, "#text")
                balanced = await element.evaluate(LINE_WIDTHS)
                self.assertEqual(len(balanced), len(original))
                self.assertLessEqual(imbalance(balanced), imbalance(original) + 1e-8)
                self.assertEqual(await element.inner_html(), markup)

    async def test_empty_and_single_line_text_keep_available_width(self) -> None:
        for text in ("", " ", "Short title"):
            with self.subTest(text=text):
                await self.load(text)
                self.assertEqual(await balance_text_width(self.page, "#text"), 100)

    async def test_hidden_container_reports_an_error(self) -> None:
        await self.load("Title", width=0)
        with self.assertRaisesRegex(PlaywrightError, "no available width"):
            await balance_text_width(self.page, "#text")

    async def test_author_balancing_uses_available_lines_and_even_member_counts(self) -> None:
        authors = ", ".join(
            f'<span class="poster-author">{name}</span>'
            for name in ("AAAAAA", "BBBBBB", "CCCCCC", "DD", "EE", "FF")
        )
        rendered = f"""
            <html><head><style>
                * {{ box-sizing: border-box; margin: 0; padding: 0; }}
                body {{ width: 340px; }}
                .poster-header {{ display: flex; flex-direction: column; }}
                #title {{ font: 20px/1.4 monospace; text-align: center; }}
                #authors {{ width: 100%; align-self: center; text-align: center;
                    font: 20px/1.4 monospace; overflow-wrap: anywhere; }}
            </style></head><body>
                <div class="poster-header">
                    <div id="title">Title</div><div id="authors">{authors}</div>
                </div>
            </body></html>
        """
        widths = await balance_header_widths(rendered, 340)
        await self.page.set_content(rendered)
        await self.page.locator("#authors").evaluate(
            "(element, width) => element.style.width = `${width}%`", widths["#authors"],
        )
        counts = await self.page.locator("#authors").evaluate("""element => {
            const lines = new Map();
            for (const author of element.querySelectorAll(".poster-author")) {
                const top = Math.round(author.getBoundingClientRect().top);
                lines.set(top, (lines.get(top) || 0) + 1);
            }
            return [...lines.values()];
        }""")
        self.assertEqual(counts, [3, 3])
        self.assertLess(widths["#authors"], 100)

    async def test_header_renderer_loads_local_styles_and_measures_both_sections(self) -> None:
        rendered = """
            <html><head><link rel="stylesheet" href="/static/css/layout.css">
                <style>.title, .authors { font: 20px/1.6 monospace; }</style>
            </head>
            <body style="--heading-font-face: monospace; width: 750px">
                <div class="poster-header">
                    <div class="logo-title">
                        <div id="logo"></div>
                        <div id="title" class="title">A detailed investigation of cells
                            and their response to treatment</div>
                    </div>
                    <div id="authors" class="authors">Ada Lovelace, Grace Hopper,
                        Rene Descartes, Katherine Johnson, Alan Turing</div>
                </div>
            </body></html>
        """
        widths = await balance_header_widths(rendered, 750)
        self.assertEqual(set(widths), {"#title", "#authors"})
        for width in widths.values():
            self.assertGreater(width, 0)
            self.assertLessEqual(width, 100)
        self.assertLess(widths["#title"], 100)
        await self.page.set_content(rendered.replace(
            '<link rel="stylesheet" href="/static/css/layout.css">',
            "<style>" + (ROOT / "static/css/layout.css").read_text() + "</style>",
        ))
        for selector, percentage in widths.items():
            element = self.page.locator(selector)
            before = await element.evaluate(LINE_WIDTHS)
            await element.evaluate(
                "(element, width) => element.style.width = `${width}%`", percentage,
            )
            after = await element.evaluate(LINE_WIDTHS)
            self.assertEqual(len(after), len(before))
            self.assertLessEqual(imbalance(after), imbalance(before) + 1e-8)
            for viewport in (400, 1000):
                await self.page.set_viewport_size({"width": viewport, "height": 900})
                self.assertEqual(await element.evaluate(LINE_WIDTHS), after)
                bounds = await element.bounding_box()
                self.assertIsNotNone(bounds)
                self.assertAlmostEqual(bounds["x"] + bounds["width"] / 2, 375, delta=0.1)

    async def editor(
        self, template: str = "arena", poster: posters.Poster = DRAFT, *, read_only: bool = False,
    ) -> None:
        store = AsyncMock()
        store.get.return_value = poster
        store.content.return_value = ([("title", "Poster title"), ("results", "<p>Results</p>")], [])
        store.section_aliases.return_value = {}
        store.conference_details.return_value = ("", {})
        with patch.object(posters, "store", return_value=store), patch.object(
            layout, "balance_header_widths", AsyncMock(return_value={"#title": 80, "#authors": 100}),
        ):
            rendered = await layout.layout(template, 11, uid=7, read_only=read_only)
        document = html.document_fromstring(rendered)
        for script in document.xpath("//script"):
            script.getparent().remove(script)
        for link in document.xpath("//link"):
            href = link.get("href", "")
            if href.startswith("/static/") and link.get("rel") == "stylesheet":
                style = html.Element("style")
                style.text = (ROOT / href.lstrip("/")).read_text()
                link.getparent().replace(link, style)
            else:
                link.getparent().remove(link)
        await self.page.set_content(html.tostring(document, encoding="unicode"))
        await self.page.add_script_tag(path=str(ROOT / "static/javascript/layout-zoom.js"))
        await self.page.add_script_tag(path=str(ROOT / "static/javascript/layout-authors.js"))
        if read_only:
            await self.page.add_script_tag(path=str(ROOT / "static/javascript/layout-geometry.js"))
            await self.page.add_script_tag(path=str(ROOT / "static/javascript/layout-resize.js"))
            await self.page.evaluate("window.posterSizingReady")
        await self.page.wait_for_function(
            "() => document.getElementById('poster-stage').style.height !== ''",
        )

    async def test_touching_section_corners_are_square_and_guttered_sections_stay_rounded(self) -> None:
        for template in ("central", "vertical", "arena"):
            await self.editor(template)
            for header_classes in ("", "colored-section-headers",
                                   "colored-poster-header colored-section-headers"):
                with self.subTest(template=template, headers=header_classes):
                    await self.page.locator("body").evaluate(
                        "(body, headers) => { body.className = `blue corners-rounded ${headers}`; }",
                        header_classes,
                    )
                    corners = await self.page.locator("#citations, #acknowledgements, #information").evaluate_all(
                        """sections => sections.map(section => {
                            const style = getComputedStyle(section);
                            return [style.borderTopLeftRadius, style.borderTopRightRadius,
                                style.borderBottomRightRadius, style.borderBottomLeftRadius];
                        })""",
                    )
                    direction = await self.page.locator("#citations").evaluate("""section =>
                        section.parentElement.classList.contains('section-parent')
                            ? getComputedStyle(section.parentElement).flexDirection : null
                    """)
                    if direction == "column":
                        expected = [
                            ["40px", "40px", "0px", "0px"],
                            ["0px", "0px", "0px", "0px"],
                            ["0px", "0px", "40px", "40px"],
                        ]
                    elif direction == "row":
                        expected = [
                            ["40px", "0px", "0px", "40px"],
                            ["0px", "0px", "0px", "0px"],
                            ["0px", "40px", "40px", "0px"],
                        ]
                        if "colored-section-headers" in header_classes:
                            expected = [["0px"] * 4] * 3
                    else:
                        expected = [["40px"] * 4] * 3
                    self.assertEqual(corners, expected)
                    self.assertEqual(await self.page.locator("#introduction").evaluate("""section => {
                        const style = getComputedStyle(section);
                        return [style.borderTopLeftRadius, style.borderTopRightRadius,
                            style.borderBottomRightRadius, style.borderBottomLeftRadius];
                    }"""), ["40px"] * 4)

    async def test_base_typography_scales_with_physical_area_not_zoom_or_content(self) -> None:
        for template in posters.TEMPLATES:
            for width, height in ((36, 36), (36, 48), (72, 72), (96, 96)):
                with self.subTest(template=template, width=width, height=height):
                    await self.editor(template, replace(DRAFT, width=width, height=height))
                    ratio = width * height / (36 * 36)
                    for selector, baseline in (
                        ("#layout", 32), ("#results .header", 48),
                        ("#title", 112), ("#authors", 44),
                    ):
                        values = await self.page.locator(selector).evaluate("""element => {
                            const style = getComputedStyle(element);
                            return [parseFloat(style.fontSize), parseFloat(style.lineHeight)];
                        }""")
                        self.assertAlmostEqual(values[0], baseline * ratio, delta=0.01)
                        self.assertAlmostEqual(values[1], baseline * 1.6 * ratio, delta=0.01)
                    before = await self.page.locator("#layout").evaluate(
                        "element => getComputedStyle(element).fontSize",
                    )
                    await self.set_zoom("100")
                    await self.page.locator("#results .content").fill("More results. " * 100)
                    await self.set_zoom("fit")
                    self.assertEqual(await self.page.locator("#layout").evaluate(
                        "element => getComputedStyle(element).fontSize",
                    ), before)
                    self.assertEqual(await self.page.locator("#controls").evaluate(
                        "element => getComputedStyle(element).fontSize",
                    ), "16px")

    async def test_read_only_typography_uses_the_same_area_ratio(self) -> None:
        for width, height in ((36, 36), (36, 48), (72, 72)):
            with self.subTest(width=width, height=height):
                poster = replace(DRAFT, width=width, height=height)
                rendered = layout.templates.env.get_template("posters/document.html").render(
                    poster=poster, width=width * 96, height=height * 96,
                    sections=[("results", "Findings")], authors=[("Ada", "Institute")],
                    theme="blues", fonts="technical", layout="arena",
                )
                await self.page.set_content(rendered)
                await self.page.add_style_tag(path=str(ROOT / "static/css/pages/poster-document.css"))
                for selector, baseline in (
                    (".poster-document", 32), ("h1", 80), ("h2", 40), (".author", 32),
                ):
                    values = await self.page.locator(selector).evaluate("""element => {
                        const style = getComputedStyle(element);
                        return [parseFloat(style.fontSize), parseFloat(style.lineHeight)];
                    }""")
                    self.assertAlmostEqual(values[0], baseline * poster.font_scale, delta=0.01)
                    self.assertAlmostEqual(values[1], baseline * 1.4 * poster.font_scale, delta=0.01)

    async def test_poster_thumbnail_is_a_fixed_size_png(self) -> None:
        rendered = """
            <html><head>
                <link rel="stylesheet" href="/static/css/themes.css">
                <link rel="stylesheet" href="/static/css/pages/poster-document.css">
            </head><body class="blue technical arena">
                <article class="poster-document" style="width: 1200px; height: 800px">
                    <header><h1>Research poster</h1></header>
                    <div class="poster-sections"><section><h2>Results</h2></section></div>
                </article>
            </body></html>
        """
        image = await poster_thumbnail(rendered)
        self.assertTrue(image.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertEqual(source_processing.image_dimensions(image), (640, 640))

    async def test_thumbnail_preserves_landscape_square_and_portrait_dimensions(self) -> None:
        for width, height in ((4800, 3600), (7200, 2400), (3600, 3600), (2400, 7200)):
            with self.subTest(width=width, height=height):
                rendered = f"""
                    <html><body>
                        <article class="poster-document" style="width: {width}px;
                            height: {height}px; background: #123456"></article>
                    </body></html>
                """
                image = Image.open(BytesIO(await poster_thumbnail(rendered))).convert("RGB")
                bounds = ImageChops.difference(
                    image, Image.new("RGB", image.size, "#d6d8da"),
                ).getbbox()
                self.assertIsNotNone(bounds)
                left, top, right, bottom = bounds
                self.assertEqual(image.size, (640, 640))
                self.assertEqual(image.getpixel((0, 0)), (214, 216, 218))
                scale = min(616 / width, 616 / height)
                self.assertAlmostEqual(right - left, width * scale, delta=2)
                self.assertAlmostEqual(bottom - top, height * scale, delta=2)
                self.assertAlmostEqual((left + right) / 2, 320, delta=1)
                self.assertAlmostEqual((top + bottom) / 2, 320, delta=1)

    async def test_thumbnail_reflects_saved_editor_font_and_pane_sizing(self) -> None:
        store = AsyncMock()
        store.content.return_value = (
            [("title", "Saved poster"), ("results", "<p>Results of the experiment</p>")], [],
        )
        store.section_aliases.return_value = {}
        variants = [
            DRAFT,
            replace(DRAFT, font_sizing={"sections": 1.5}),
            replace(DRAFT, layout_settings={"arena": {"left": 0.1}}),
        ]
        images = []
        for poster in variants:
            store.get.return_value = poster
            with patch.object(posters, "store", return_value=store), patch.object(
                layout, "balance_header_widths", AsyncMock(return_value={}),
            ):
                rendered = await layout.layout("arena", 11, uid=7, read_only=True)
            document = html.document_fromstring(rendered)
            for element in document.xpath("//script | //link[not(starts-with(@href, '/static/'))]"):
                element.getparent().remove(element)
            image = Image.open(BytesIO(await poster_thumbnail(
                html.tostring(document, encoding="unicode"),
            ))).convert("RGB")
            self.assertEqual(image.size, (640, 640))
            self.assertEqual(image.getpixel((0, 0)), (214, 216, 218))
            images.append(image)
        for image in images[1:]:
            self.assertIsNotNone(ImageChops.difference(images[0], image).getbbox())

    async def test_preview_authors_flow_horizontally_and_wrap_as_a_list(self) -> None:
        rendered = layout.templates.env.get_template("posters/document.html").render(
            poster=DRAFT, width=3600, height=2400,
            sections=[("results", "Findings")],
            authors=[("Ada Lovelace", "Institute"), ("Grace Hopper", "University"),
                     ("Alan Turing", None)],
            theme="yellow", fonts="technical", layout="arena",
        )
        await self.page.set_content(rendered)
        await self.page.add_style_tag(path=str(ROOT / "static/css/pages/poster-document.css"))
        authors = self.page.locator(".author")
        first, second = [await authors.nth(index).bounding_box() for index in (0, 1)]
        self.assertAlmostEqual(first["y"], second["y"], delta=1)
        self.assertGreater(second["x"], first["x"])
        self.assertIn("Ada Lovelace (Institute),", await self.page.locator("header").inner_text())
        await self.page.locator(".poster-document").evaluate(
            "element => element.style.width = '700px'",
        )
        last = await authors.last.bounding_box()
        self.assertGreater(last["y"], first["y"])

    async def test_thumbnail_containers_are_square_in_both_display_modes(self) -> None:
        for mode in ("list", "grid"):
            for width in (200, 600):
                with self.subTest(mode=mode, width=width):
                    await self.page.set_content(f"""
                        <div class="poster-items {mode}" style="width: {width}px">
                            <div class="poster-thumbnail"><img alt="Poster"></div>
                        </div>
                    """)
                    await self.page.add_style_tag(
                        path=str(ROOT / "static/css/pages/posters-list.css"),
                    )
                    bounds = await self.page.locator(".poster-thumbnail").bounding_box()
                    self.assertAlmostEqual(bounds["width"], bounds["height"], delta=1)
                    self.assertEqual(await self.page.locator("img").evaluate(
                        "element => getComputedStyle(element).objectFit",
                    ), "contain")

    async def test_preview_sections_fill_the_poster_below_the_header(self) -> None:
        rendered = layout.templates.env.get_template("posters/document.html").render(
            poster=DRAFT, width=4608, height=3456,
            sections=[(f"section {index}", "Findings") for index in range(9)],
            authors=[("Ada Lovelace", "Institute")],
            theme="yellow", fonts="technical", layout="arena",
        )
        await self.page.set_content(rendered)
        await self.page.add_style_tag(path=str(ROOT / "static/css/pages/poster-document.css"))
        poster = await self.page.locator(".poster-document").bounding_box()
        header = await self.page.locator("header").bounding_box()
        sections = await self.page.locator(".poster-sections").bounding_box()
        last = await self.page.locator(".poster-sections > section").last.bounding_box()
        self.assertAlmostEqual(sections["y"], header["y"] + header["height"], delta=1)
        self.assertAlmostEqual(
            last["y"] + last["height"], poster["y"] + poster["height"] - 96, delta=1,
        )

    async def test_additional_information_qr_matches_field_height_and_gap(self) -> None:
        await self.page.set_content("""
            <section id="information" class="section" style="height: 400px; width: 700px">
                <div class="header">Additional Information</div>
                <div class="additional-information-qr"><img alt="QR code"></div>
                <div class="content"><p>Contact details</p></div>
            </section>
        """)
        for stylesheet in ("layout.css", "graphics.css"):
            await self.page.add_style_tag(path=str(ROOT / "static/css" / stylesheet))
        qr = await self.page.locator(".additional-information-qr").bounding_box()
        content = await self.page.locator("#information > .content").bounding_box()
        self.assertAlmostEqual(qr["height"], content["height"], delta=0.1)
        self.assertAlmostEqual(qr["x"] + qr["width"] + 32, content["x"], delta=0.1)

        await self.page.set_content("""
            <article class="poster-document">
                <div class="poster-sections">
                    <section style="height: 400px; width: 700px">
                        <h2>Additional Information</h2>
                        <div class="additional-information-qr"><img alt="QR code"></div>
                        <div class="section-content"><p>Contact details</p></div>
                    </section>
                </div>
            </article>
        """)
        for stylesheet in ("pages/poster-document.css", "graphics.css"):
            await self.page.add_style_tag(path=str(ROOT / "static/css" / stylesheet))
        qr = await self.page.locator(".additional-information-qr").bounding_box()
        content = await self.page.locator(".section-content").bounding_box()
        self.assertAlmostEqual(qr["height"], content["height"], delta=0.1)
        self.assertAlmostEqual(qr["x"] + qr["width"] + 32, content["x"], delta=0.1)

    async def test_automatic_qr_fits_or_warns_at_printed_minimum(self) -> None:
        await self.page.set_content("""
            <div id="poster-content" style="transform-origin: top left">
                <section id="information" class="section" style="height: 400px; width: 700px">
                    <div class="header">Additional Information</div>
                    <div class="additional-information-qr"><img alt="QR code"></div>
                    <div class="content">Contact details</div>
                </section>
            </div>
            <output id="qr-size-warning"></output>
        """)
        for stylesheet in ("layout.css", "graphics.css"):
            await self.page.add_style_tag(path=str(ROOT / "static/css" / stylesheet))
        await self.page.add_script_tag(path=str(ROOT / "static/javascript/layout-qrcode.js"))
        warning = self.page.locator("#qr-size-warning")
        qr = self.page.locator(".additional-information-qr")
        section = self.page.locator("#information")
        await self.page.wait_for_function(
            "() => document.querySelector('.additional-information-qr').style.getPropertyValue('--qr-min-size')"
        )
        self.assertEqual(await warning.inner_text(), "")
        self.assertLessEqual(
            (await qr.bounding_box())["x"] + (await qr.bounding_box())["width"],
            (await section.bounding_box())["x"] + (await section.bounding_box())["width"],
        )

        await section.evaluate("element => element.style.height = '180px'")
        await self.page.wait_for_function("() => document.getElementById('qr-size-warning').textContent")
        self.assertGreaterEqual((await qr.bounding_box())["height"], 96)
        await section.evaluate("element => element.style.height = '400px'")
        await self.page.wait_for_function("() => !document.getElementById('qr-size-warning').textContent")

        await section.evaluate("element => element.style.width = '250px'")
        await self.page.wait_for_function("() => document.getElementById('qr-size-warning').textContent")
        self.assertIn("1 inch", await warning.inner_text())
        self.assertGreaterEqual((await qr.bounding_box())["width"], 96)
        self.assertGreaterEqual((await qr.bounding_box())["height"], 96)

        await self.page.locator("#poster-content").evaluate(
            "element => element.style.transform = 'scale(0.5)'",
        )
        await self.page.wait_for_function("""() =>
            parseFloat(document.querySelector('.additional-information-qr').style.getPropertyValue('--qr-min-size')) === 192
        """)
        self.assertGreaterEqual((await qr.bounding_box())["width"], 96)
        self.assertGreaterEqual((await qr.bounding_box())["height"], 96)
        await section.evaluate("element => { element.style.width = '1400px'; element.style.height = '800px'; }")
        await self.page.wait_for_function("() => !document.getElementById('qr-size-warning').textContent")

    async def test_preview_qr_warns_when_its_section_is_too_small(self) -> None:
        await self.page.set_content("""
            <output id="qr-size-warning"></output>
            <article class="poster-document">
                <div class="poster-sections">
                    <section style="height: 400px; width: 700px">
                        <h2>Additional Information</h2>
                        <div class="additional-information-qr"><img alt="QR code"></div>
                        <div class="section-content">Contact details</div>
                    </section>
                </div>
            </article>
        """)
        for stylesheet in ("pages/poster-document.css", "graphics.css"):
            await self.page.add_style_tag(path=str(ROOT / "static/css" / stylesheet))
        await self.page.add_script_tag(path=str(ROOT / "static/javascript/layout-qrcode.js"))
        section = self.page.locator(".poster-sections > section")
        await self.page.wait_for_function(
            "() => document.querySelector('.additional-information-qr').style.getPropertyValue('--qr-min-size')"
        )
        self.assertEqual(await self.page.locator("#qr-size-warning").inner_text(), "")
        await section.evaluate("element => element.style.width = '180px'")
        await self.page.wait_for_function("() => document.getElementById('qr-size-warning').textContent")
        bounds = await self.page.locator(".additional-information-qr").bounding_box()
        self.assertGreaterEqual(bounds["width"], 96)
        self.assertGreaterEqual(bounds["height"], 96)

    async def test_colored_section_headers_reach_edges_after_theme_apply(self) -> None:
        await self.editor("arena")
        await self.page.add_script_tag(path=str(ROOT / "static/javascript/layout-editor.js"))
        await self.page.add_script_tag(path=str(ROOT / "static/javascript/layout-theme.js"))
        await self.page.evaluate("""() => {
            document.body.className = "blue corners-rounded technical";
            window.fetch = async () => ({ok: true, json: async () => ({ok: true})});
            document.querySelector('#information > .content').insertAdjacentHTML(
                'beforebegin', '<div class="additional-information-qr"></div>');
        }""")
        await self.page.locator("#appearance").click()
        await self.page.locator("#theme").click()
        await self.page.locator("label:has(input[name='colored_section_headers'])").click()
        await self.page.locator("#theme-apply").click()
        self.assertTrue(await self.page.locator("body").evaluate(
            "body => body.classList.contains('colored-section-headers') && "
            "!body.classList.contains('colored-poster-header')",
        ))
        edges = await self.page.locator("#layout .section").evaluate_all("""sections =>
            sections.map(section => {
                const bounds = section.getBoundingClientRect();
                const header = section.querySelector('.header').getBoundingClientRect();
                const style = getComputedStyle(section);
                const scale = bounds.width / section.offsetWidth;
                return [
                    header.left - bounds.left - parseFloat(style.borderLeftWidth) * scale,
                    bounds.right - header.right - parseFloat(style.borderRightWidth) * scale,
                ];
            })
        """)
        for left, right in edges:
            self.assertAlmostEqual(left, 0, delta=0.1)
            self.assertAlmostEqual(right, 0, delta=0.1)

    async def test_section_content_top_stays_fixed_when_header_options_change(self) -> None:
        await self.editor("arena")
        await self.page.evaluate("""() => {
            document.querySelector('#information > .content').insertAdjacentHTML(
                'beforebegin', '<div class="additional-information-qr"></div>');
        }""")
        positions = {}
        for classes in ("blue colored-poster-header colored-section-headers",
                        "blue", "blue colored-poster-header", "blue colored-section-headers"):
            await self.page.locator("body").evaluate(
                "(body, value) => { body.className = value; }", classes,
            )
            positions[classes] = await self.page.locator("#layout .section").evaluate_all("""sections =>
                sections.map(section =>
                    (section.querySelector('.content').getBoundingClientRect().top
                        + parseFloat(getComputedStyle(section.querySelector('.content')).paddingTop)
                            * section.getBoundingClientRect().width / section.offsetWidth)
                    - section.getBoundingClientRect().top)
            """)
        baseline = positions["blue colored-poster-header colored-section-headers"]
        for classes, values in positions.items():
            with self.subTest(theme=classes):
                for actual, expected in zip(values, baseline):
                    self.assertAlmostEqual(actual, expected, delta=0.1)

    async def test_additional_information_qr_aligns_with_neighboring_sections(self) -> None:
        await self.editor("arena")
        await self.page.evaluate("""() => {
            for (const id of ['citations', 'acknowledgements', 'information']) {
                document.querySelector(`#${id} > .header`).textContent = 'Section';
                document.querySelector(`#${id} > .content`).innerHTML = '<p>Text</p>';
            }
            document.querySelector('#information > .content').insertAdjacentHTML(
                'beforebegin', '<div class="additional-information-qr"><img alt="QR code"></div>');
        }""")
        for classes in ("blue", "blue colored-poster-header", "blue colored-section-headers",
                        "blue colored-poster-header colored-section-headers"):
            with self.subTest(theme=classes):
                await self.page.locator("body").evaluate(
                    "(body, value) => { body.className = value; }", classes,
                )
                positions = await self.page.evaluate("""() =>
                    ['citations', 'acknowledgements', 'information'].map(id => {
                        const section = document.getElementById(id);
                        return {
                            section: section.getBoundingClientRect().top,
                            heading: section.querySelector('.header').getBoundingClientRect().top,
                            content: section.querySelector('.content').getBoundingClientRect().top,
                        };
                    })
                """)
                for position in positions[1:]:
                    for part in ("section", "heading", "content"):
                        self.assertAlmostEqual(position[part], positions[0][part], delta=0.5,
                                               msg=f"{classes}: {positions}")
                offset = await self.page.locator("#information").evaluate("""section => {
                    const qr = section.querySelector('.additional-information-qr');
                    const top = qr.getBoundingClientRect().top;
                    const original = qr.style.transform;
                    qr.style.transform = 'none';
                    const unshifted = qr.getBoundingClientRect().top;
                    qr.style.transform = original;
                    return {
                        shift: top - unshifted,
                        scale: section.getBoundingClientRect().width / section.offsetWidth,
                        rem: parseFloat(getComputedStyle(document.documentElement).fontSize),
                    };
                }""")
                expected_rem = 1
                self.assertAlmostEqual(
                    offset["shift"] / offset["scale"], -expected_rem * offset["rem"], delta=0.1,
                )
                if classes == "blue colored-poster-header colored-section-headers":
                    bounds = await self.page.locator("#information").evaluate("""(section, expectedRem) => {
                        const heading = section.querySelector('.header').getBoundingClientRect();
                        const qr = section.querySelector('.additional-information-qr img').getBoundingClientRect();
                        const sectionBounds = section.getBoundingClientRect();
                        const border = parseFloat(getComputedStyle(section).borderBottomWidth);
                        const scale = sectionBounds.height / section.offsetHeight;
                        return {
                            qrCenter: (qr.top + qr.bottom) / 2,
                            areaCenter: (heading.bottom + sectionBounds.bottom - border * scale) / 2,
                            shift: expectedRem * parseFloat(getComputedStyle(document.documentElement).fontSize) * scale,
                        };
                    }""", expected_rem)
                    self.assertAlmostEqual(bounds["qrCenter"], bounds["areaCenter"] - bounds["shift"], delta=0.2)

    async def test_preview_sections_have_white_backgrounds_across_themes(self) -> None:
        for theme in posters.THEME_COLORS:
            with self.subTest(theme=theme):
                rendered = layout.templates.env.get_template("posters/document.html").render(
                    poster=DRAFT, width=1200, height=800,
                    sections=[("results", "<p>Findings</p>")], authors=[],
                    theme=f"{theme} corners-rounded colored-section-headers",
                    fonts="technical", layout="arena",
                )
                await self.page.set_content(rendered)
                for stylesheet in ("themes.css", "pages/poster-document.css"):
                    await self.page.add_style_tag(path=str(ROOT / "static/css" / stylesheet))
                section = self.page.locator(".poster-sections > section")
                self.assertEqual(await section.evaluate(
                    "element => getComputedStyle(element).backgroundColor",
                ), "rgb(255, 255, 255)")
                self.assertEqual(await section.evaluate(
                    "element => getComputedStyle(element).borderTopStyle",
                ), "solid")
                self.assertEqual(await section.evaluate(
                    "element => getComputedStyle(element).borderTopWidth",
                ), "3px")
                self.assertEqual(await section.evaluate(
                    "element => getComputedStyle(element).borderTopColor",
                ), await section.evaluate("""element => {
                    const probe = document.createElement('span');
                    probe.style.color = 'var(--border-color)';
                    element.append(probe);
                    const color = getComputedStyle(probe).color;
                    probe.remove();
                    return color;
                }"""))
                self.assertEqual(await section.evaluate(
                    "element => getComputedStyle(element).borderRadius",
                ), await self.page.locator(".poster-document").evaluate(
                    "element => getComputedStyle(element).getPropertyValue('--border-radius').trim()",
                ))

    async def test_placeholder_preview_can_be_saved_as_a_thumbnail(self) -> None:
        image = await poster_thumbnail("<p>Preview unavailable: dimensions are not set.</p>")
        self.assertEqual(source_processing.image_dimensions(image), (640, 640))

    async def dimensions(self) -> dict:
        return await self.page.evaluate("""() => {
            const viewport = document.getElementById("poster-container");
            const menu = document.querySelector(".basic-menu").getBoundingClientRect();
            const controls = document.getElementById("controls").getBoundingClientRect();
            const canvas = document.getElementById("poster-canvas").getBoundingClientRect();
            const bounds = viewport.getBoundingClientRect();
            return {
                top: bounds.top, bottom: bounds.bottom, width: bounds.width,
                canvasLeft: canvas.left - bounds.left, canvasTop: canvas.top - bounds.top,
                menuBottom: menu.bottom, controlsTop: controls.top, controlsBottom: controls.bottom,
                canvasWidth: canvas.width, canvasHeight: canvas.height,
                scrollWidth: viewport.scrollWidth, clientWidth: viewport.clientWidth,
                scrollHeight: viewport.scrollHeight, clientHeight: viewport.clientHeight,
                bodyWidth: document.body.scrollWidth, bodyHeight: document.body.scrollHeight,
                sliderMin: Number(document.getElementById("poster-zoom").min),
            };
        }""")

    async def test_theme_dialog_previews_selects_and_saves_without_changing_fonts(self) -> None:
        await self.editor()
        await self.page.add_script_tag(path=str(ROOT / "static/javascript/layout-editor.js"))
        await self.page.add_script_tag(path=str(ROOT / "static/javascript/layout-theme.js"))
        await self.page.evaluate("""() => {
            document.body.className = "blue corners-square technical";
            window.themeRequests = [];
            window.fetch = async (url, options) => {
                window.themeRequests.push({url, data: JSON.parse(options.body)});
                return {ok: true, json: async () => ({ok: true})};
            };
        }""")
        await self.page.locator("#appearance").click()
        await self.page.locator("#theme").click()
        self.assertTrue(await self.page.locator("#theme-dialog").is_visible())
        self.assertTrue(await self.page.locator("input[name='color'][value='blue']").is_checked())
        self.assertTrue(await self.page.locator("input[name='corners'][value='square']").is_checked())
        await self.page.locator("label:has(input[name='color'][value='green'])").click()
        await self.page.locator("label:has(input[name='corners'][value='slightly-rounded'])").click()
        await self.page.locator("label:has(input[name='colored_section_headers'])").click()
        await self.page.locator("#theme-apply").click()
        self.assertFalse(await self.page.locator("#theme-dialog").is_visible())
        self.assertEqual(set((await self.page.locator("body").get_attribute("class")).split()), {
            "technical", "green", "corners-slightly-rounded", "colored-section-headers",
        })
        self.assertEqual(await self.page.evaluate("window.themeRequests"), [
            {"url": "/layout/theme", "data": {
                "pid": 11, "color": "green", "corners": "slightly-rounded",
                "colored_poster_header": False, "colored_section_headers": True,
            }},
        ])
        await self.page.locator("#theme").click()
        self.assertTrue(await self.page.locator("input[name='color'][value='green']").is_checked())
        await self.page.locator("label:has(input[name='color'][value='red'])").click()
        await self.page.keyboard.press("Escape")
        await self.page.wait_for_function("!document.getElementById('theme-dialog').open")
        self.assertFalse(await self.page.locator("#theme-dialog").is_visible())
        self.assertTrue(await self.page.locator("#appearance-controls").is_visible())
        self.assertEqual(set((await self.page.locator("body").get_attribute("class")).split()), {
            "technical", "green", "corners-slightly-rounded", "colored-section-headers",
        })
        await self.page.locator("#theme").click()
        await self.page.locator("#theme-cancel").click()
        self.assertFalse(await self.page.locator("#theme-dialog").is_visible())
        self.assertEqual(await self.page.evaluate("window.themeRequests.length"), 1)
        await self.page.evaluate("""() => {
            document.body.className = "yellow corners-rounded technical";
            window.themeRequests = [];
        }""")
        await self.page.locator("#theme").click()
        self.assertFalse(await self.page.locator("#theme-options input[name='color']:checked").count())
        await self.page.locator("#theme-apply").click()
        self.assertFalse(await self.page.locator("#theme-dialog").is_visible())
        self.assertEqual(set((await self.page.locator("body").get_attribute("class")).split()), {
            "technical", "yellow", "corners-rounded",
        })
        self.assertEqual(await self.page.evaluate("window.themeRequests[0].data.color"), "yellow")

    async def test_theme_options_show_all_controls_and_fit_small_screens(self) -> None:
        await self.page.set_viewport_size({"width": 1200, "height": 1100})
        await self.editor()
        await self.page.evaluate("document.getElementById('theme-dialog').showModal()")
        color_inputs = self.page.locator("#theme-options input[name='color']")
        self.assertEqual(
            await color_inputs.evaluate_all("inputs => inputs.map(input => input.value)"),
            list(posters.THEME_COLORS),
        )
        self.assertEqual(await self.page.locator("#theme-options input[name='corners']").count(), 4)
        self.assertEqual(await self.page.locator("#theme-options input[type='checkbox']").count(), 2)
        for width, height in ((1200, 1100), (360, 500)):
            await self.page.set_viewport_size({"width": width, "height": height})
            bounds = await self.page.locator("#theme-dialog").bounding_box()
            self.assertGreaterEqual(bounds["x"], 0)
            self.assertLessEqual(bounds["x"] + bounds["width"], width)
            self.assertGreaterEqual(bounds["y"], 0)
            self.assertLessEqual(bounds["y"] + bounds["height"], height)

    async def test_theme_dialog_save_failure_allows_retry_and_small_screens(self) -> None:
        await self.editor()
        await self.page.add_script_tag(path=str(ROOT / "static/javascript/layout-editor.js"))
        await self.page.add_script_tag(path=str(ROOT / "static/javascript/layout-theme.js"))
        await self.page.evaluate("""() => {
            document.body.className = "blue corners-square modern";
            window.fetch = async () => ({
                ok: false, json: async () => ({detail: "Storage unavailable."}),
            });
        }""")
        await self.page.set_viewport_size({"width": 360, "height": 500})
        await self.page.locator("#appearance").click()
        await self.page.locator("#theme").click()
        bounds = await self.page.locator("#theme-dialog").bounding_box()
        self.assertIsNotNone(bounds)
        self.assertGreaterEqual(bounds["x"], 0)
        self.assertLessEqual(bounds["x"] + bounds["width"], 360)
        self.assertTrue(await self.page.locator("#theme-dialog").evaluate(
            """dialog => dialog.scrollWidth <= dialog.clientWidth
                && dialog.scrollHeight <= dialog.clientHeight && dialog.scrollTop === 0""",
        ))
        self.assertGreaterEqual(bounds["y"], 0)
        self.assertLessEqual(bounds["y"] + bounds["height"], 500)
        await self.page.locator("label:has(input[name='color'][value='red'])").click()
        await self.page.locator("#theme-apply").click()
        self.assertTrue(await self.page.locator("#theme-dialog").is_visible())
        self.assertIn("Storage unavailable.", await self.page.locator("#theme-status").inner_text())
        self.assertEqual(await self.page.locator("body").get_attribute("class"), "blue corners-square modern")
        self.assertTrue(await self.page.locator("#theme-apply").is_enabled())
        await self.page.evaluate("""() => {
            window.fetch = async () => ({ok: true, json: async () => ({ok: true})});
        }""")
        await self.page.locator("#theme-apply").click()
        self.assertFalse(await self.page.locator("#theme-dialog").is_visible())
        self.assertEqual(await self.page.locator("body").get_attribute("class"), "modern red corners-square")

    async def set_zoom(self, value: str) -> None:
        await self.page.locator("#poster-zoom").evaluate("""(slider, value) => {
            slider.value = value === "fit" ? slider.min : value;
            slider.dispatchEvent(new Event("input", {bubbles: true}));
        }""", value)

    async def test_editor_viewport_zoom_and_fit_for_all_templates(self) -> None:
        for template in posters.TEMPLATES:
            with self.subTest(template=template):
                await self.page.set_viewport_size({"width": 900, "height": 700})
                await self.editor(template)
                await self.set_zoom("100")
                full = await self.dimensions()
                self.assertAlmostEqual(full["canvasWidth"], DRAFT.inches[0] * 96, delta=0.1)
                self.assertAlmostEqual(full["canvasHeight"], DRAFT.inches[1] * 96, delta=0.1)
                self.assertAlmostEqual(full["top"], full["menuBottom"], delta=0.1)
                self.assertAlmostEqual(full["bottom"], full["controlsTop"], delta=0.1)
                self.assertAlmostEqual(full["controlsBottom"], 700, delta=0.1)
                self.assertAlmostEqual(full["width"], 900, delta=0.1)
                self.assertEqual(full["bodyWidth"], 900)
                self.assertEqual(full["bodyHeight"], 700)
                title_width = await self.page.locator("#title").evaluate("element => element.offsetWidth")
                await self.set_zoom("fit")
                fit = await self.dimensions()
                self.assertLessEqual(fit["scrollWidth"], fit["clientWidth"] + 1)
                self.assertLessEqual(fit["scrollHeight"], fit["clientHeight"] + 1)
                self.assertAlmostEqual(
                    fit["canvasWidth"] / full["canvasWidth"], fit["sliderMin"] / 100, delta=1e-6,
                )
                self.assertEqual(
                    await self.page.locator("#title").evaluate("element => element.offsetWidth"),
                    title_width,
                )
                await self.set_zoom("50")
                halfway = await self.dimensions()
                self.assertAlmostEqual(halfway["canvasWidth"], full["canvasWidth"] / 2, delta=0.1)
                await self.set_zoom("100")
                self.assertAlmostEqual(
                    (await self.dimensions())["canvasWidth"], full["canvasWidth"], delta=0.1,
                )

    async def test_purchased_viewer_fits_zooms_and_scrolls_without_editing(self) -> None:
        errors = []
        self.page.on("pageerror", lambda error: errors.append(str(error)))
        for template in posters.TEMPLATES:
            for width, height in ((900, 700), (360, 500)):
                with self.subTest(template=template, viewport=(width, height)):
                    await self.page.set_viewport_size({"width": width, "height": height})
                    await self.editor(template, replace(DRAFT, purchased=True), read_only=True)
                    fit = await self.dimensions()
                    self.assertLessEqual(fit["scrollWidth"], fit["clientWidth"] + 1)
                    self.assertLessEqual(fit["scrollHeight"], fit["clientHeight"] + 1)
                    self.assertAlmostEqual(fit["top"], fit["menuBottom"], delta=0.1)
                    self.assertAlmostEqual(fit["bottom"], fit["controlsTop"], delta=0.1)
                    self.assertAlmostEqual(fit["controlsBottom"], height, delta=0.1)
                    self.assertEqual((fit["bodyWidth"], fit["bodyHeight"]), (width, height))
                    self.assertEqual(await self.page.locator(
                        '[contenteditable="true"], [contenteditable="plaintext-only"], '
                        '.resize-overlay, #editor-controls, dialog',
                    ).count(), 0)
                    self.assertTrue(await self.page.get_by_role(
                        "link", name="Back to posters", exact=True,
                    ).is_visible())
                    await self.set_zoom("100")
                    full = await self.dimensions()
                    self.assertAlmostEqual(full["canvasWidth"], DRAFT.inches[0] * 96, delta=0.1)
                    self.assertAlmostEqual(full["canvasHeight"], DRAFT.inches[1] * 96, delta=0.1)
                    self.assertGreater(full["scrollWidth"], full["clientWidth"])
                    self.assertGreater(full["scrollHeight"], full["clientHeight"])
                    await self.page.locator("#poster-container").evaluate("""viewport => {
                        viewport.scrollLeft = viewport.scrollWidth;
                        viewport.scrollTop = viewport.scrollHeight;
                    }""")
                    self.assertTrue(await self.page.locator("#poster-container").evaluate(
                        "viewport => viewport.scrollLeft > 0 && viewport.scrollTop > 0",
                    ))
                    await self.set_zoom("fit")
                    fitted = await self.dimensions()
                    self.assertLessEqual(fitted["scrollWidth"], fitted["clientWidth"] + 1)
                    self.assertLessEqual(fitted["scrollHeight"], fitted["clientHeight"] + 1)
        self.assertEqual(errors, [])

    async def test_editor_initially_fits_and_centers_poster(self) -> None:
        for width, height in ((900, 700), (360, 500), (1100, 800)):
            for template in posters.TEMPLATES:
                with self.subTest(viewport=(width, height), template=template):
                    await self.page.set_viewport_size({"width": width, "height": height})
                    await self.editor(template)
                    dimensions = await self.dimensions()
                    self.assertLess(dimensions["sliderMin"], 100)
                    self.assertAlmostEqual(
                        dimensions["canvasWidth"] / (DRAFT.inches[0] * 96),
                        dimensions["sliderMin"] / 100, delta=1e-6,
                    )
                    self.assertLessEqual(dimensions["scrollWidth"], dimensions["clientWidth"] + 1)
                    self.assertLessEqual(dimensions["scrollHeight"], dimensions["clientHeight"] + 1)
                    self.assertAlmostEqual(
                        dimensions["canvasLeft"] + dimensions["canvasWidth"] / 2,
                        dimensions["clientWidth"] / 2, delta=1,
                    )
                    self.assertAlmostEqual(
                        dimensions["canvasTop"] + dimensions["canvasHeight"] / 2,
                        dimensions["clientHeight"] / 2, delta=1,
                    )

    async def test_fit_tracks_viewport_menu_and_content_resizing(self) -> None:
        await self.editor()
        await self.set_zoom("fit")
        for width, height in ((360, 500), (1100, 800)):
            await self.page.set_viewport_size({"width": width, "height": height})
            await self.page.wait_for_timeout(100)
            dimensions = await self.dimensions()
            self.assertAlmostEqual(dimensions["top"], dimensions["menuBottom"], delta=0.1)
            self.assertAlmostEqual(dimensions["bottom"], dimensions["controlsTop"], delta=0.1)
            self.assertLessEqual(dimensions["scrollWidth"], dimensions["clientWidth"] + 1)
            self.assertLessEqual(dimensions["scrollHeight"], dimensions["clientHeight"] + 1)
        previous = (await self.dimensions())["sliderMin"]
        await self.page.locator("#layout").evaluate("element => element.style.height = '6000px'")
        await self.page.wait_for_timeout(100)
        dimensions = await self.dimensions()
        self.assertAlmostEqual(dimensions["sliderMin"], previous, delta=0.01)
        self.assertLessEqual(dimensions["scrollHeight"], dimensions["clientHeight"] + 1)
        await self.assert_content_bounds()

    async def test_fit_tracks_wikkit_panel(self) -> None:
        await self.page.route("https://presto.test/**", lambda route: route.fulfill(body="<!doctype html>"))
        for height, width_limited in ((1000, False), (1200, True)):
            with self.subTest(height=height, width_limited=width_limited):
                await self.page.goto("https://presto.test/")
                await self.page.set_viewport_size({"width": 900, "height": height})
                await self.editor()
                await self.set_zoom("fit")
                original = await self.dimensions()
                await self.page.evaluate("document.body.dataset.wikkitOffline = 'true'")
                await self.page.add_script_tag(path=str(ROOT / "static/javascript/wikkit.js"))
                await self.page.evaluate("window.wikkit = connect(() => {})")
                await self.page.evaluate("wikkit.execute({does: 'show-chat'})")
                await self.page.wait_for_timeout(600)
                opened = await self.dimensions()
                self.assertAlmostEqual(opened["clientWidth"], original["clientWidth"] - 256, delta=1)
                if width_limited:
                    self.assertLess(opened["sliderMin"], original["sliderMin"])
                else:
                    self.assertAlmostEqual(opened["sliderMin"], original["sliderMin"], delta=0.01)
                self.assertLessEqual(opened["scrollWidth"], opened["clientWidth"] + 1)
                self.assertLessEqual(opened["scrollHeight"], opened["clientHeight"] + 1)
                await self.page.evaluate("wikkit.execute({does: 'hide-chat'})")
                await self.page.wait_for_timeout(600)
                closed = await self.dimensions()
                self.assertAlmostEqual(closed["clientWidth"], original["clientWidth"], delta=1)
                self.assertAlmostEqual(closed["sliderMin"], original["sliderMin"], delta=0.01)

    async def test_zoom_centers_poster_without_clipping_scrollable_edges(self) -> None:
        for template in posters.TEMPLATES:
            with self.subTest(template=template):
                await self.page.set_viewport_size({"width": 900, "height": 700})
                await self.editor(template)
                for zoom in ("100", "50", "fit"):
                    await self.set_zoom(zoom)
                    dimensions = await self.dimensions()
                    for offset, size, available in (
                        ("canvasLeft", "canvasWidth", "clientWidth"),
                        ("canvasTop", "canvasHeight", "clientHeight"),
                    ):
                        if dimensions[size] <= dimensions[available]:
                            self.assertAlmostEqual(
                                dimensions[offset],
                                (dimensions[available] - dimensions[size]) / 2,
                                delta=1,
                            )
                        else:
                            self.assertLessEqual(dimensions[offset], 1)
                            self.assertGreaterEqual(
                                dimensions[offset] + dimensions[size], dimensions[available] - 1,
                            )
                await self.set_zoom("100")
                await self.page.locator("#poster-container").evaluate("""element => {
                    element.scrollLeft = element.scrollWidth;
                    element.scrollTop = element.scrollHeight;
                }""")
                await self.set_zoom("fit")
                dimensions = await self.dimensions()
                self.assertAlmostEqual(
                    dimensions["canvasLeft"],
                    (dimensions["clientWidth"] - dimensions["canvasWidth"]) / 2,
                    delta=1,
                )
                self.assertAlmostEqual(
                    dimensions["canvasTop"],
                    (dimensions["clientHeight"] - dimensions["canvasHeight"]) / 2,
                    delta=1,
                )

    async def test_zoom_keeps_poster_center_fixed_in_both_directions(self) -> None:
        for width, height in ((900, 700), (500, 900)):
            with self.subTest(viewport=(width, height)):
                await self.page.set_viewport_size({"width": width, "height": height})
                await self.editor()
                await self.set_zoom("fit")
                for zoom in ("30", "50", "75", "100", "75", "50", "30", "fit"):
                    await self.set_zoom(zoom)
                    dimensions = await self.dimensions()
                    self.assertAlmostEqual(
                        dimensions["canvasLeft"] + dimensions["canvasWidth"] / 2,
                        dimensions["clientWidth"] / 2,
                        delta=2,
                    )
                    self.assertAlmostEqual(
                        dimensions["canvasTop"] + dimensions["canvasHeight"] / 2,
                        dimensions["clientHeight"] / 2,
                        delta=2,
                    )

    async def test_zoom_preserves_panned_viewport_center(self) -> None:
        await self.page.set_viewport_size({"width": 900, "height": 700})
        await self.editor()
        await self.set_zoom("100")
        await self.page.locator("#poster-container").evaluate("""element => {
            const canvas = document.getElementById("poster-canvas").getBoundingClientRect();
            element.scrollLeft = canvas.width * 0.4 - element.clientWidth / 2;
            element.scrollTop = canvas.height * 0.4 - element.clientHeight / 2;
        }""")
        for zoom in ("75", "50", "75", "100"):
            await self.set_zoom(zoom)
            dimensions = await self.dimensions()
            self.assertAlmostEqual(
                dimensions["canvasLeft"] + dimensions["canvasWidth"] * 0.4,
                dimensions["clientWidth"] / 2,
                delta=2,
            )
            self.assertAlmostEqual(
                dimensions["canvasTop"] + dimensions["canvasHeight"] * 0.4,
                dimensions["clientHeight"] / 2,
                delta=2,
            )

    async def test_layout_bottom_margin_is_preserved_when_content_overflows(self) -> None:
        for template in posters.TEMPLATES:
            with self.subTest(template=template):
                await self.editor(template)
                await self.page.locator("#layout").evaluate(
                    "element => element.style.height = '6000px'",
                )
                await self.page.wait_for_function(
                    "() => document.getElementById('poster-content').style.transform !== 'scale(1)'",
                )
                for zoom in ("100", "fit"):
                    await self.set_zoom(zoom)
                    bounds = await self.page.evaluate("""() => {
                        const content = document.getElementById("poster-content");
                        const layout = document.getElementById("layout");
                        const area = content.getBoundingClientRect();
                        const rect = layout.getBoundingClientRect();
                        const scale = area.height / content.offsetHeight;
                        const style = getComputedStyle(layout);
                        return {
                            gap: area.bottom - rect.bottom,
                            left: rect.left - area.left,
                            right: area.right - rect.right,
                            margins: {
                                gap: parseFloat(style.marginBottom) * scale,
                                left: parseFloat(style.marginLeft) * scale,
                                right: parseFloat(style.marginRight) * scale,
                            },
                        };
                    }""")
                    for side in ("gap", "left", "right"):
                        self.assertGreaterEqual(bounds[side], bounds["margins"][side] - 1)

    async def assert_content_bounds(self) -> None:
        bounds = await self.page.evaluate("""() => {
            const canvas = document.getElementById("poster-canvas");
            const content = document.getElementById("poster-content");
            const poster = canvas.getBoundingClientRect();
            const scale = poster.width / canvas.offsetWidth;
            const style = getComputedStyle(canvas);
            const area = {
                left: poster.left + parseFloat(style.paddingLeft) * scale,
                top: poster.top + parseFloat(style.paddingTop) * scale,
                right: poster.right - parseFloat(style.paddingRight) * scale,
                bottom: poster.bottom - parseFloat(style.paddingBottom) * scale,
            };
            const rectangles = [content, ...content.querySelectorAll("*")]
                .map(element => element.getBoundingClientRect())
                .filter(rect => rect.width && rect.height);
            return {
                area, padding: parseFloat(style.paddingLeft),
                gutter: parseFloat(getComputedStyle(document.getElementById("layout")).gap),
                left: Math.min(...rectangles.map(rect => rect.left)),
                top: Math.min(...rectangles.map(rect => rect.top)),
                right: Math.max(...rectangles.map(rect => rect.right)),
                bottom: Math.max(...rectangles.map(rect => rect.bottom)),
            };
        }""")
        self.assertAlmostEqual(bounds["padding"], 5 * bounds["gutter"], delta=0.1)
        for side in ("left", "top"):
            self.assertGreaterEqual(bounds[side], bounds["area"][side] - 1)
        for side in ("right", "bottom"):
            self.assertLessEqual(bounds[side], bounds["area"][side] + 1)

    async def test_poster_margins_and_vertical_sections_fill_available_height(self) -> None:
        for template in posters.TEMPLATES:
            with self.subTest(template=template):
                await self.editor(template)
                await self.assert_content_bounds()
                sections = await self.page.locator(
                    ".layout .pane:not(.horizontal), .layout .section-parent.vertical",
                ).evaluate_all(
                    """panes => panes.map(pane => {
                        const children = [...pane.children];
                        const gutter = parseFloat(getComputedStyle(pane).gap);
                        return {
                            height: pane.clientHeight,
                            occupied: children.reduce((sum, child) => sum + child.offsetHeight, 0)
                                + Math.max(0, children.length - 1) * gutter,
                        };
                    })""",
                )
                for section in sections:
                    self.assertAlmostEqual(section["height"], section["occupied"], delta=2)
                layout_bottom = await self.page.locator("#layout").evaluate(
                    "element => element.getBoundingClientRect().bottom",
                )
                content_bottom = await self.page.locator("#poster-content").evaluate(
                    "element => element.getBoundingClientRect().bottom",
                )
                bottom_margin = await self.page.locator("#layout").evaluate("""element => {
                    const content = document.getElementById("poster-content");
                    const scale = content.getBoundingClientRect().height / content.offsetHeight;
                    return parseFloat(getComputedStyle(element).marginBottom) * scale;
                }""")
                self.assertAlmostEqual(layout_bottom + bottom_margin, content_bottom, delta=1)

    async def test_methods_clips_overflow_inside_its_pane_when_body_font_grows(self) -> None:
        for template in posters.TEMPLATES:
            await self.editor(template)
            await self.page.locator("#methods .content").evaluate("""element => {
                element.innerHTML = "<p>Detailed experimental methods and observations. </p>"
                    .repeat(20);
            }""")
            for font_size in ("1.2rem", "2.0rem"):
                for zoom in ("100", "fit"):
                    with self.subTest(template=template, font_size=font_size, zoom=zoom):
                        await self.page.locator("#poster-canvas").evaluate(
                            "(element, size) => element.style.fontSize = size", font_size,
                        )
                        await self.set_zoom(zoom)
                        bounds = await self.page.locator("#methods").evaluate("""section => {
                            const pane = section.parentElement;
                            return {
                                bottom: section.getBoundingClientRect().bottom,
                                resultsBottom: document.getElementById("results")
                                    .getBoundingClientRect().bottom,
                                paneBottom: pane.getBoundingClientRect().bottom,
                                height: pane.clientHeight, scrollHeight: pane.scrollHeight,
                                overflow: getComputedStyle(section).overflow,
                                clipped: section.scrollHeight > section.clientHeight,
                                fit: document.getElementById("poster-content").style.transform,
                            };
                        }""")
                        self.assertAlmostEqual(bounds["bottom"], bounds["resultsBottom"], delta=1)
                        self.assertAlmostEqual(bounds["bottom"], bounds["paneBottom"], delta=1)
                        self.assertLessEqual(bounds["scrollHeight"], bounds["height"] + 1)
                        self.assertEqual(bounds["overflow"], "hidden")
                        if template == "arena":
                            self.assertEqual(bounds["fit"], "scale(1)")
                            self.assertEqual(bounds["clipped"], font_size == "2.0rem")

    async def test_panes_fill_grid_rows_and_horizontal_panes_anchor_to_bottom(self) -> None:
        for template in posters.TEMPLATES:
            for gutter in ("1rem", "6rem"):
                for footer_lines in (1, 8):
                    with self.subTest(template=template, gutter=gutter, footer_lines=footer_lines):
                        await self.editor(template)
                        await self.page.locator("#poster-canvas").evaluate(
                            "(element, gutter) => element.style.setProperty('--gutter', gutter)",
                            gutter,
                        )
                        await self.page.locator("#pane3 .content").evaluate_all(
                            """(elements, lines) => elements.forEach(element => {
                                element.innerHTML = "Footer<br>".repeat(lines);
                            })""",
                            footer_lines,
                        )
                        for zoom in ("100", "fit"):
                            await self.set_zoom(zoom)
                            bounds = await self.page.locator("#layout").evaluate("""layout => {
                                const rect = layout.getBoundingClientRect();
                                const scale = rect.width / layout.offsetWidth;
                                const gutter = parseFloat(getComputedStyle(layout).rowGap) * scale;
                                const panes = [...layout.children].map(pane => ({
                                    top: pane.getBoundingClientRect().top,
                                    bottom: pane.getBoundingClientRect().bottom,
                                    horizontal: pane.classList.contains("horizontal"),
                                }));
                                return {
                                    bottom: rect.bottom, gutter,
                                    panes: panes.map(pane => ({
                                        ...pane,
                                        nextTop: Math.min(rect.bottom + gutter,
                                            ...panes.filter(next => next.top > pane.top + 1)
                                                .map(next => next.top)),
                                    })),
                                };
                            }""")
                            for pane in bounds["panes"]:
                                if pane["horizontal"]:
                                    self.assertAlmostEqual(pane["bottom"], bounds["bottom"], delta=1)
                                else:
                                    self.assertAlmostEqual(
                                        pane["bottom"], pane["nextTop"] - bounds["gutter"], delta=1,
                                    )

    async def test_horizontal_pane_uses_twenty_percent_of_available_layout_height(self) -> None:
        await self.editor("arena")
        for gutter in ("1rem", "6rem"):
            await self.page.locator("#poster-canvas").evaluate(
                "(element, gutter) => element.style.setProperty('--gutter', gutter)", gutter,
            )
            available_height = None
            for lines in (1, 100):
                await self.page.locator("#pane3 .content").evaluate_all(
                    """(elements, lines) => elements.forEach(element => {
                        element.innerHTML = "Footer<br>".repeat(lines);
                    })""", lines,
                )
                for zoom in ("100", "fit"):
                    await self.set_zoom(zoom)
                    bounds = await self.page.locator("#layout").evaluate("""layout => {
                        const footer = layout.querySelector(".pane.horizontal");
                        const rect = footer.getBoundingClientRect();
                        const scale = rect.height / footer.offsetHeight;
                        return {
                            available: layout.clientHeight
                                - parseFloat(getComputedStyle(layout).rowGap),
                            height: footer.offsetHeight,
                            sections: [...footer.children].map(section => ({
                                height: section.getBoundingClientRect().height / scale,
                                overflow: getComputedStyle(section).overflowY,
                                clientHeight: section.clientHeight,
                                scrollHeight: section.scrollHeight,
                            })),
                        };
                    }""")
                    if available_height is None:
                        available_height = bounds["available"]
                    self.assertAlmostEqual(bounds["available"], available_height, delta=1)
                    self.assertAlmostEqual(bounds["height"], bounds["available"] * 0.2, delta=1)
                    for section in bounds["sections"]:
                        self.assertAlmostEqual(section["height"], bounds["height"], delta=1)
                        self.assertEqual(section["overflow"], "hidden")
                        if lines == 100:
                            self.assertGreater(section["scrollHeight"], section["clientHeight"])

    async def test_upper_panes_fill_layout_with_and_without_footer(self) -> None:
        await self.editor("arena")
        for footer_present in (True, False):
            if not footer_present:
                await self.page.locator("#pane3").evaluate("pane => pane.remove()")
            for height in (2500, 3500):
                await self.page.locator("#layout").evaluate(
                    "(element, height) => element.style.height = `${height}px`", height,
                )
                await self.set_zoom("100")
                bounds = await self.page.locator("#layout").evaluate("""layout => {
                    const footer = layout.querySelector(".pane.horizontal");
                    const rect = layout.getBoundingClientRect();
                    const scale = rect.width / layout.offsetWidth;
                    return {
                        height: layout.clientHeight,
                        gutter: parseFloat(getComputedStyle(layout).rowGap),
                        footerHeight: footer ? footer.offsetHeight : 0,
                        footerBottom: footer ? (footer.getBoundingClientRect().bottom - rect.top) / scale : null,
                        panes: [...layout.querySelectorAll(".pane:not(.horizontal)")]
                            .map(pane => ({
                                top: (pane.getBoundingClientRect().top - rect.top) / scale,
                                bottom: (pane.getBoundingClientRect().bottom - rect.top) / scale,
                            })),
                        footerTop: footer ? (footer.getBoundingClientRect().top - rect.top) / scale : null,
                    };
                }""")
                if footer_present:
                    self.assertAlmostEqual(
                        bounds["footerHeight"],
                        (bounds["height"] - bounds["gutter"]) * 0.2, delta=1,
                    )
                    self.assertAlmostEqual(
                        bounds["footerBottom"], bounds["height"], delta=1,
                    )
                    self.assertAlmostEqual(
                        bounds["footerTop"],
                        bounds["height"] - bounds["footerHeight"], delta=1,
                    )
                for pane in bounds["panes"]:
                    self.assertAlmostEqual(pane["top"], 0, delta=1)
                    self.assertAlmostEqual(
                        pane["bottom"],
                        bounds["height"] - (
                            bounds["footerHeight"] + bounds["gutter"] if footer_present else 0
                        ),
                        delta=1,
                    )

    async def test_overflowing_content_shrinks_without_changing_poster_dimensions(self) -> None:
        for template in posters.TEMPLATES:
            with self.subTest(template=template):
                await self.editor(template)
                await self.set_zoom("100")
                await self.page.locator("#results .content").evaluate(
                    "(element, text) => element.textContent = text",
                    "Detailed experimental results and observations. " * 2500,
                )
                await self.page.wait_for_function(
                    "() => document.getElementById('poster-content').style.transform !== 'scale(1)'",
                )
                await self.assert_content_bounds()
                larger_overflows = await self.page.locator("#poster-content").evaluate("""element => {
                    const width = element.style.width;
                    const height = element.style.height;
                    element.style.width = `${parseFloat(width) / 1.01}px`;
                    element.style.height = `${parseFloat(height) / 1.01}px`;
                    const layout = document.getElementById("layout");
                    const bottom = layout.offsetTop + layout.offsetHeight
                        + parseFloat(getComputedStyle(layout).marginBottom);
                    const overflows = element.scrollWidth > element.clientWidth
                        || element.scrollHeight > element.clientHeight
                        || bottom > element.clientHeight;
                    element.style.width = width;
                    element.style.height = height;
                    return overflows;
                }""")
                self.assertTrue(larger_overflows)
                dimensions = await self.dimensions()
                self.assertAlmostEqual(dimensions["canvasWidth"], DRAFT.inches[0] * 96, delta=0.1)
                self.assertAlmostEqual(dimensions["canvasHeight"], DRAFT.inches[1] * 96, delta=0.1)
                await self.set_zoom("fit")
                await self.assert_content_bounds()
                await self.page.locator("#results .content").evaluate(
                    "element => element.textContent = 'Results'",
                )
                await self.page.wait_for_function(
                    "() => document.getElementById('poster-content').style.transform === 'scale(1)'",
                )

    async def test_header_measurement_handles_nested_zoom_canvas(self) -> None:
        await self.editor()
        await self.set_zoom("fit")
        widths = await balance_header_widths(await self.page.content(), DRAFT.inches[0] * 96)
        self.assertEqual(widths, {"#title": 100, "#authors": 100})

    async def test_header_measurement_uses_the_same_margins_as_the_editor(self) -> None:
        await self.editor()
        await self.page.locator("#poster-canvas").evaluate("""element => {
            element.style.width = "1400px";
            element.style.height = "2000px";
        }""")
        await self.page.locator("#title").evaluate("""element => {
            element.style.width = "100%";
            element.textContent = "A detailed investigation of cells and their response to treatment "
                + "with experimental observations and implications for future research";
        }""")
        await self.page.wait_for_timeout(100)
        widths = await balance_header_widths(await self.page.content(), 1400)
        expected = await balance_text_width(self.page, "#title")
        self.assertAlmostEqual(widths["#title"], expected, delta=0.01)

    async def test_images_and_unbroken_text_fit_with_custom_gutters(self) -> None:
        for template, width, height in (
            ("arena", 1400, 900), ("central", 1000, 1000), ("vertical", 900, 1400),
        ):
            with self.subTest(template=template):
                await self.editor(template)
                await self.page.locator("#poster-canvas").evaluate(
                    """(element, size) => {
                        element.style.width = `${size[0]}px`;
                        element.style.height = `${size[1]}px`;
                        element.style.setProperty("--gutter", "1rem");
                    }""", [width, height],
                )
                await self.page.locator("#results .content").evaluate("""element => {
                    element.textContent = "Observation".repeat(300);
                    const image = document.createElement("img");
                    image.style.width = "5000px";
                    image.style.height = "2000px";
                    image.alt = "Large research image";
                    element.append(image);
                }""")
                await self.page.evaluate(
                    "() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))",
                )
                await self.page.wait_for_function(
                    "() => document.getElementById('poster-content').style.transform !== 'scale(1)'",
                )
                await self.set_zoom("100")
                await self.assert_content_bounds()
                dimensions = await self.dimensions()
                self.assertAlmostEqual(dimensions["canvasWidth"], width, delta=0.1)
                self.assertAlmostEqual(dimensions["canvasHeight"], height, delta=0.1)

    async def test_small_poster_is_not_enlarged_and_slider_is_disabled(self) -> None:
        await self.editor()
        await self.page.locator("#poster-canvas").evaluate("""element => {
            element.style.width = "300px";
            element.style.height = "250px";
            element.style.setProperty("--gutter", "1rem");
            element.querySelector("#layout").style.display = "none";
        }""")
        await self.page.wait_for_function(
            "() => document.getElementById('poster-zoom').disabled",
        )
        self.assertEqual((await self.dimensions())["sliderMin"], 100)
        self.assertAlmostEqual((await self.dimensions())["canvasWidth"], 300, delta=0.1)
