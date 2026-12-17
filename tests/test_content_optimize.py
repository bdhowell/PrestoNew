import unittest
from pathlib import Path

from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parent.parent
MARKUP = (ROOT / "templates/content/optimize.html").read_text().split(
    "{% block content %}", 1,
)[1].split("{% endblock %}", 1)[0].replace('{{ {"pid": pid} | tojson }}', '{"pid":11}')


class PosterOptimizationPageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        playwright = await async_playwright().start()
        self.addAsyncCleanup(playwright.stop)
        browser = await playwright.chromium.launch()
        self.addAsyncCleanup(browser.close)
        self.page = await browser.new_page()

    async def load_page(self, events: list[dict], *, keep_open: bool = False) -> None:
        await self.page.set_content(f"<main>{MARKUP}</main>")
        await self.page.evaluate("""() => {
            document.body.className = 'wikkit-page';
            document.body.dataset.page = 'content-optimize';
            document.body.dataset.userName = 'Alex <Morgan>';
        }""")
        for css in ("main.css", "router.css", "pages/content-evaluate.css", "pages/content-optimize.css"):
            await self.page.add_style_tag(path=str(ROOT / "static/css" / css))
        await self.page.evaluate("""({events, keepOpen}) => {
            window.messages = [];
            window.optimizationEvents = events;
            window.requests = [];
            window.wikkit = {say: async message => { messages.push(message); }};
            window.fetch = async (url, options) => {
                requests.push({url, method: options.method, body: options.body});
                return new Response(new ReadableStream({
                    start(controller) {
                        window.sendOptimizationEvent = event => controller.enqueue(
                            new TextEncoder().encode(JSON.stringify(event) + '\\n'));
                        for (const event of optimizationEvents) sendOptimizationEvent(event);
                        window.finishOptimizationStream = () => controller.close();
                        if (!keepOpen) controller.close();
                    },
                }));
            };
        }""", {"events": events, "keepOpen": keep_open})
        await self.page.add_script_tag(path=str(ROOT / "static/javascript/common.js"))
        await self.page.add_script_tag(path=str(ROOT / "static/javascript/pages/content-optimize.js"))

    async def test_real_progress_shows_current_and_remaining_steps_and_moved_spell(self) -> None:
        await self.load_page([
            {"type": "progress", "stage": "preview"},
            {"type": "progress", "stage": "graphics"},
            {"type": "progress", "stage": "legibility"},
            {"type": "progress", "stage": "search"},
        ], keep_open=True)
        await self.page.wait_for_function(
            "document.querySelector('[data-stage=search]').getAttribute('aria-current') === 'step'",
        )
        self.assertIn("Compare layouts", await self.page.locator("#optimization-status").inner_text())
        self.assertIn("Validate and save", await self.page.locator("#optimization-remaining").inner_text())
        self.assertNotIn("Select and place", await self.page.locator("#optimization-remaining").inner_text())
        self.assertTrue(await self.page.locator("#continue-review").is_hidden())
        message = await self.page.evaluate("messages[0]")
        self.assertIn("Alex &lt;Morgan&gt;", message)
        self.assertIn("major spell: <strong>Imagio Ipsum altiore</strong>", message)
        self.assertIn("effective and engaging", message)
        self.assertIn("several minutes, so please be patient", message)
        self.assertIn("don&rsquo;t close the browser window", message)
        self.assertNotIn("Imagio cantio perspicuitas", message)
        await self.page.evaluate("""() => {
            sendOptimizationEvent({type: 'progress', stage: 'save'});
            sendOptimizationEvent({type: 'complete', feasible: true, saved: true,
                violations: {}, evaluations: 42, termination: 'step_limit'});
            finishOptimizationStream();
        }""")
        await self.page.locator("#continue-review").wait_for(state="visible")
        self.assertTrue(await self.page.locator("#retry-optimization").is_hidden())
        self.assertIn("A feasible layout was saved", await self.page.locator("#optimization-outcome").inner_text())

    async def test_infeasible_result_explains_constraints_and_offers_retry_and_editing(self) -> None:
        await self.page.route("https://optimize.test/**", lambda route: route.fulfill(body="Review"))
        await self.page.goto("https://optimize.test/content/optimize?from=template")
        await self.load_page([{
            "type": "complete", "feasible": False, "saved": False,
            "violations": {"section/results/empty_space": .2, "section/methods/overflow_y": .1},
            "evaluations": 350, "termination": "evaluation_limit",
        }])
        await self.page.locator("#retry-optimization").wait_for(state="visible")
        text = await self.page.locator("#optimization-details").inner_text()
        self.assertIn("No optimized layout was saved", text)
        self.assertIn("results: Section occupancy is below", text)
        self.assertIn("methods: Content extends beyond", text)
        self.assertIn("350 layouts evaluated", text)
        self.assertIn("layout-evaluation budget was reached", text)
        for width in (1280, 390, 320):
            with self.subTest(width=width):
                await self.page.set_viewport_size({"width": width, "height": 800})
                await self.page.evaluate("""() => {
                    if (!document.querySelector('#chatbot')) {
                        const chatbot = document.createElement('div');
                        chatbot.id = 'chatbot';
                        document.body.append(chatbot);
                    }
                    document.body.style.setProperty('--chat-window-transition', '0ms');
                }""")
                boxes = await self.page.locator(".evaluation-actions").evaluate("""actions => {
                    const row = actions.getBoundingClientRect();
                    const [left, right] = [...actions.children].map(button => button.getBoundingClientRect());
                    return {
                        leftY: left.y + left.height / 2, rightY: right.y + right.height / 2,
                        leftWidth: left.width, rightWidth: right.width,
                        leftOffset: row.x + row.width / 2 - (left.x + left.width / 2),
                        rightOffset: right.x + right.width / 2 - (row.x + row.width / 2),
                        gap: right.left - left.right,
                        fits: left.left >= row.left && right.right <= row.right,
                    };
                }""")
                self.assertAlmostEqual(boxes["leftY"], boxes["rightY"], delta=1)
                self.assertAlmostEqual(boxes["leftWidth"], boxes["rightWidth"], delta=1)
                self.assertAlmostEqual(boxes["leftOffset"], boxes["rightOffset"], delta=1)
                self.assertGreaterEqual(boxes["gap"], 24)
                self.assertTrue(boxes["fits"])
        await self.page.locator("#continue-review").click()
        await self.page.wait_for_url("https://optimize.test/content/review?from=template")

    async def test_error_details_are_safe_and_retry_clears_previous_outcome(self) -> None:
        await self.load_page([
            {"type": "progress", "stage": "legibility"},
            {"type": "error", "stage": "legibility", "reason": "Graphic <script>bad()</script> is illegible."},
        ])
        await self.page.locator("#retry-optimization").wait_for(state="visible")
        self.assertIn("Graphic <script>bad()</script> is illegible",
                      await self.page.locator("#optimization-reasons").inner_text())
        self.assertEqual(await self.page.locator("#optimization-reasons script").count(), 0)
        self.assertIn("Check graphic legibility", await self.page.locator("#optimization-reasons").inner_text())
        await self.page.evaluate("""() => {
            optimizationEvents = [{type: 'complete', feasible: true, saved: true,
                violations: {}, evaluations: 12, termination: 'step_limit'}];
        }""")
        await self.page.locator("#retry-optimization").click()
        await self.page.wait_for_function("document.querySelector('#optimization-outcome').textContent.startsWith('A feasible')");
        self.assertNotIn("illegible", await self.page.locator("#optimization-reasons").inner_text())
        self.assertEqual(await self.page.evaluate("requests.length"), 2)

    async def test_interrupted_optimization_offers_editing_without_automatic_rerun(self) -> None:
        await self.load_page([{"type": "progress", "stage": "search"}])
        await self.page.locator("#retry-optimization").wait_for(state="visible")
        self.assertTrue(await self.page.locator("#continue-review").is_visible())
        self.assertIn("No result was confirmed", await self.page.locator("#optimization-details").inner_text())
        self.assertEqual(await self.page.evaluate("requests.length"), 1)
