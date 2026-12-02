import asyncio
import unittest
from pathlib import Path

from playwright.async_api import async_playwright

import graphics


ROOT = Path(__file__).resolve().parent.parent


class GraphicsEditorTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.playwright = await async_playwright().start()
        self.addAsyncCleanup(self.playwright.stop)
        self.browser = await self.playwright.chromium.launch()
        self.addAsyncCleanup(self.browser.close)
        self.page = await self.browser.new_page()
        await self.page.route(
            "**/layout/source?*",
            lambda route: route.fulfill(
                content_type="image/svg+xml",
                body='<svg xmlns="http://www.w3.org/2000/svg" width="400" height="200"></svg>',
            ),
        )
        await self.page.goto("about:blank")
        buttons = "".join(
            f'<button id="{name}">{name}</button>'
            for name in (
                "bold", "italic", "underline", "strikethrough", "superscript", "subscript",
                "ullist", "ollist", "code", "plaintext", "cut", "copy", "paste", "image",
                "graphics-left", "graphics-center", "graphics-right",
            )
        )
        await self.page.set_content(f"""
            <base href="http://example.test/"><body data-user-name="Ada">
            <div id="poster-canvas"><div id="layout" data-pid="11" data-graphics-safe-dpi="150">
                <div class="content" contenteditable="true" data-section="results">Hello</div>
                <div class="content" contenteditable="true" data-section="materials and methods">Methods</div>
                <div class="content" contenteditable="true" data-section="introduction">Intro</div>
                <div class="content" contenteditable="true" data-section="literature cited">References</div>
                <div class="content" contenteditable="true" data-section="additional information">Contact</div>
            </div></div>
            <div id="editor-controls">{buttons}</div>
            <output id="content-save-status"></output>
            <dialog id="graphics-dialog"><div id="graphics-grid"></div>
                <p id="graphics-status"></p><button id="graphics-cancel">Cancel</button>
                <button id="graphics-insert">Insert</button></dialog>
            <dialog id="graphics-preview"><h2 id="graphics-preview-title"></h2>
                <div id="graphics-preview-content"></div>
                <button id="graphics-preview-close">Close</button></dialog>
            </body>
        """)
        await self.page.evaluate("""() => {
            window.messages = [];
            window.wikkit = {say: text => messages.push(text)};
            window.requests = [];
            window.fetch = async url => {
                requests.push(url);
                return {ok: true, json: async () => ({ok: true, graphics: [
                    {sid: 22, type: 'png', filename: 'chart.png', math_expressions: []},
                    {sid: 23, type: 'math', filename: 'formula', math_expressions: ['x^2']},
                ]})};
            };
        }""")
        for script in ("layout-editor.js", "layout-graphics.js", "layout-graphic-controls.js"):
            await self.page.add_script_tag(path=str(ROOT / "static/javascript" / script))

    async def select_section(self, name: str) -> None:
        await self.page.locator(f'[data-section="{name}"]').evaluate("""element => {
            element.focus();
            const range = document.createRange();
            range.selectNodeContents(element);
            range.collapse(false);
            getSelection().removeAllRanges();
            getSelection().addRange(range);
        }""")
        await self.page.wait_for_timeout(20)

    async def test_no_section_and_restricted_section_show_wikkit_message(self) -> None:
        await self.page.locator("#image").click()
        self.assertIn("select a poster section", await self.page.evaluate("messages[0]"))
        await self.select_section("literature cited")
        await self.page.locator("#image").click()
        self.assertIn("reserved", await self.page.evaluate("messages[1]"))
        self.assertFalse(await self.page.locator("#graphics-dialog").evaluate("element => element.open"))
        self.assertEqual(await self.page.evaluate("requests"), [])

    async def test_picker_preview_cancel_and_insert_at_caret(self) -> None:
        await self.page.add_style_tag(path=str(ROOT / "static/css/graphics.css"))
        await self.select_section("results")
        await self.page.locator("#image").click()
        self.assertTrue(await self.page.locator("#graphics-dialog").evaluate("element => element.open"))
        self.assertIn("pid=11", (await self.page.evaluate("requests[0]")))
        choice = self.page.locator(".graphics-choice").first
        await choice.dblclick()
        self.assertEqual(await choice.get_attribute("aria-pressed"), "true")
        self.assertTrue(await self.page.locator("#graphics-preview").evaluate("element => element.open"))
        await self.page.locator("#graphics-preview-close").click()
        await self.page.locator("#graphics-cancel").click()
        self.assertEqual(await self.page.locator('[data-section="results"] .graphic').count(), 0)
        await self.select_section("results")
        await self.page.locator("#image").click()
        await self.page.locator(".graphics-choice").first.click()
        await self.page.locator("#graphics-insert").click()
        graphic = self.page.locator('[data-section="results"] .graphic')
        self.assertEqual(await graphic.count(), 1, await self.page.locator("#graphics-status").text_content())
        self.assertEqual(await graphic.get_attribute("data-sid"), "22")
        self.assertEqual(await graphic.get_attribute("contenteditable"), "false")
        self.assertEqual(await graphic.get_attribute("draggable"), "true")
        self.assertEqual(await graphic.evaluate("element => getComputedStyle(element).display"), "block")
        self.assertEqual(await graphic.locator("img").get_attribute("draggable"), "false")
        self.assertEqual(await graphic.locator("img").get_attribute("src"), "/layout/source?sid=22")
        self.assertTrue((await self.page.locator('[data-section="results"]').inner_html()).startswith("Hello"))

    async def test_inserted_graphic_grows_to_first_section_limit(self) -> None:
        await self.page.add_style_tag(path=str(ROOT / "static/css/graphics.css"))
        await self.page.add_style_tag(content="""
            #poster-canvas { transform: scale(0.5); transform-origin: top left; }
            .section { width: 400px; height: 400px; overflow: auto; }
            .section .graphic { margin: 0; max-width: 100%; }
            .section.height .graphic { max-height: 70px; }
        """)
        for case in ("area", "width", "height", "overflow"):
            with self.subTest(case=case):
                await self.page.locator('[data-section="results"]').evaluate("""(editor, kind) => {
                    editor.innerHTML = kind === "overflow"
                        ? '<div style="height: 300px">Text</div>' : '';
                    const section = document.createElement('div');
                    section.className = 'section';
                    if (kind === 'width') section.style.width = '200px';
                    if (kind === 'height') section.classList.add('height');
                    editor.replaceWith(section);
                    section.append(editor);
                }""", case)
                await self.select_section("results")
                await self.page.locator("#image").click()
                await self.page.locator(".graphics-choice").first.click()
                await self.page.locator("#graphics-insert").click()
                expected = 357 if case == "area" else 140 if case == "height" else 200
                await self.page.wait_for_function(
                    "expected => Number(document.querySelector('[data-section=\"results\"] .graphic').dataset.width) === expected",
                    arg=expected,
                )
                measurements = await self.page.locator('[data-section="results"] .graphic').evaluate("""graphic => {
                    const section = graphic.closest('.section');
                    const image = graphic.getBoundingClientRect();
                    const box = section.getBoundingClientRect();
                    return {
                        width: Number(graphic.dataset.width),
                        ratio: image.width * image.height / (box.width * box.height),
                        overflow: section.scrollHeight > section.clientHeight
                            || section.scrollWidth > section.clientWidth,
                    };
                }""")
                self.assertFalse(measurements["overflow"])
                self.assertLessEqual(measurements["ratio"], 0.4)
                if case == "area":
                    self.assertEqual(measurements["width"], 357)
                    graphic = self.page.locator('[data-section="results"] .graphic')
                    await graphic.click()
                    handle = await self.page.locator(".graphic-handle-e").bounding_box()
                    x = handle["x"] + handle["width"] / 2
                    y = handle["y"] + handle["height"] / 2
                    await self.page.mouse.move(x, y)
                    await self.page.mouse.down()
                    await self.page.mouse.move(x + 25, y)
                    await self.page.mouse.up()
                    self.assertGreater(int(await graphic.get_attribute("data-width")), 357)
                elif case == "height":
                    self.assertEqual(measurements["width"], 140)
                else:
                    self.assertEqual(measurements["width"], 200)
                await self.page.locator('[data-section="results"]').evaluate("""editor => {
                    const section = editor.parentElement;
                    editor.replaceChildren();
                    section.replaceWith(editor);
                }""")

    async def test_insertion_reports_when_even_the_smallest_graphic_cannot_fit(self) -> None:
        await self.page.add_style_tag(path=str(ROOT / "static/css/graphics.css"))
        await self.page.add_style_tag(content="""
            .section { width: 400px; height: 100px; overflow: auto; }
            .section .graphic { margin: 0; max-width: 100%; }
        """)
        await self.page.locator('[data-section="results"]').evaluate("""editor => {
            editor.innerHTML = '<div style="height: 150px">Text</div>';
            const section = document.createElement('div');
            section.className = 'section';
            editor.replaceWith(section);
            section.append(editor);
        }""")
        await self.select_section("results")
        await self.page.locator("#image").click()
        await self.page.locator(".graphics-choice").first.click()
        await self.page.locator("#graphics-insert").click()
        await self.page.wait_for_function("messages.some(message => message.includes('could not fit'))")
        graphic = self.page.locator('[data-section="results"] .graphic')
        self.assertEqual(await graphic.get_attribute("data-width"), "1")

    async def test_growth_starts_automatically_at_a_constant_rate_and_stops_at_limit(self) -> None:
        await self.page.add_style_tag(path=str(ROOT / "static/css/graphics.css"))
        await self.page.add_style_tag(content="""
            .section { width: 400px; height: 400px; overflow: auto; }
            .section .graphic { margin: 0; max-width: 100%; }
        """)
        await self.page.evaluate("""() => {
            window.requestAnimationFrame = callback => { window.growthFrame = callback; return 1; };
            window.cancelAnimationFrame = () => { window.growthFrame = null; };
            window.advanceGrowth = timestamp => {
                const callback = window.growthFrame;
                window.growthFrame = null;
                callback(timestamp);
            };
            const editor = document.querySelector('[data-section="results"]');
            editor.innerHTML = '';
            const section = document.createElement('div');
            section.className = 'section';
            editor.replaceWith(section);
            section.append(editor);
        }""")
        await self.select_section("results")
        await self.page.locator("#image").click()
        await self.page.locator(".graphics-choice").first.click()
        await self.page.locator("#graphics-insert").click()
        await self.page.wait_for_function("typeof window.growthFrame === 'function'")
        graphic = self.page.locator('[data-section="results"] .graphic')
        for timestamp, width in ((0, 1), (250, 76), (500, 151), (1000, 301), (1250, 357)):
            await self.page.evaluate("time => window.advanceGrowth(time)", timestamp)
            self.assertEqual(int(await graphic.get_attribute("data-width")), width)
        self.assertFalse(await self.page.evaluate("typeof window.growthFrame === 'function'"))
        self.assertEqual(int(await graphic.get_attribute("data-height")), 179)

        await graphic.evaluate("element => element.remove()")
        await self.select_section("results")
        await self.page.locator("#image").click()
        await self.page.locator(".graphics-choice").first.click()
        await self.page.locator("#graphics-insert").click()
        await self.page.wait_for_function("typeof window.growthFrame === 'function'")
        await self.page.evaluate("window.advanceGrowth(0); window.advanceGrowth(500)")
        await self.page.locator(".section").evaluate("section => section.style.height = '150px'")
        await self.page.evaluate("window.advanceGrowth(750)")
        self.assertEqual(int(await graphic.get_attribute("data-width")), 218)
        self.assertFalse(await self.page.evaluate("typeof window.growthFrame === 'function'"))

    async def test_growth_uses_screen_pixels_at_fractional_zoomed_section_sizes(self) -> None:
        await self.page.add_style_tag(path=str(ROOT / "static/css/graphics.css"))
        await self.page.add_style_tag(content="""
            #poster-canvas { transform: scale(0.25); transform-origin: top left; }
            .section { box-sizing: border-box; width: 799.4px; height: 1200px;
                padding: 3rem; overflow: auto; }
        """)
        await self.page.evaluate("""() => {
            window.requestAnimationFrame = callback => { window.growthFrame = callback; return 1; };
            window.cancelAnimationFrame = () => { window.growthFrame = null; };
            const editor = document.querySelector('[data-section="results"]');
            const section = document.createElement('div');
            section.className = 'section';
            editor.replaceWith(section);
            section.append(editor);
        }""")
        await self.select_section("results")
        await self.page.locator("#image").click()
        await self.page.locator(".graphics-choice").first.click()
        await self.page.locator("#graphics-insert").click()
        await self.page.wait_for_function("typeof window.growthFrame === 'function'")
        graphic = self.page.locator('[data-section="results"] .graphic')
        initial = await graphic.evaluate("element => element.getBoundingClientRect().width")
        await self.page.evaluate("window.growthFrame(0); window.growthFrame(250)")
        current = await graphic.evaluate("element => element.getBoundingClientRect().width")
        self.assertAlmostEqual(current - initial, 75, delta=0.5)
        self.assertTrue(await self.page.evaluate("typeof window.growthFrame === 'function'"))
        await self.page.locator("#poster-canvas").evaluate(
            "canvas => canvas.style.transform = 'scale(0.5)'"
        )
        zoomed = await graphic.evaluate("element => element.getBoundingClientRect().width")
        await self.page.evaluate("window.growthFrame(350)")
        current = await graphic.evaluate("element => element.getBoundingClientRect().width")
        self.assertAlmostEqual(current - zoomed, 30, delta=0.5)

    async def test_growth_searches_below_previous_width_after_section_shrinks(self) -> None:
        await self.page.add_style_tag(path=str(ROOT / "static/css/graphics.css"))
        await self.page.add_style_tag(content="""
            .section { width: 400px; height: 400px; overflow: auto; }
            .section .graphic { margin: 0; max-width: 100%; }
        """)
        await self.page.evaluate("""() => {
            window.requestAnimationFrame = callback => { window.growthFrame = callback; return 1; };
            window.cancelAnimationFrame = () => { window.growthFrame = null; };
            window.advanceGrowth = timestamp => {
                const callback = window.growthFrame;
                window.growthFrame = null;
                callback(timestamp);
            };
            const editor = document.querySelector('[data-section="results"]');
            editor.innerHTML = '';
            const section = document.createElement('div');
            section.className = 'section';
            editor.replaceWith(section);
            section.append(editor);
        }""")
        await self.select_section("results")
        await self.page.locator("#image").click()
        await self.page.locator(".graphics-choice").first.click()
        await self.page.locator("#graphics-insert").click()
        await self.page.wait_for_function("typeof window.growthFrame === 'function'")
        graphic = self.page.locator('[data-section="results"] .graphic')
        await self.page.evaluate("window.advanceGrowth(0); window.advanceGrowth(500)")
        previous_width = int(await graphic.get_attribute("data-width"))
        await self.page.locator(".section").evaluate("section => section.style.height = '40px'")
        await self.page.evaluate("window.advanceGrowth(750)")
        fitted_width = int(await graphic.get_attribute("data-width"))
        self.assertLess(fitted_width, previous_width)
        self.assertLessEqual(fitted_width * int(await graphic.get_attribute("data-height")), 6400)
        self.assertFalse(await self.page.evaluate("typeof window.growthFrame === 'function'"))

        await graphic.evaluate("element => element.remove()")
        await self.page.locator(".section").evaluate("section => section.style.height = '400px'")
        await self.select_section("results")
        await self.page.locator("#image").click()
        await self.page.locator(".graphics-choice").first.click()
        await self.page.locator("#graphics-insert").click()
        await self.page.wait_for_function("typeof window.growthFrame === 'function'")
        await self.page.evaluate("window.advanceGrowth(0); window.advanceGrowth(500)")
        await self.page.locator(".section").evaluate(
            "section => { section.style.width = '1px'; section.style.height = '1px'; }",
        )
        await self.page.evaluate("window.advanceGrowth(750)")
        self.assertEqual(await graphic.get_attribute("data-width"), "1")
        self.assertFalse(await self.page.evaluate("typeof window.growthFrame === 'function'"))
        self.assertTrue(await self.page.evaluate("messages.some(message => message.includes('could not fit'))"))

    async def test_selecting_a_growing_graphic_stops_automatic_growth(self) -> None:
        await self.page.add_style_tag(path=str(ROOT / "static/css/graphics.css"))
        await self.page.add_style_tag(content="""
            .section { width: 400px; height: 400px; overflow: auto; }
            .section .graphic { margin: 0; max-width: 100%; }
        """)
        await self.page.evaluate("""() => {
            window.requestAnimationFrame = callback => { window.growthFrame = callback; return 1; };
            window.cancelAnimationFrame = () => { window.growthFrame = null; };
            const editor = document.querySelector('[data-section="results"]');
            editor.innerHTML = '';
            const section = document.createElement('div');
            section.className = 'section';
            editor.replaceWith(section);
            section.append(editor);
        }""")
        await self.select_section("results")
        await self.page.locator("#image").click()
        await self.page.locator(".graphics-choice").first.click()
        await self.page.locator("#graphics-insert").click()
        await self.page.wait_for_function("typeof window.growthFrame === 'function'")
        await self.page.evaluate("window.growthFrame(0); window.growthFrame(250)")
        graphic = self.page.locator('[data-section="results"] .graphic')
        await graphic.click()
        self.assertFalse(await self.page.evaluate("typeof window.growthFrame === 'function'"))
        self.assertEqual(await graphic.get_attribute("data-width"), "76")

    async def test_math_grows_resizes_and_survives_save_and_clipboard(self) -> None:
        await self.page.add_style_tag(path=str(ROOT / "static/css/graphics.css"))
        await self.page.add_style_tag(content="""
            .graphic-math { font-size: 2rem; }
            .section { width: 900px; height: 1000px; overflow: auto; }
            .section .graphic { margin: 0; max-width: 100%; }
            mjx-container { display: block; text-align: center; }
        """)
        await self.page.add_script_tag(path=str(ROOT / "static/javascript/mathjax.js"))
        await self.page.evaluate("""() => {
            MathJax.startup.defaultReady = () => {
                MathJax.startup.promise = Promise.resolve();
                MathJax.typesetClear = () => {};
                MathJax.typesetPromise = async roots => {
                    for (const root of roots) {
                        for (const wrapper of root.querySelectorAll('[data-mathjax-tex]')) {
                            const rendered = document.createElement('mjx-container');
                            const math = document.createElement('mjx-math');
                            math.textContent = wrapper.dataset.mathjaxTex;
                            rendered.append(math);
                            wrapper.replaceChildren(rendered);
                        }
                    }
                };
            };
            MathJax.startup.ready();
            window.fetch = async () => ({ok: true, json: async () => ({ok: true, graphics: [
                {sid: 23, type: 'math', filename: 'formula', math_expressions: ['x^2', 'y^2']},
            ]})});
            window.requestAnimationFrame = callback => { window.growthFrame = callback; return 1; };
            window.cancelAnimationFrame = () => { window.growthFrame = null; };
            const editor = document.querySelector('[data-section="results"]');
            editor.innerHTML = '';
            const section = document.createElement('div');
            section.className = 'section';
            editor.replaceWith(section);
            section.append(editor);
        }""")
        await self.page.wait_for_function("typeof MathJax.typesetPromise === 'function'")
        await self.select_section("results")
        await self.page.locator("#image").click()
        await self.page.locator(".graphics-choice").last.click()
        await self.page.locator("#graphics-insert").click()
        await self.page.wait_for_function("typeof window.growthFrame === 'function'")
        graphic = self.page.locator('[data-section="results"] .graphic')
        await self.page.evaluate("window.growthFrame(0); window.growthFrame(250)")
        self.assertEqual(await graphic.locator("mjx-math").count(), 2)
        before = await graphic.locator("mjx-math").first.evaluate("math => math.getBoundingClientRect().width")
        first_font = float(await graphic.get_attribute("data-math-font-size"))
        await self.page.evaluate("window.growthFrame(500)")
        after = await graphic.locator("mjx-math").first.evaluate("math => math.getBoundingClientRect().width")
        second_font = float(await graphic.get_attribute("data-math-font-size"))
        self.assertEqual(int(await graphic.get_attribute("data-width")), 151)
        self.assertAlmostEqual(second_font / first_font, 151 / 76, delta=0.01)
        self.assertGreater(after, before * 1.9)
        await graphic.evaluate("element => window.cancelPosterGraphicGrowth(element)")

        editor = self.page.locator('[data-section="results"]')
        saved = graphics.clean_section(await editor.evaluate("element => mathJaxSource.serialize(element)"))
        await editor.evaluate("(element, value) => { element.innerHTML = value; }", saved)
        self.assertTrue(await self.page.evaluate(
            "mathJaxSource.typeset(document.querySelector('[data-section=\"results\"]'))"
        ))
        self.assertAlmostEqual(
            await graphic.locator("mjx-math").first.evaluate("math => math.getBoundingClientRect().width"),
            after, delta=1,
        )
        self.assertAlmostEqual(float(await graphic.get_attribute("data-math-font-size")), second_font)

        await graphic.click()
        handle = await self.page.locator(".graphic-handle-e").bounding_box()
        x = handle["x"] + handle["width"] / 2
        y = handle["y"] + handle["height"] / 2
        await self.page.mouse.move(x, y)
        await self.page.mouse.down()
        await self.page.mouse.move(x - 30, y)
        await self.page.mouse.up()
        resized_width = int(await graphic.get_attribute("data-width"))
        resized_font = float(await graphic.get_attribute("data-math-font-size"))
        self.assertLess(resized_width, 151)
        self.assertAlmostEqual(resized_font / second_font, resized_width / 151, delta=0.01)
        self.assertLess(
            await graphic.locator("mjx-math").first.evaluate("math => math.getBoundingClientRect().width"),
            after,
        )

        copied = await self.page.evaluate("""() => {
            const graphic = document.querySelector('[data-section="results"] .graphic');
            const range = document.createRange();
            range.selectNode(graphic);
            getSelection().removeAllRanges();
            getSelection().addRange(range);
            const data = new DataTransfer();
            document.querySelector('[data-section="results"]').dispatchEvent(
                new ClipboardEvent('copy', {bubbles: true, cancelable: true, clipboardData: data})
            );
            return data.getData('text/html');
        }""")
        await self.select_section("introduction")
        await self.page.evaluate("""html => {
            const editor = document.querySelector('[data-section="introduction"]');
            const range = document.createRange();
            range.selectNodeContents(editor);
            range.collapse(false);
            window.pastePosterGraphic(editor, range, html);
        }""", copied)
        pasted = self.page.locator('[data-section="introduction"] .graphic')
        self.assertEqual(await pasted.get_attribute("data-math-font-size"), str(resized_font))
        self.assertEqual(int(await pasted.get_attribute("data-width")), resized_width)

        await editor.evaluate("""element => {
            element.replaceChildren();
            element.parentElement.style.width = '300px';
            element.parentElement.style.height = '300px';
        }""")
        await self.select_section("results")
        await self.page.locator("#image").click()
        await self.page.locator(".graphics-choice").last.click()
        await self.page.locator("#graphics-insert").click()
        await self.page.wait_for_function("typeof window.growthFrame === 'function'")
        await self.page.evaluate("window.growthFrame(0); window.growthFrame(2000)")
        limits = await graphic.evaluate("""element => {
            const section = element.closest('.section');
            const box = element.getBoundingClientRect();
            const area = section.getBoundingClientRect();
            return {
                ratio: box.width * box.height / (area.width * area.height),
                overflow: section.scrollWidth > section.clientWidth
                    || section.scrollHeight > section.clientHeight,
            };
        }""")
        self.assertFalse(await self.page.evaluate("typeof window.growthFrame === 'function'"))
        self.assertFalse(limits["overflow"])
        self.assertLessEqual(limits["ratio"], 0.4)
        self.assertGreater(limits["ratio"], 0.39)

    async def test_math_insertion_reports_unavailable_mathjax(self) -> None:
        await self.select_section("results")
        await self.page.locator("#image").click()
        await self.page.locator(".graphics-choice").last.click()
        await self.page.locator("#graphics-insert").click()
        await self.page.wait_for_function(
            "messages.some(message => message.includes('MathJax is unavailable'))"
        )

    async def test_delayed_image_load_does_not_override_a_user_resize(self) -> None:
        release = asyncio.Event()

        async def delayed_image(route) -> None:
            await release.wait()
            await route.fulfill(
                content_type="image/svg+xml",
                body='<svg xmlns="http://www.w3.org/2000/svg" width="400" height="200"></svg>',
            )

        await self.page.route("**/layout/source?*", delayed_image)
        await self.page.add_style_tag(path=str(ROOT / "static/css/graphics.css"))
        await self.select_section("results")
        await self.page.locator("#image").click()
        await self.page.locator(".graphics-choice").first.click()
        await self.page.locator("#graphics-insert").click()
        graphic = self.page.locator('[data-section="results"] .graphic')
        await graphic.evaluate("""element => {
            element.dataset.width = '90';
            element.dataset.height = '45';
            element.style.width = '90px';
            element.style.height = '45px';
        }""")
        release.set()
        await graphic.locator("img").evaluate("image => image.decode()")
        await self.page.wait_for_timeout(50)
        self.assertEqual(await graphic.get_attribute("data-width"), "90")
        self.assertEqual(await graphic.get_attribute("data-height"), "45")

    async def test_selecting_before_image_load_cancels_pending_growth(self) -> None:
        release = asyncio.Event()

        async def delayed_image(route) -> None:
            await release.wait()
            await route.fulfill(
                content_type="image/svg+xml",
                body='<svg xmlns="http://www.w3.org/2000/svg" width="400" height="200"></svg>',
            )

        await self.page.route("**/layout/source?*", delayed_image)
        await self.select_section("results")
        await self.page.locator("#image").click()
        await self.page.locator(".graphics-choice").first.click()
        await self.page.locator("#graphics-insert").click()
        graphic = self.page.locator('[data-section="results"] .graphic')
        await graphic.evaluate("element => element.click()")
        release.set()
        await graphic.locator("img").evaluate("image => image.decode()")
        await self.page.wait_for_timeout(100)
        self.assertEqual(await graphic.get_attribute("data-width"), "1")

    async def test_failed_image_load_is_reported(self) -> None:
        await self.page.route("**/layout/source?*", lambda route: route.abort())
        await self.select_section("results")
        await self.page.locator("#image").click()
        await self.page.locator(".graphics-choice").first.click()
        await self.page.locator("#graphics-insert").click()
        await self.page.wait_for_function(
            "messages.some(message => message.includes('graphic could not be loaded'))"
        )

    async def test_dragging_graphic_uses_small_preview(self) -> None:
        await self.page.evaluate("""() => {
            window.dragImages = [];
            DataTransfer.prototype.setDragImage = function(element, x, y) {
                dragImages.push({element, x, y});
            };
            const graphic = document.createElement("span");
            graphic.className = "graphic";
            graphic.dataset.sid = "22";
            graphic.draggable = true;
            graphic.innerHTML = '<img src="/layout/source?sid=22" alt="Chart">';
            document.querySelector('[data-section="results"]').append(graphic);
            graphic.dispatchEvent(new DragEvent("dragstart", {
                bubbles: true, dataTransfer: new DataTransfer(),
            }));
        }""")
        self.assertEqual(await self.page.evaluate("""() => {
            const {element, x, y} = dragImages[0];
            return [element.style.width, element.style.height, x, y, element.isConnected];
        }"""), ["120px", "90px", 0, 0, True])
        await self.page.evaluate("document.dispatchEvent(new DragEvent('dragend'))")
        self.assertFalse(await self.page.evaluate("dragImages[0].element.isConnected"))

    async def test_replacing_deleted_graphic_shows_previous_assessments_with_a_notice(self) -> None:
        await self.page.evaluate("""() => {
            const editor = document.querySelector('[data-section="results"]');
            editor.insertAdjacentHTML("beforeend", '<span class="graphic" data-sid="22"></span>');
            editor.querySelector(".graphic").remove();
            editor.dispatchEvent(new Event("input", {bubbles: true}));
            window.fetch = async () => ({ok: true, json: async () => ({
                ok: true, graphics: [{
                    sid: 23, type: "png", filename: "replacement.png",
                    math_expressions: [], stale_assessments: ["results"],
                }],
            })});
        }""")
        await self.select_section("results")
        await self.page.locator("#image").click()
        choice = self.page.locator(".graphics-choice")
        self.assertEqual(await choice.count(), 1)
        self.assertIn("previous assessments", await self.page.locator("#graphics-status").text_content())
        self.assertIn("Assessment out of date", await choice.text_content())
        await choice.click()
        await self.page.locator("#graphics-insert").click()
        self.assertEqual(
            await self.page.locator('[data-section="results"] .graphic').get_attribute("data-sid"),
            "23",
        )

    async def test_dragging_math_graphic_scales_to_fit_preview(self) -> None:
        await self.page.add_style_tag(content=".graphic-math { font-size: 80px; }")
        await self.page.evaluate("""() => {
            window.dragImages = [];
            DataTransfer.prototype.setDragImage = function(element, x, y) {
                dragImages.push({element, x, y});
            };
            const graphic = document.createElement("span");
            graphic.className = "graphic";
            graphic.dataset.sid = "23";
            graphic.dataset.type = "math";
            graphic.draggable = true;
            graphic.innerHTML = '<span class="graphic-math">' + "x + ".repeat(20) + "</span>";
            document.querySelector('[data-section="results"]').append(graphic);
            graphic.dispatchEvent(new DragEvent("dragstart", {
                bubbles: true, dataTransfer: new DataTransfer(),
            }));
        }""")
        preview = await self.page.evaluate("""() => {
            const {element} = dragImages[0];
            const content = element.querySelector("span");
            const bounds = content.getBoundingClientRect();
            return {
                transform: content.style.transform,
                width: bounds.width,
                height: bounds.height,
                previewWidth: element.clientWidth - 8,
                previewHeight: element.clientHeight - 8,
            };
        }""")
        self.assertNotEqual(preview["transform"], "scale(1)")
        self.assertGreater(preview["width"], 0)
        self.assertGreater(preview["height"], 0)
        self.assertLessEqual(preview["width"], preview["previewWidth"])
        self.assertLessEqual(preview["height"], preview["previewHeight"])

    async def test_alignment_options_place_graphics_left_center_or_right(self) -> None:
        await self.page.add_style_tag(path=str(ROOT / "static/css/graphics.css"))
        await self.page.add_style_tag(content="""
            .content { width: 600px; }
        """)
        editor = self.page.locator('[data-section="results"]')
        graphic = await editor.evaluate_handle("""editor => {
            const graphic = document.createElement('span');
            graphic.className = 'graphic';
            graphic.style.width = '100px';
            graphic.style.height = '40px';
            editor.append(graphic);
            return graphic;
        }""")
        for placement in ("left", "center", "right"):
            with self.subTest(placement=placement):
                await graphic.evaluate(
                    "(element, placement) => element.dataset.placement = placement", placement,
                )
                bounds = await graphic.evaluate("""element => ({
                    display: getComputedStyle(element).display,
                    float: getComputedStyle(element).float,
                    graphic: element.getBoundingClientRect().toJSON(),
                    editor: element.parentElement.getBoundingClientRect().toJSON(),
                })""")
                if placement == "center":
                    self.assertEqual(bounds["display"], "block")
                    self.assertAlmostEqual(
                        bounds["graphic"]["left"] + bounds["graphic"]["width"] / 2,
                        bounds["editor"]["left"] + bounds["editor"]["width"] / 2,
                    )
                else:
                    self.assertEqual(bounds["float"], placement)
    async def test_native_drag_moves_graphic_and_rejects_restricted_section(self) -> None:
        await self.page.add_style_tag(path=str(ROOT / "static/css/graphics.css"))
        await self.page.add_style_tag(content="""
            .content { width: 600px; height: 200px; border: 1px solid; }
        """)
        await self.select_section("results")
        await self.page.locator("#image").click()
        await self.page.locator(".graphics-choice").first.click()
        await self.page.locator("#graphics-insert").click()
        graphic = self.page.locator('[data-section="results"] .graphic')
        await graphic.locator("img").evaluate("""img => {
            const canvas = document.createElement('canvas');
            canvas.width = canvas.height = 40;
            img.src = canvas.toDataURL();
        }""")
        await graphic.locator("img").evaluate("img => img.decode()")
        await graphic.evaluate("graphic => window.cancelPosterGraphicGrowth(graphic)")
        await self.page.evaluate("""() => {
            window.editedSections = [];
            document.querySelectorAll('.content').forEach(editor =>
                editor.addEventListener('input', () => editedSections.push(editor.dataset.section)));
        }""")
        intro = self.page.locator('[data-section="introduction"]')
        await graphic.drag_to(intro, target_position={"x": 400, "y": 30})
        self.assertEqual(await graphic.count(), 1)
        self.assertEqual(await intro.locator(".graphic").count(), 0)
        self.assertIn("cannot be placed", await self.page.evaluate("messages.at(-1)"))
        methods = self.page.locator('[data-section="materials and methods"]')
        await methods.evaluate("""editor => {
            editor.insertAdjacentHTML('beforeend', '<span class="graphic" data-sid="23"></span>');
        }""")
        await graphic.drag_to(methods, target_position={"x": 500, "y": 20})
        self.assertEqual(await graphic.count(), 1)
        self.assertIn("must first cut or otherwise delete", await self.page.evaluate("messages.at(-1)"))
        await methods.locator(".graphic").evaluate("element => element.remove()")
        await graphic.drag_to(methods, target_position={"x": 500, "y": 20})
        moved = methods.locator(".graphic")
        self.assertEqual(await moved.count(), 1)
        self.assertEqual(await moved.get_attribute("data-placement"), "right")
        self.assertEqual(await self.page.locator('[data-section="results"] .graphic').count(), 0)
        self.assertEqual(await self.page.evaluate("editedSections"), ["results", "materials and methods"])

    async def test_second_graphic_requires_deleting_the_existing_one(self) -> None:
        await self.page.locator('[data-section="results"]').evaluate("""editor => {
            editor.innerHTML += '<span class="graphic" data-type="png"></span>';
        }""")
        await self.select_section("results")
        await self.page.locator("#image").click()
        self.assertIn("Ada, you must first cut or otherwise delete the existing graphic in the results section",
                      await self.page.evaluate("messages.at(-1)"))
        self.assertFalse(await self.page.locator("#graphics-dialog").evaluate("element => element.open"))
        self.assertEqual(await self.page.evaluate("requests"), [])

    async def test_alignment_controls_change_selected_graphic_placement(self) -> None:
        await self.page.locator('[data-section="results"]').evaluate("""editor => {
            editor.innerHTML = '<span class="graphic" data-sid="22" data-type="png" ' +
                'data-placement="center"><img alt="Chart"></span>';
        }""")
        graphic = self.page.locator('[data-section="results"] .graphic')
        await graphic.click()

        button_ids = ("graphics-left", "graphics-center", "graphics-right")
        for button_id, placement in (
            ("graphics-left", "left"),
            ("graphics-center", "center"),
            ("graphics-right", "right"),
        ):
            button = self.page.locator(f"#{button_id}")
            self.assertFalse(await button.is_disabled())
            await button.click()
            self.assertEqual(await graphic.get_attribute("data-placement"), placement)
            for candidate in button_ids:
                self.assertEqual(
                    await self.page.locator(f"#{candidate}").get_attribute("aria-pressed"),
                    str(candidate == button_id).lower(),
                )

    async def test_qr_replacement_no_leaves_the_section_unchanged(self) -> None:
        await self.page.evaluate("""() => {
            wikkit.requestResponse = async () => 'no';
            window.fetch = async () => ({ok: true, json: async () => ({ok: true, exists: true})});
        }""")
        await self.select_section("additional information")
        await self.page.locator("#image").click()
        await self.page.wait_for_function("messages.length === 2")
        self.assertIn("already exists", await self.page.evaluate("messages[0]"))
        self.assertIn("won’t replace", await self.page.evaluate("messages[1]"))
        self.assertEqual(await self.page.locator('[data-section="additional information"]').inner_html(), "Contact")

    async def test_qr_requires_an_explicit_confirmation(self) -> None:
        await self.page.evaluate("""() => {
            const answers = ['maybe', 'no'];
            wikkit.requestResponse = async () => answers.shift();
            window.fetch = async () => ({ok: true, json: async () => ({ok: true, exists: true})});
        }""")
        await self.select_section("additional information")
        await self.page.locator("#image").click()
        await self.page.wait_for_function("messages.length === 3")
        self.assertIn("answer yes or no", await self.page.evaluate("messages[1]"))
        self.assertIn("won’t replace", await self.page.evaluate("messages[2]"))
        self.assertEqual(await self.page.locator('[data-section="additional information"]').inner_html(), "Contact")

    async def test_qr_creation_prompts_and_displays_the_saved_section(self) -> None:
        await self.page.evaluate("""() => {
            const answers = ['yes', 'https://example.test/'];
            wikkit.requestResponse = async () => answers.shift();
            window.flushPosterContent = async () => { window.flushed = true; };
            window.fetch = async (url, options) => {
                if (!options) return {ok: true, json: async () => ({ok: true, exists: false})};
                window.qrRequest = JSON.parse(options.body);
                return {ok: true, json: async () => ({ok: true, content:
                    '<h2>Additional Information</h2><p>Contact</p><span class="graphic" data-sid="7"></span>'})};
            };
        }""")
        await self.select_section("additional information")
        await self.page.locator("#image").click()
        await self.page.wait_for_function("window.qrRequest !== undefined")
        self.assertTrue(await self.page.evaluate("window.flushed"))
        self.assertEqual(await self.page.evaluate("window.qrRequest"), {
            "pid": 11, "url": "https://example.test/", "replace": False,
        })
        section = self.page.locator('[data-section="additional information"]')
        await self.page.wait_for_function(
            "document.querySelector('[data-section=\"additional information\"] .graphic') !== null"
        )
        self.assertEqual(await section.locator("h2").count(), 0)
        self.assertEqual(await section.get_attribute("contenteditable"), "true")

    async def test_resize_warns_for_low_dpi_and_drag_snaps(self) -> None:
        await self.page.add_style_tag(path=str(ROOT / "static/css/graphics.css"))
        await self.page.add_style_tag(content="""
            [data-section="results"] { width: 800px; height: 500px; }
        """)
        await self.select_section("results")
        await self.page.locator("#image").click()
        await self.page.locator(".graphics-choice").first.click()
        await self.page.locator("#graphics-insert").click()
        graphic = self.page.locator('[data-section="results"] .graphic')
        await graphic.locator("img").evaluate("""img => {
            const canvas = document.createElement('canvas');
            canvas.width = canvas.height = 10;
            img.src = canvas.toDataURL();
        }""")
        await self.page.wait_for_function(
            "document.querySelector('.graphic img').naturalWidth === 10"
        )
        await graphic.click()
        initial = await graphic.bounding_box()
        self.assertEqual(await self.page.locator(".graphic-handle").count(), 8)
        handle = await self.page.locator(".graphic-handle-e").bounding_box()
        await self.page.mouse.move(handle["x"] + handle["width"] / 2, handle["y"] + handle["height"] / 2)
        await self.page.mouse.down()
        await self.page.mouse.move(handle["x"] + handle["width"] / 2 + 80, handle["y"] + handle["height"] / 2)
        await self.page.mouse.up()
        self.assertAlmostEqual(
            float(await graphic.get_attribute("data-width")) / float(await graphic.get_attribute("data-height")),
            initial["width"] / initial["height"],
            places=2,
        )
        self.assertIn("likely to be blurry", await self.page.evaluate("messages.at(-1)"))
        move = await self.page.locator(".graphic-move").bounding_box()
        bounds = await self.page.locator('[data-section="results"]').bounding_box()
        await self.page.mouse.move(move["x"] + move["width"] / 2, move["y"] + move["height"] / 2)
        await self.page.mouse.down()
        await self.page.mouse.move(bounds["x"] + bounds["width"] * .9, bounds["y"] + 5)
        await self.page.mouse.up()
        self.assertEqual(await graphic.get_attribute("data-placement"), "right")

    async def test_resize_preserves_aspect_ratio_and_stops_at_container_space(self) -> None:
        await self.page.add_style_tag(path=str(ROOT / "static/css/graphics.css"))
        await self.page.add_style_tag(content="""
            [data-section="results"] { width: 260px; height: 140px; padding: 0; }
            [data-section="results"] .graphic { max-width: 100%; margin: 0; }
        """)
        await self.page.locator('[data-section="results"]').evaluate("""editor => {
            editor.innerHTML = '<span class="graphic" data-sid="22" data-type="png" ' +
                'data-placement="center" data-width="100" data-height="100" ' +
                'style="width:100px;height:100px"><img alt="Chart"></span>';
            const canvas = document.createElement('canvas');
            canvas.width = canvas.height = 10;
            editor.querySelector('img').src = canvas.toDataURL();
        }""")
        await self.page.locator(".graphic img").evaluate("image => image.decode()")
        graphic = self.page.locator('[data-section="results"] .graphic')
        await graphic.click()
        handle = await self.page.locator(".graphic-handle-e").bounding_box()
        await self.page.mouse.move(handle["x"] + handle["width"] / 2, handle["y"] + handle["height"] / 2)
        await self.page.mouse.down()
        await self.page.mouse.move(handle["x"] + handle["width"] / 2 + 200, handle["y"] + handle["height"] / 2)
        await self.page.mouse.up()
        width = int(await graphic.get_attribute("data-width"))
        height = int(await graphic.get_attribute("data-height"))
        self.assertEqual(width, height)
        self.assertEqual(height, 140)
        self.assertLessEqual(await graphic.evaluate("element => element.getBoundingClientRect().bottom"),
                             await self.page.locator('[data-section="results"]').evaluate(
                                 "element => element.getBoundingClientRect().bottom"))

    async def test_first_resize_grows_smoothly_with_centered_or_floated_graphics(self) -> None:
        await self.page.add_style_tag(path=str(ROOT / "static/css/graphics.css"))
        await self.page.add_style_tag(content="""
            #poster-canvas { transform: scale(0.75); transform-origin: top left; }
            [data-section="results"] { width: 500px; height: 600px; padding: 0; }
        """)
        for placement, maximum in (("center", 436), ("left", 468)):
            with self.subTest(placement=placement):
                await self.page.locator('[data-section="results"]').evaluate("""(editor, placement) => {
                    editor.innerHTML = `<span class="graphic" data-sid="22" data-type="png"
                        data-placement="${placement}" data-width="100" data-height="100"
                        style="width:100px;height:100px"><img alt="Chart"></span>`;
                    const canvas = document.createElement('canvas');
                    canvas.width = canvas.height = 10;
                    editor.querySelector('img').src = canvas.toDataURL();
                }""", placement)
                graphic = self.page.locator('[data-section="results"] .graphic')
                await graphic.locator("img").evaluate("image => image.decode()")
                await graphic.click()
                handle = await self.page.locator(".graphic-handle-e").bounding_box()
                x = handle["x"] + handle["width"] / 2
                y = handle["y"] + handle["height"] / 2
                await self.page.mouse.move(x, y)
                await self.page.mouse.down()
                for delta in (40, 80):
                    await self.page.mouse.move(x + delta * 0.75, y)
                    self.assertEqual(int(await graphic.get_attribute("data-width")), 100 + delta)
                await self.page.mouse.move(x + 600 * 0.75, y)
                self.assertEqual(int(await graphic.get_attribute("data-width")), maximum)
                await self.page.mouse.up()

    async def test_graphic_clipboard_respects_destination_section(self) -> None:
        await self.page.add_style_tag(path=str(ROOT / "static/css/graphics.css"))
        await self.select_section("results")
        await self.page.locator("#image").click()
        await self.page.locator(".graphics-choice").first.click()
        await self.page.locator("#graphics-insert").click()
        await self.page.locator('[data-section="results"] .graphic').click()
        html = await self.page.evaluate("""() => {
            const data = new DataTransfer();
            const event = new ClipboardEvent('cut', {bubbles: true, cancelable: true, clipboardData: data});
            document.querySelector('[data-section="results"]').dispatchEvent(event);
            return data.getData('text/html');
        }""")
        self.assertIn('data-presto-pid="11"', html)
        self.assertEqual(await self.page.locator('[data-section="results"] .graphic').count(), 0)
        await self.select_section("introduction")
        await self.page.evaluate("""html => {
            const data = new DataTransfer();
            data.setData('text/html', html);
            const event = new ClipboardEvent('paste', {bubbles: true, cancelable: true, clipboardData: data});
            document.querySelector('[data-section="introduction"]').dispatchEvent(event);
        }""", html)
        self.assertEqual(await self.page.locator('[data-section="introduction"] .graphic').count(), 0)
        self.assertIn("cannot be pasted", await self.page.evaluate("messages.at(-1)"))
        await self.select_section("materials and methods")
        await self.page.evaluate("""html => {
            const data = new DataTransfer();
            data.setData('text/html', html);
            document.querySelector('[data-section="materials and methods"]').dispatchEvent(
                new ClipboardEvent('paste', {bubbles: true, cancelable: true, clipboardData: data})
            );
        }""", html)
        graphic = self.page.locator('[data-section="materials and methods"] .graphic')
        self.assertEqual(await graphic.count(), 1)
        self.assertEqual(await graphic.get_attribute("data-sid"), "22")
        self.assertEqual(await graphic.get_attribute("draggable"), "true")
        self.assertEqual(await graphic.get_attribute("contenteditable"), "false")
        await self.page.evaluate("""html => {
            const data = new DataTransfer();
            data.setData('text/html', html);
            document.querySelector('[data-section="materials and methods"]').dispatchEvent(
                new ClipboardEvent('paste', {bubbles: true, cancelable: true, clipboardData: data})
            );
        }""", html)
        self.assertEqual(await graphic.count(), 1)
        self.assertIn("Ada, you must first cut or otherwise delete the existing graphic",
                      await self.page.evaluate("messages.at(-1)"))
        handled = await self.page.evaluate("""html => {
            const editor = document.querySelector('[data-section="materials and methods"]');
            const range = document.createRange();
            range.selectNodeContents(editor);
            range.collapse(false);
            return window.pastePosterGraphic(editor, range, html);
        }""", html)
        self.assertTrue(handled)
        self.assertEqual(await graphic.count(), 1)
