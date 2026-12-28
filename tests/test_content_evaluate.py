import os
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from playwright.async_api import async_playwright

import layout
from routers import conferences as conference_routes
from tests import test_content


ROOT = Path(__file__).resolve().parent.parent

EVALUATION_MARKUP = """
    <main>
    <img class="wizard-banner" width="2400" height="400" alt="Wikkit examining a diagram">
    <h1>Evaluating your graphics</h1>
    <script id="evaluation-poster" type="application/json">{"pid":11,"next_page":"/content/optimize"}</script>
    <p id="evaluation-status"></p>
    <div id="evaluation-progress" hidden>
        <progress id="evaluation-progress-meter" aria-label="Graphics evaluated"></progress>
        <span id="evaluation-remaining"></span>
    </div>
    <div id="graphic-evaluations" tabindex="0" role="region" aria-label="Graphic evaluations" hidden></div>
    <div class="evaluation-actions">
        <button id="retry-evaluation" hidden>Try Again</button>
    </div>
    </main>
"""


class GraphicEvaluationPageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        playwright = await async_playwright().start()
        self.addAsyncCleanup(playwright.stop)
        browser = await playwright.chromium.launch()
        self.addAsyncCleanup(browser.close)
        self.page = await browser.new_page()

    async def load_page(self, events: list[dict[str, object]], *, poster: bool = False) -> None:
        markup = EVALUATION_MARKUP
        if poster:
            markup = markup.replace("/content/optimize", "/layout/edit")
        await self.page.set_content(markup)
        await self.page.evaluate("""() => {
            document.body.classList.add('wikkit-page');
            document.body.dataset.page = 'content-evaluate';
        }""")
        await self.page.add_style_tag(path=str(ROOT / "static/css/main.css"))
        await self.page.add_style_tag(path=str(ROOT / "static/css/router.css"))
        await self.page.add_style_tag(path=str(ROOT / "static/css/pages/content-evaluate.css"))
        await self.page.evaluate("""events => {
            window.messages = [];
            window.commands = [];
            window.requestCount = 0;
            window.wikkit = {
                say: message => {
                    messages.push(message);
                    let log = document.getElementById('chatlog');
                    if (!log) {
                        log = document.createElement('div');
                        log.id = 'chatlog';
                        log.style.position = 'fixed';
                        log.style.top = '0';
                        log.style.right = '0';
                        document.body.append(log);
                    }
                    log.insertAdjacentHTML('beforeend', message);
                    return Promise.resolve();
                },
                execute: command => commands.push(command),
                requestResponse: () => new Promise(resolve => { window.answerWikkit = resolve; }),
            };
            window.fetch = async (url, options) => {
                window.requestCount++;
                window.request = {url, method: options.method, body: options.body};
                const data = events.map(event => JSON.stringify(event)).join("\\n") + "\\n";
                return new Response(data, {
                    status: 200,
                    headers: {"Content-Type": "application/x-ndjson"},
                });
            };
        }""", events)
        await self.page.add_script_tag(path=str(ROOT / "static/javascript/common.js"))
        await self.page.add_script_tag(path=str(ROOT / "static/javascript/pages/content-evaluate.js"))

    async def test_results_and_suitability_use_either_section(self) -> None:
        def result(sid: int, category: str, filename: str, methods: str, findings: str):
            return {
                "type": "result",
                "source": {"sid": sid, "category": category, "filename": filename},
                "complexity": {"score": 0.125, "threshold": 0.5, "too_complex": False},
                "legibility": {"score": 0.875, "threshold": 0.5, "below_threshold": False},
                "evaluation": {
                    "image_analysis": {
                        "classification": "chart",
                        "math_expressions": [],
                        "description": "A scientific image",
                    },
                    "evaluations": {
                        "materials_and_methods": {
                            "rating": methods,
                            "explanation": "Methods explanation.",
                            "supported_elements": [],
                            "limitations": [],
                            "suggested_improvements": [],
                        },
                        "results": {
                            "rating": findings,
                            "explanation": "Results explanation. " * 120 + "END OF DETAILS",
                            "supported_elements": [],
                            "limitations": [],
                            "suggested_improvements": [],
                        },
                    },
                },
            }

        await self.load_page([
            {"type": "start", "total": 2, "uploaded": 1, "extracted": 1,
             "estimate_word": "zero point seven"},
            {"type": "progress", "current": 1, "total": 2, "current_word": "one", "total_word": "two"},
            result(12, "extracted", "extracted.png", "weakly", "weakly"),
            {"type": "progress", "current": 2, "total": 2, "current_word": "two", "total_word": "two"},
            result(11, "uploaded", "uploaded.png", "weakly", "significantly"),
            {"type": "complete"},
        ])
        await self.page.locator('#chatlog button[data-sends="ok"]').wait_for(state="visible")

        self.assertEqual(await self.page.evaluate("request"), {
            "url": "/content/evaluate/11", "method": "POST", "body": "{}",
        })
        self.assertEqual(await self.page.locator("#graphic-evaluations h2").count(), 0)
        self.assertEqual(await self.page.locator(".evaluation-preview img").evaluate_all(
            "images => images.map(image => image.getAttribute('src'))"),
            ["/content/11/image", "/content/12/image"])
        self.assertEqual(await self.page.locator(".evaluation-metrics").first.text_content(),
                         "Classification: chartComplexity: 12.5%Legibility: 87.5%Suitable for the poster.")
        self.assertEqual(await self.page.locator(".evaluation-verdict").all_text_contents(), [
            "Suitable for the poster.", "Not suitable for the poster.",
        ])
        self.assertEqual(await self.page.locator(".graphic-classification").all_text_contents(), [
            "Classification: chart", "Classification: chart",
        ])
        self.assertEqual(await self.page.locator("#evaluation-status").text_content(),
                         "Graphic review complete: one suitable and one not suitable.")
        self.assertEqual(await self.page.locator("main #continue-poster").count(), 0)
        self.assertEqual(await self.page.evaluate("commands"), [])
        self.assertNotIn("graphic one of two.", await self.page.evaluate("messages.join(' ')"))
        self.assertIn("reviewing two graphics", await self.page.evaluate("messages.join(' ')"))
        self.assertIn("predicting zero point seven minutes", await self.page.evaluate("messages.join(' ')"))
        for width, height, chat_open in ((1280, 800, False), (375, 800, False), (375, 800, True),
                                         (375, 667, True)):
            with self.subTest(width=width, height=height, chat_open=chat_open):
                await self.page.set_viewport_size({"width": width, "height": height})
                await self.page.evaluate("""open => {
                    document.body.style.setProperty('--chat-window-transition', '0ms');
                    document.querySelector('#chatbot')?.remove();
                    if (open) {
                        const chatbot = document.createElement('div');
                        chatbot.id = 'chatbot';
                        document.body.append(chatbot);
                    }
                }""", chat_open)
                metrics = await self.page.locator(".evaluation-metrics").first.evaluate("""summary => {
                    const items = [...summary.children];
                    return {
                        tops: items.map(item => item.getBoundingClientRect().top),
                        widths: items.map(item => [item.clientWidth, item.scrollWidth]),
                        background: getComputedStyle(summary).backgroundColor,
                        overflow: getComputedStyle(summary).overflowX,
                    };
                }""")
                self.assertEqual(len(metrics["tops"]), 4)
                self.assertTrue(all(top == metrics["tops"][0] for top in metrics["tops"]))
                self.assertTrue(all(client == scroll for client, scroll in metrics["widths"]))
                self.assertEqual(metrics["background"], "rgb(228, 224, 246)")
                self.assertEqual(metrics["overflow"], "visible")
                if width == 375:
                    self.assertGreater(await self.page.locator("#graphic-evaluations").evaluate("""panel => {
                        panel.scrollLeft = panel.scrollWidth;
                        return panel.scrollLeft;
                    }"""), 0)
                self.assertGreater(await self.page.locator("#graphic-evaluations").evaluate("""panel => {
                    panel.scrollTop = panel.scrollHeight;
                    return panel.scrollTop;
                }"""), 0)
                self.assertTrue(await self.page.locator("#graphic-evaluations").evaluate("""panel => {
                    const last = panel.querySelector('.graphic-evaluation:last-child .evaluation-details section:last-child p');
                    return last.textContent.endsWith('END OF DETAILS')
                        && last.getBoundingClientRect().bottom <= panel.getBoundingClientRect().bottom;
                }"""))
                self.assertEqual(await self.page.locator(".evaluation-preview").first.evaluate(
                    "node => getComputedStyle(node).overflowY"), "visible")
                self.assertEqual(await self.page.locator(".evaluation-details").first.evaluate(
                    "node => getComputedStyle(node).overflowY"), "visible")
                self.assertEqual(await self.page.evaluate("""() => {
                    const root = document.scrollingElement;
                    return [root.scrollWidth - root.clientWidth, root.scrollHeight - root.clientHeight];
                }"""), [0, 0])
                self.assertGreater(await self.page.locator("#graphic-evaluations").evaluate(
                    "panel => panel.clientHeight"), 50)
                self.assertEqual(await self.page.locator("main").evaluate(
                    "main => [main.scrollWidth - main.clientWidth, main.scrollHeight - main.clientHeight]"), [0, 0])

        await self.page.set_viewport_size({"width": 1280, "height": 800})
        await self.page.evaluate("document.querySelector('#chatbot')?.remove()")
        middle = await self.page.locator("#graphic-evaluations").evaluate("""list => {
            const first = list.querySelector('.graphic-evaluation');
            const target = (first.offsetHeight - list.clientHeight) / 2;
            list.scrollTop = target;
            return {actual: list.scrollTop, target};
        }""")
        self.assertAlmostEqual(middle["actual"], middle["target"], delta=2)
        for edge in ("end", "start"):
            result = await self.page.locator("#graphic-evaluations").evaluate("""async (list, edge) => {
                const panels = list.querySelectorAll('.graphic-evaluation');
                const listTop = list.getBoundingClientRect().top + list.clientTop;
                const first = panels[0].getBoundingClientRect();
                const second = panels[1].getBoundingClientRect();
                const target = list.scrollTop + (edge === 'end'
                    ? first.bottom - listTop - list.clientHeight
                    : second.top - listTop);
                list.scrollTop = target + 10;
                await new Promise(resolve => setTimeout(resolve, 300));
                return {actual: list.scrollTop, target,
                    gap: second.top - first.bottom};
            }""", edge)
            self.assertGreaterEqual(result["gap"], -1)
            self.assertAlmostEqual(result["actual"], result["target"], delta=2)

    async def test_live_progress_countdown_and_results(self) -> None:
        await self.page.set_content(EVALUATION_MARKUP)
        await self.page.evaluate("""() => {
            document.body.classList.add('wikkit-page');
            document.body.dataset.page = 'content-evaluate';
        }""")
        await self.page.add_style_tag(path=str(ROOT / "static/css/main.css"))
        await self.page.add_style_tag(path=str(ROOT / "static/css/router.css"))
        await self.page.add_style_tag(path=str(ROOT / "static/css/pages/content-evaluate.css"))
        await self.page.clock.install()
        await self.page.evaluate("""() => {
            window.wikkit = {say: () => Promise.resolve(), requestResponse: () => new Promise(() => {})};
            const encoder = new TextEncoder();
            const stream = new ReadableStream({start(controller) {
                window.emit = event => controller.enqueue(encoder.encode(JSON.stringify(event) + "\\n"));
                window.finish = () => controller.close();
            }});
            window.fetch = async () => new Response(stream);
        }""")
        await self.page.add_script_tag(path=str(ROOT / "static/javascript/common.js"))
        await self.page.add_script_tag(path=str(ROOT / "static/javascript/pages/content-evaluate.js"))

        def result(sid: int) -> dict[str, object]:
            section = {
                "rating": "highly", "explanation": f"Details for {sid}.", "supported_elements": [],
                "limitations": [], "suggested_improvements": [],
            }
            return {
                "type": "result", "source": {"sid": sid, "category": "uploaded", "filename": f"{sid}.png"},
                "complexity": {"score": 0.1, "threshold": 0.5, "too_complex": False},
                "legibility": {"score": 0.9, "threshold": 0.5, "below_threshold": False},
                "evaluation": {
                    "image_analysis": {"classification": "chart", "description": f"Image {sid}"},
                    "evaluations": {"materials_and_methods": section, "results": section},
                },
            }

        async def emit(event: dict[str, object]) -> None:
            await self.page.evaluate("event => window.emit(event)", event)

        await emit({"type": "start", "total": 2, "estimate_word": "zero point seven"})
        await emit(result(99))
        await self.page.wait_for_function("document.querySelector('.evaluation-preview img')?.getAttribute('src') === '/content/99/image'")
        self.assertEqual(await self.page.locator("#evaluation-status").text_content(), "Preparing to evaluate 2 graphics.")
        self.assertEqual(await self.page.locator("#evaluation-progress-meter").evaluate("meter => meter.value"), 0)
        self.assertEqual(await self.page.locator("#evaluation-remaining").text_content(),
                         "(00:40 estimated remaining)")
        await self.page.clock.run_for(3000)
        self.assertEqual(await self.page.locator("#evaluation-remaining").text_content(),
                         "(00:37 estimated remaining)")
        await emit({"type": "progress", "current": 1, "total": 2, "current_word": "one", "total_word": "two"})
        await self.page.wait_for_function("document.querySelector('#evaluation-progress-meter').value === 1")
        self.assertEqual(await self.page.locator("#evaluation-progress-meter").evaluate(
            "meter => meter.value / meter.max"), 0.5)
        estimate = int((await self.page.locator("#evaluation-remaining").text_content()).split()[0][4:])
        self.assertIn(estimate, (3, 4))
        await emit(result(1))
        await self.page.wait_for_function(
            "document.querySelector('.evaluation-preview img')?.getAttribute('src') === '/content/1/image'")
        self.assertEqual(await self.page.locator("#evaluation-progress-meter").evaluate("meter => meter.value"), 1)
        self.assertEqual(await self.page.locator(".evaluation-preview img").first.get_attribute("src"), "/content/1/image")
        self.assertIn("Details for 1.", await self.page.locator(".evaluation-details").first.inner_text())

        self.assertEqual(await self.page.locator(".evaluation-panes").first.locator(":scope > *").count(), 2)

        await self.page.clock.run_for(1000)
        self.assertEqual(await self.page.locator("#evaluation-remaining").text_content(),
                         f"(00:{estimate - 1:02d} estimated remaining)")
        self.assertEqual(await self.page.locator("#evaluation-status").text_content(), "Preparing to evaluate 2 graphics.")
        await self.page.clock.run_for(2000)
        await emit({"type": "progress", "current": 2, "total": 2, "current_word": "two", "total_word": "two"})
        await self.page.wait_for_function("document.querySelector('#evaluation-progress-meter').value === 2")
        self.assertEqual(await self.page.locator("#evaluation-progress-meter").evaluate(
            "meter => meter.value / meter.max"), 1)
        await emit(result(2))
        await self.page.wait_for_function(
            "document.querySelector('.evaluation-preview img')?.getAttribute('src') === '/content/2/image'")
        self.assertEqual(await self.page.locator("#evaluation-progress-meter").evaluate("meter => meter.value"), 2)
        self.assertEqual(await self.page.locator("#evaluation-remaining").text_content(),
                         "(00:00 estimated remaining)")
        self.assertEqual(await self.page.locator(".evaluation-preview img").evaluate_all(
            "images => images.map(image => image.getAttribute('src'))"),
            ["/content/2/image", "/content/1/image", "/content/99/image"])
        self.assertIn("Details for 2.", await self.page.locator(".evaluation-details").nth(0).inner_text())
        self.assertIn("Details for 1.", await self.page.locator(".evaluation-details").nth(1).inner_text())
        await emit(result(1))
        await self.page.wait_for_function(
            "document.querySelector('.evaluation-preview img')?.getAttribute('src') === '/content/1/image'")
        self.assertEqual(await self.page.locator(".graphic-evaluation").count(), 3)
        self.assertEqual(await self.page.locator("#evaluation-progress-meter").evaluate("meter => meter.value"), 2)
        await emit({"type": "complete"})
        await self.page.evaluate("window.finish()")
        await self.page.wait_for_function(
            "document.querySelector('#evaluation-status').textContent.startsWith('Graphic review complete:')"
        )

    async def test_countdown_has_stable_meter_width_across_time_changes(self) -> None:
        await self.page.set_content(EVALUATION_MARKUP)
        await self.page.evaluate("""() => {
            document.body.dataset.page = 'content-evaluate';
            window.wikkit = {say: () => Promise.resolve()};
            const encoder = new TextEncoder();
            const stream = new ReadableStream({start(controller) {
                window.emit = event => controller.enqueue(encoder.encode(JSON.stringify(event) + "\\n"));
            }});
            window.fetch = async () => new Response(stream);
        }""")
        for css in ("main.css", "router.css", "pages/content-evaluate.css"):
            await self.page.add_style_tag(path=str(ROOT / "static/css" / css))
        await self.page.clock.install()
        await self.page.add_script_tag(path=str(ROOT / "static/javascript/common.js"))
        await self.page.add_script_tag(path=str(ROOT / "static/javascript/pages/content-evaluate.js"))

        async def start(total: int, expected: str) -> None:
            await self.page.evaluate("total => emit({type: 'start', total, estimate_word: 'one'})", total)
            await self.page.wait_for_function(
                "expected => document.querySelector('#evaluation-remaining').textContent === expected",
                arg=expected, timeout=3000,
            )

        async def bounds() -> list[float]:
            return await self.page.locator("#evaluation-progress-meter").evaluate(
                "meter => [meter.getBoundingClientRect().x, meter.getBoundingClientRect().width]"
            )

        for width, chat_open in ((1280, False), (375, False), (375, True)):
            with self.subTest(width=width, chat_open=chat_open):
                await self.page.set_viewport_size({"width": width, "height": 800})
                await self.page.evaluate("""open => {
                    document.body.style.setProperty('--chat-window-transition', '0ms');
                    document.querySelector('#chatbot')?.remove();
                    if (open) document.body.insertAdjacentHTML('beforeend', '<div id="chatbot"></div>');
                }""", chat_open)
                await start(300, "(100:00 estimated remaining)")
                initial = await bounds()
                self.assertGreater(initial[1], 0)
                self.assertTrue(await self.page.locator("#evaluation-remaining").evaluate(
                    "timer => timer.scrollWidth <= timer.clientWidth"
                ))
                await self.page.clock.run_for(1000)
                self.assertEqual(await self.page.locator("#evaluation-remaining").text_content(),
                                 "(99:59 estimated remaining)")
                self.assertEqual(await bounds(), initial)
                await start(3, "(01:00 estimated remaining)")
                self.assertEqual(await bounds(), initial)
                await self.page.clock.run_for(1000)
                self.assertEqual(await self.page.locator("#evaluation-remaining").text_content(),
                                 "(00:59 estimated remaining)")
                self.assertEqual(await bounds(), initial)
                await start(1, "(00:20 estimated remaining)")
                await self.page.clock.run_for(11000)
                self.assertEqual(await self.page.locator("#evaluation-remaining").text_content(),
                                 "(00:09 estimated remaining)")
                self.assertEqual(await bounds(), initial)
                await self.page.clock.run_for(11000)
                self.assertEqual(await self.page.locator("#evaluation-remaining").text_content(),
                                 "(00:00 estimated remaining)")
                self.assertEqual(await bounds(), initial)

    async def test_complexity_overrides_relevance_and_explains_verdict(self) -> None:
        section = {
            "rating": "highly", "explanation": "", "supported_elements": [],
            "limitations": [], "suggested_improvements": [],
        }
        await self.load_page([
            {"type": "start", "total": 1, "uploaded": 1, "extracted": 0,
             "estimate_word": "zero point three"},
            {
                "type": "result",
                "source": {"sid": 1, "category": "uploaded", "filename": "detailed.png"},
                "complexity": {"score": 0.2, "threshold": 0.1, "too_complex": True},
                "evaluation": {
                    "image_analysis": {
                        "classification": "image", "math_expressions": [], "description": "Detailed image",
                    },
                    "evaluations": {"materials_and_methods": section, "results": section},
                },
            },
            {"type": "complete"},
        ])
        await self.page.locator('#chatlog button[data-sends="ok"]').wait_for(state="visible")
        self.assertEqual(await self.page.locator(".evaluation-verdict").text_content(),
                         "Not suitable for the poster.")
        self.assertIn(
            "Complexity score (20.0%) exceeds the poster threshold (10.0%)",
            await self.page.locator(".graphic-evaluation").inner_text(),
        )
        self.assertEqual(await self.page.locator("#evaluation-status").text_content(),
                         "Graphic review complete: zero suitable and one not suitable.")

    async def test_legibility_below_threshold_overrides_relevance_and_explains_verdict(self) -> None:
        section = {
            "rating": "highly", "explanation": "", "supported_elements": [],
            "limitations": [], "suggested_improvements": [],
        }
        await self.load_page([
            {"type": "start", "total": 1, "uploaded": 1, "extracted": 0,
             "estimate_word": "zero point three"},
            {
                "type": "result",
                "source": {"sid": 1, "category": "uploaded", "filename": "illegible.png"},
                "complexity": {"score": 0.1, "threshold": 0.5, "too_complex": False},
                "legibility": {"score": 0.8, "threshold": 0.95, "below_threshold": True},
                "evaluation": {
                    "image_analysis": {
                        "classification": "image", "math_expressions": [], "description": "Detailed image",
                    },
                    "evaluations": {"materials_and_methods": section, "results": section},
                },
            },
            {"type": "complete"},
        ])
        await self.page.locator('#chatlog button[data-sends="ok"]').wait_for(state="visible")
        self.assertEqual(await self.page.locator(".evaluation-verdict").text_content(),
                         "Not suitable for the poster.")
        self.assertIn(
            "Legibility score (80.0%) is below the poster threshold (95.0%)",
            await self.page.locator(".graphic-evaluation").inner_text(),
        )
        self.assertEqual(await self.page.locator("#evaluation-status").text_content(),
                         "Graphic review complete: zero suitable and one not suitable.")

    async def test_threshold_failure_is_reported_without_evaluation_details(self) -> None:
        await self.load_page([
            {"type": "start", "total": 0, "uploaded": 0, "extracted": 0,
             "estimate_word": "zero"},
            {
                "type": "result",
                "source": {"sid": 1, "category": "uploaded", "filename": "too-complex.png"},
                "complexity": {"score": 0.2, "threshold": 0.1, "too_complex": True},
                "legibility": {"score": 1.0, "threshold": 0.95, "below_threshold": False},
                "evaluation": None,
            },
            {"type": "complete"},
        ])
        card = self.page.locator(".graphic-evaluation")
        self.assertEqual(await card.locator(".evaluation-verdict").text_content(),
                         "Not suitable for the poster.")
        self.assertEqual(await card.locator(".graphic-classification").text_content(),
                         "Classification: not evaluated")
        self.assertIn("Not evaluated because this image did not meet", await card.inner_text())
        self.assertEqual(await card.locator("section").count(), 0)
        self.assertEqual(await card.locator("img").get_attribute("alt"), "too-complex.png")
        self.assertNotIn("predicting", await self.page.evaluate("messages.join(' ')"))

    async def test_math_expressions_are_rendered_as_latex(self) -> None:
        await self.page.set_content(EVALUATION_MARKUP)
        await self.page.evaluate("""() => {
            window.mathJaxSource = {typeset() {}};
            window.wikkit = {say: () => Promise.resolve(), execute: () => {}};
            const evaluation = {
                image_analysis: {
                    classification: "math expression",
                    math_expressions: ["E=mc^2", "\\\\frac{1}{2}"],
                    description: "Two equations.",
                },
                evaluations: {
                    materials_and_methods: {
                        rating: "weakly", explanation: "", supported_elements: [],
                        limitations: [], suggested_improvements: [],
                    },
                    results: {
                        rating: "weakly", explanation: "", supported_elements: [],
                        limitations: [], suggested_improvements: [],
                    },
                },
            };
            const events = [
                {type: "result", source: {sid: 1, category: "uploaded", filename: "equations.png"}, evaluation},
                {type: "complete"},
            ];
            window.fetch = async () => new Response(
                events.map(event => JSON.stringify(event)).join("\\n") + "\\n",
                {status: 200, headers: {"Content-Type": "application/x-ndjson"}},
            );
        }""")
        await self.page.add_script_tag(path=str(ROOT / "static/javascript/common.js"))
        await self.page.add_script_tag(path=str(ROOT / "static/javascript/pages/content-evaluate.js"))
        await self.page.wait_for_function(
            "() => document.querySelectorAll('.graphic-math').length === 2",
        )
        self.assertEqual(await self.page.locator(".graphic-math").all_text_contents(), [
            r"\[E=mc^2\]", r"\[\frac{1}{2}\]",
        ])

    async def test_tables_are_rendered_with_the_parent_font(self) -> None:
        await self.load_page([
            {
                "type": "result",
                "source": {
                    "sid": 1, "category": "uploaded", "filename": "data.png",
                    "type": "tables",
                    "table_html": "<table><tr><th>Group</th><th>Count</th></tr>"
                                  "<tr><td>Control</td><td>12</td></tr></table>",
                },
                "evaluation": {
                    "image_analysis": {
                        "classification": "table", "math_expressions": [],
                        "description": "A data table.",
                    },
                    "evaluations": {
                        "materials_and_methods": {
                            "rating": "weakly", "explanation": "", "supported_elements": [],
                            "limitations": [], "suggested_improvements": [],
                        },
                        "results": {
                            "rating": "highly", "explanation": "Detailed results. " * 200, "supported_elements": [],
                            "limitations": [], "suggested_improvements": [],
                        },
                    },
                },
            },
            {"type": "complete"},
        ])
        self.assertEqual(await self.page.locator(".graphic-table th").all_text_contents(),
                         ["Group", "Count"])
        self.assertEqual(await self.page.locator(".graphic-table td").all_text_contents(),
                         ["Control", "12"])
        self.assertEqual(await self.page.locator(".graphic-evaluation img").count(), 0)
        self.assertEqual(await self.page.locator(".graphic-table table").evaluate("""table =>
            getComputedStyle(table).font
        """), await self.page.locator(".graphic-evaluation").evaluate("""parent =>
            getComputedStyle(parent).font
        """))
        sizes = await self.page.locator(".evaluation-panes").evaluate("""panes => {
            const preview = panes.querySelector('.evaluation-preview');
            const details = panes.querySelector('.evaluation-details');
            const table = preview.querySelector('table');
            const padding = parseFloat(getComputedStyle(preview).paddingTop)
                + parseFloat(getComputedStyle(preview).paddingBottom);
            return {preview: preview.offsetHeight, table: table.offsetHeight,
                details: details.offsetHeight, padding};
        }""")
        self.assertAlmostEqual(sizes["preview"], sizes["table"] + sizes["padding"], delta=1)
        self.assertGreater(sizes["details"], sizes["preview"])
        await self.page.locator(".graphic-table table").evaluate(
            "(table, height) => table.style.height = `${height}px`", sizes["details"] + 200)
        self.assertEqual(await self.page.locator(".evaluation-details").evaluate(
            "details => details.offsetHeight"), sizes["details"])

        await self.page.locator(".evaluation-preview").evaluate("""async preview => {
            const image = new Image();
            image.src = 'data:image/svg+xml,<svg xmlns="http://www.w3.org/2000/svg" width="400" height="200"></svg>';
            await image.decode();
            preview.replaceChildren(image);
        }""")
        image_sizes = await self.page.locator(".evaluation-preview").evaluate("""preview => {
            const image = preview.querySelector('img');
            return {preview: preview.offsetHeight, width: image.offsetWidth, height: image.offsetHeight};
        }""")
        self.assertAlmostEqual(image_sizes["height"], image_sizes["width"] / 2, delta=1)
        self.assertAlmostEqual(image_sizes["preview"], image_sizes["height"] + sizes["padding"], delta=1)
        self.assertEqual(await self.page.locator(".evaluation-details").evaluate(
            "details => details.offsetHeight"), sizes["details"])
        short_sizes = await self.page.locator(".evaluation-panes").evaluate("""panes => {
            const preview = panes.querySelector('.evaluation-preview');
            const details = panes.querySelector('.evaluation-details');
            preview.innerHTML = '<table><tr><td>Short table</td></tr></table>';
            details.innerHTML = '<div>Brief details.</div>';
            return {
                preview: preview.offsetHeight, table: preview.firstElementChild.offsetHeight,
                details: details.offsetHeight, content: details.firstElementChild.offsetHeight,
            };
        }""")
        self.assertAlmostEqual(short_sizes["preview"], short_sizes["table"] + sizes["padding"], delta=1)
        self.assertAlmostEqual(short_sizes["details"], short_sizes["content"] + sizes["padding"], delta=1)

    async def test_already_evaluated_graphics_offer_optimization(self) -> None:
        await self.load_page([
            {"type": "start", "total": 0, "uploaded": 0, "extracted": 0},
            {"type": "already-evaluated"},
        ])
        await self.page.locator('#chatlog button[data-sends="ok"]').wait_for(state="visible")
        self.assertEqual(await self.page.evaluate("commands"), [])
        self.assertTrue(await self.page.locator("#retry-evaluation").is_hidden())
        self.assertIn('data-sends="ok">Continue</button>', await self.page.evaluate("messages.join(' ')"))

    async def test_no_graphics_offers_optimization(self) -> None:
        await self.load_page([{"type": "start", "total": 0, "uploaded": 0, "extracted": 0},
                              {"type": "empty"}])
        await self.page.locator('#chatlog button[data-sends="ok"]').wait_for(state="visible")
        self.assertIn("I didn&rsquo;t find any graphics", await self.page.evaluate("messages.join(' ')"))
        self.assertNotIn("Imagio", await self.page.evaluate("messages.join(' ')"))
        self.assertEqual(await self.page.evaluate("commands"), [])
        await self.page.evaluate("answerWikkit()")
        await self.page.wait_for_function("commands.length === 1")
        self.assertEqual(await self.page.evaluate("commands"), [
            {"does": "redirect", "payload": "/content/optimize"},
        ])

    async def test_interrupted_stream_automatically_resumes(self) -> None:
        await self.load_page([{"type": "start", "total": 0, "uploaded": 0, "extracted": 0}])
        await self.page.evaluate("""() => {
            window.fetch = async () => new Response(
                JSON.stringify({type: 'already-evaluated'}) + '\\n',
            );
        }""")
        await self.page.locator('#chatlog button[data-sends="ok"]').wait_for(state="visible")
        self.assertEqual(await self.page.evaluate("commands"), [])
        self.assertTrue(await self.page.locator("#retry-evaluation").is_hidden())

    async def test_repeated_interruptions_offer_friendly_manual_retry(self) -> None:
        await self.load_page([{"type": "start", "total": 1, "uploaded": 1, "extracted": 0,
                               "estimate_word": "zero point three"}])
        await self.page.locator("#retry-evaluation").wait_for(state="visible")
        self.assertEqual(await self.page.evaluate("requestCount"), 3)
        message = await self.page.locator("#evaluation-status").text_content()
        self.assertIn("Please try again; completed evaluations have been saved.", message)
        self.assertNotIn("stream", message)
        self.assertEqual(await self.page.locator("#evaluation-remaining").text_content(), "(estimate paused)")
        self.assertEqual(await self.page.locator('#chatlog button[data-sends="ok"]').count(), 0)
        self.assertEqual(await self.page.evaluate("commands"), [])
        await self.page.evaluate("""() => {
            window.fetch = async () => new Response(
                JSON.stringify({type: 'already-evaluated'}) + '\\n',
            );
        }""")
        await self.page.locator("#retry-evaluation").click()
        await self.page.locator('#chatlog button[data-sends="ok"]').wait_for(state="visible")
        self.assertTrue(await self.page.locator("#retry-evaluation").is_hidden())

    async def test_completion_waits_for_wikkit_response_before_continuing(self) -> None:
        await self.load_page([{"type": "complete"}])
        await self.page.wait_for_function("typeof window.answerWikkit === 'function'")
        self.assertTrue(await self.page.locator("#retry-evaluation").is_hidden())
        self.assertEqual(await self.page.locator("main #continue-poster").count(), 0)
        self.assertEqual(await self.page.evaluate("commands"), [])
        self.assertIn('<button class="navigation-button" data-sends="ok">Continue</button>',
                      await self.page.evaluate("messages.join(' ')"))
        await self.page.evaluate("window.answerWikkit('ok')")
        await self.page.wait_for_function("commands.length === 1")
        self.assertEqual(await self.page.evaluate("commands"), [
            {"does": "redirect", "payload": "/content/optimize"},
        ])

    async def test_wikkit_continues_to_poster_when_optimization_is_disabled(self) -> None:
        await self.load_page([{"type": "complete"}], poster=True)
        button = self.page.locator('#chatlog button[data-sends="ok"]')
        await button.wait_for(state="visible")
        self.assertEqual(await button.text_content(), "Continue")
        self.assertEqual(await self.page.locator("main button").count(), 1)
        await self.page.evaluate("window.answerWikkit('ok')")
        await self.page.wait_for_function("commands.length === 1")
        self.assertEqual(await self.page.evaluate("commands"), [
            {"does": "redirect", "payload": "/layout/edit"},
        ])

    async def test_wikkit_continues_with_template_origin(self) -> None:
        await self.page.route("https://evaluate.test/**", lambda route: route.fulfill(body=""))
        await self.page.goto("https://evaluate.test/content/evaluate?from=template")
        await self.load_page([{"type": "already-evaluated"}])
        await self.page.locator('#chatlog button[data-sends="ok"]').wait_for(state="visible")
        await self.page.evaluate("window.answerWikkit('ok')")
        await self.page.wait_for_function("commands.length === 1")
        self.assertEqual(await self.page.evaluate("commands"), [
            {"does": "redirect", "payload": "/content/optimize?from=template"},
        ])

    async def test_processing_error_shows_retry_but_not_continue(self) -> None:
        await self.load_page([{"type": "error", "detail": "A graphic could not be evaluated."}])
        await self.page.locator("#retry-evaluation").wait_for(state="visible")
        self.assertEqual(await self.page.locator('#chatlog button[data-sends="ok"]').count(), 0)
        self.assertEqual(await self.page.evaluate("commands"), [])

    async def test_real_wikkit_button_waits_for_success_and_continues(self) -> None:
        await self.page.route("https://evaluate.test/**", lambda route: route.fulfill(body="Poster"))
        await self.page.goto("https://evaluate.test/")
        await self.page.set_content(EVALUATION_MARKUP.replace("/content/optimize", "/layout/edit"))
        await self.page.evaluate("""() => {
            document.body.className = "wikkit-page";
            document.body.dataset.wikkitOffline = "true";
            document.body.dataset.page = "content-evaluate";
        }""")
        for css in ("main.css", "router.css", "pages/content-evaluate.css"):
            await self.page.add_style_tag(path=str(ROOT / "static/css" / css))
        await self.page.add_script_tag(path=str(ROOT / "static/javascript/wikkit.js"))
        await self.page.evaluate("""async () => {
            window.wikkit = connect(() => {});
            await window.wikkit.execute({does: "configure", payload: {
                CHAT_WORD_INTERVAL: 0, CHAT_WORD_DEVIATION: 0,
            }});
            window.fetch = () => new Promise(resolve => {
                window.finishEvaluation = () => resolve(new Response('{"type":"complete"}\\n'));
            });
        }""")
        await self.page.add_script_tag(path=str(ROOT / "static/javascript/common.js"))
        await self.page.add_script_tag(path=str(ROOT / "static/javascript/pages/content-evaluate.js"))
        self.assertTrue(await self.page.locator("#retry-evaluation").is_hidden())
        self.assertEqual(await self.page.locator('#chatlog button[data-sends="ok"]').count(), 0)
        await self.page.evaluate("window.finishEvaluation()")
        await self.page.locator('#chatlog button[data-sends="ok"]').wait_for(state="visible")
        button = self.page.locator('#chatlog button[data-sends="ok"]')
        await button.wait_for(state="visible")
        self.assertEqual(await button.text_content(), "Continue")
        self.assertEqual(self.page.url, "https://evaluate.test/")
        await button.click()
        await self.page.wait_for_url("https://evaluate.test/layout/edit")


class PosterFlowBrowserTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        test_content.ContentRouteTests.setUp(self)

    async def test_wizard_graphics_fit_visible_page_area(self) -> None:
        self.client.app.include_router(layout.router)
        self.client.app.include_router(conference_routes.router)
        self.posters.conference_details.return_value = ("", {})

        @self.client.app.middleware("http")
        async def select_poster(request, call_next):
            request.state.poster_id = 11
            return await call_next(request)

        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            self.addAsyncCleanup(browser.close)
            page = await browser.new_page(java_script_enabled=False)
            page.set_default_timeout(5000)
            page.set_default_navigation_timeout(5000)

            async def serve(route):
                url = urlsplit(route.request.url)
                if url.netloc != "testserver":
                    await route.abort()
                    return
                response = self.client.get(route.request.url)
                await route.fulfill(status=response.status_code, body=response.content,
                                    content_type=response.headers.get("content-type", "text/plain"))

            await page.route("**/*", serve)
            pages = (
                ("/content/extract", "extract", True),
                ("/content/elucidate", "elucidate", True),
                ("/content/evaluate", "evaluate", True),
                ("/conferences/query", "conference", False),
                ("/layout/dimensions", "dimensions", False),
                ("/layout/template", "template", False),
            )
            for width, chat_open in ((1280, False), (375, True)):
                await page.set_viewport_size({"width": width, "height": 800})
                for path, graphic, banner in pages:
                    with self.subTest(path=path, width=width):
                        await page.goto(f"http://testserver{path}")
                        if chat_open:
                            await page.evaluate("""() => {
                                document.body.style.setProperty('--chat-window-transition', '0ms');
                                const chat = document.createElement('div');
                                chat.id = 'chatbot';
                                document.body.append(chat);
                            }""")
                        image = page.locator(f'img[src="/static/graphics/wizard-{graphic}.svg"]')
                        await image.wait_for(state="visible")
                        geometry = await image.evaluate("""image => {
                            const rect = image.getBoundingClientRect();
                            const main = document.querySelector('main').getBoundingClientRect();
                            const menu = document.querySelector('.basic-menu').getBoundingClientRect();
                            const heading = document.querySelector('main h1').getBoundingClientRect();
                            return {left: rect.left, right: rect.right, top: rect.top,
                                    width: rect.width, height: rect.height, loaded: image.naturalWidth,
                                    mainLeft: main.left, mainRight: main.right, menuBottom: menu.bottom,
                                    headingTop: heading.top};
                        }""")
                        self.assertGreater(geometry["loaded"], 0)
                        self.assertGreater(geometry["width"], 0)
                        self.assertGreater(geometry["height"], 0)
                        self.assertGreaterEqual(geometry["top"], geometry["menuBottom"] - 1)
                        self.assertLessEqual(geometry["right"], geometry["mainRight"])
                        if banner:
                            self.assertAlmostEqual(
                                (geometry["left"] + geometry["right"]) / 2,
                                (geometry["mainLeft"] + geometry["mainRight"]) / 2, delta=1,
                            )
                            self.assertLess(geometry["top"], geometry["headingTop"])
                        else:
                            self.assertLess(geometry["left"], geometry["mainLeft"] + 30)
                        if path == "/content/evaluate":
                            await page.evaluate("""() => {
                                document.querySelector('#graphic-evaluations').hidden = false;
                                document.querySelector('#graphic-evaluations').textContent = 'Evaluation result';
                            }""")
                            results = await page.locator("#graphic-evaluations").bounding_box()
                            self.assertGreater(results["height"], 0)
                            self.assertEqual(await page.locator("main #continue-poster").count(), 0)

    async def test_template_flow_continues_from_evaluation_to_the_editor(self) -> None:
        self.client.app.include_router(layout.router)
        self.posters.set_dimensions.return_value = True
        self.sources.list_sources.return_value = [test_content.ITEM]
        requests = []
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            self.addAsyncCleanup(browser.close)
            page = await browser.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))

            async def serve(route):
                url = urlsplit(route.request.url)
                if url.netloc != "testserver":
                    await route.abort()
                    return
                requests.append(url.path + ("?" + url.query if url.query else ""))
                if url.path == "/static/javascript/wikkit.js":
                    await route.fulfill(content_type="text/javascript", body="""
                        const commands = {};
                        window.registerWikkitCommands = ({commands: registered}) => Object.assign(commands, registered);
                        window.connect = () => {
                            let answer;
                            return {
                            say: async html => {
                                let log = document.getElementById('chatlog');
                                if (!log) {
                                    log = document.createElement('div');
                                    log.id = 'chatlog';
                                    document.body.append(log);
                                }
                                const message = document.createElement('div');
                                message.innerHTML = html;
                                log.append(message);
                                for (const button of message.querySelectorAll('[data-does]')) {
                                    button.addEventListener('click', () => commands[button.dataset.does].does());
                                }
                                for (const button of message.querySelectorAll('[data-sends]')) {
                                    button.addEventListener('click', () => answer(button.dataset.sends));
                                }
                            },
                            execute: async command => {
                                if (command.does === 'redirect') location.assign(command.payload);
                            },
                            requestResponse: () => new Promise(resolve => { answer = resolve; }),
                            };
                        };
                    """)
                elif route.request.method == "POST" and url.path == "/layout/template":
                    response = self.client.post(url.path, json=route.request.post_data_json)
                    await route.fulfill(status=response.status_code, json=response.json())
                elif route.request.method == "POST" and url.path in (
                    "/content/finished", "/content/extracted", "/content/elucidate",
                ):
                    target = {
                        "/content/finished": "/content/extract",
                        "/content/extracted": "/content/elucidate",
                        "/content/elucidate": "/content/evaluate",
                    }[url.path]
                    await route.fulfill(json={"ok": True, "redirect": target})
                elif route.request.method == "POST" and url.path == "/content/evaluate/11":
                    await route.fulfill(
                        content_type="application/x-ndjson",
                        body='{"type":"already-evaluated"}\n',
                    )
                elif route.request.method == "POST" and url.path == "/content/optimize/11":
                    await route.fulfill(
                        content_type="application/x-ndjson",
                        body='{"type":"complete","feasible":true,"saved":true,"violations":{},'
                             '"evaluations":12,"termination":"step_limit"}\n',
                    )
                elif url.path == "/layout/edit":
                    await route.fulfill(body="Poster editor")
                else:
                    response = self.client.get(route.request.url)
                    await route.fulfill(
                        status=response.status_code, body=response.content,
                        content_type=response.headers.get("content-type", "text/plain"),
                    )

            await page.route("**/*", serve)
            for flag, optimizes in (("true", True), ("FaLsE", False)):
                with self.subTest(flag=flag), patch.dict(os.environ, {"ENABLE_POLO": flag}):
                    requests.clear()
                    await page.goto("http://testserver/layout/template?from=dimensions")
                    await page.locator('[data-template="central"]').click()
                    await page.locator("#chatlog #template-selection-continue").click()
                    await page.wait_for_url("**/content/upload?from=template")
                    await page.locator('#chatlog button[data-does="finished-uploading"]').click()
                    await page.wait_for_url("**/content/evaluate?from=template")
                    self.assertIn("/content/extract?from=template", requests)
                    self.assertIn("/content/elucidate?from=template", requests)
                    await page.locator('#chatlog button[data-sends="ok"]').click()
                    if optimizes:
                        await page.wait_for_url("**/content/optimize?from=template")
                        await page.locator("#continue-poster").click()
                    await page.wait_for_url("**/layout/edit?from=template")
                    self.assertEqual(
                        any(path.startswith("/content/optimize") for path in requests), optimizes,
                    )
            self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
