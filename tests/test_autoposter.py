import json
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from fastapi import HTTPException
from lxml import html as dom
from playwright.async_api import async_playwright

import autoposter
import layout
import magic
import posters
from POLO.poster_native_optimizer import NativeSettings
from POLO.poster_optimizer import Options
from POLO.poster_template_optimizer import SizeRange
from tests.test_layout import DRAFT


class LayoutAnalysisTests(unittest.IsolatedAsyncioTestCase):
    async def test_measures_rendered_sections_on_page(self):
        playwright = await async_playwright().start()
        self.addAsyncCleanup(playwright.stop)
        browser = await playwright.chromium.launch()
        self.addAsyncCleanup(browser.close)
        page = await browser.new_page()
        await page.set_content("""
            <style>
                .section { width: 100px; height: 100px; }
                img { width: 40px; height: 100px; }
            </style>
            <div class="section" id="results"><img></div>
            <div class="section" id="methods"><img></div>
            <div class="section" id="citations"></div>
        """)
        analysis = await autoposter.analyze_layout(page)

        self.assertEqual(list(analysis["section_spacea"]), ["results", "methods", "citations"])
        self.assertEqual(analysis["total_available"], 30000)
        self.assertEqual(analysis["results_graphical_percentage"], 40)
        self.assertEqual(analysis["methods_graphical_percentage"], 40)
        with patch.dict("os.environ", {"GRAPHIC_THRESHOLD": "30"}):
            self.assertFalse(autoposter.wants_graphic(analysis, "results"))
            self.assertFalse(autoposter.wants_graphic(analysis, "methods"))

    async def test_measures_rendered_section_ids_and_uses_them_for_graphic_decisions(self):
        page = Mock(eval_on_selector_all=AsyncMock(return_value=["results", "methods", "citations"]))
        spaces = {
            "results": {"scrollable": 120, "dimensional": 100, "graphical": 40},
            "methods": {"scrollable": 180, "dimensional": 200, "graphical": 20},
            "citations": {"scrollable": 50, "dimensional": 50, "graphical": 0},
        }

        with patch.object(autoposter, "compute_space", new=AsyncMock(side_effect=lambda page, section: spaces[section])) as measure:
            analysis = await autoposter.analyze_layout(page)

        page.eval_on_selector_all.assert_awaited_once_with(
            ".section[id]", "(sections) => sections.map(section => section.id)"
        )
        self.assertEqual([call.args[1] for call in measure.await_args_list], list(spaces))
        self.assertEqual(analysis["section_spacea"], spaces)
        self.assertEqual(analysis["total_occupied"], 350)
        self.assertEqual(analysis["total_available"], 350)
        self.assertEqual(analysis["percentage_occupied"], 100)
        self.assertEqual(analysis["results_graphical_percentage"], 40)
        self.assertEqual(analysis["methods_graphical_percentage"], 10)
        with patch.dict("os.environ", {"GRAPHIC_THRESHOLD": "30"}):
            self.assertFalse(autoposter.wants_graphic(analysis, "results"))
            self.assertTrue(autoposter.wants_graphic(analysis, "methods"))

    async def test_missing_and_zero_size_sections_do_not_break_analysis(self):
        page = Mock(eval_on_selector_all=AsyncMock(return_value=["results"]))
        space = {"scrollable": 0, "dimensional": 0, "graphical": 0}
        with patch.object(autoposter, "compute_space", new=AsyncMock(return_value=space)):
            analysis = await autoposter.analyze_layout(page)

        self.assertEqual(analysis["percentage_occupied"], 0)
        self.assertEqual(analysis["results_graphical_percentage"], 0)
        self.assertEqual(analysis["methods_graphical_percentage"], 0)
        with patch.dict("os.environ", {"GRAPHIC_THRESHOLD": "30"}):
            self.assertTrue(autoposter.wants_graphic(analysis, "results"))


class AutoposterTests(unittest.IsolatedAsyncioTestCase):
    async def test_graphic_candidates_and_placement_outcomes_are_logged(self):
        page = Mock()
        page_context = MagicMock()
        page_context.__aenter__.return_value = page
        store = Mock(get=AsyncMock(return_value={"id": 1}),
                     optimization_snapshot=AsyncMock(return_value="snapshot"))
        results_graphics = [({"sid": 7}, 0.5), ({"sid": 8}, 0.75)]
        methods_graphics = [(SimpleNamespace(sid=9), 0.25)]
        placements = [
            {"placement_recommended": True, "preferred_boundary": "b1",
             "candidates": [{"boundary_id": "b1", "score": 90}],
             "text_with_graphic": "<p>Results</p> [[[G]]]"},
            {"placement_recommended": False, "preferred_boundary": None,
             "candidates": [{"boundary_id": "b2", "score": 20}]},
        ]
        with (
            patch.object(autoposter.posters, "store", return_value=store),
            patch.object(autoposter, "_poster_page", return_value=page_context),
            patch.object(autoposter, "analyze_layout", AsyncMock(return_value={"section_spacea": {}})),
            patch.object(autoposter, "wants_graphic", return_value=True),
            patch.object(autoposter, "find_suitable_graphic", AsyncMock(side_effect=[results_graphics, methods_graphics])),
            patch.object(autoposter, "find_insertion_point", AsyncMock(side_effect=placements)) as find_insertion,
            patch.object(autoposter, "insert_and_fit_graphic", AsyncMock(return_value=250)) as insert,
            patch.object(autoposter, "_graphic_preview_data", AsyncMock(return_value={})),
            patch.object(autoposter, "_physical_scale", AsyncMock(return_value=1)),
            patch.object(autoposter, "autofit", AsyncMock(return_value={"feasible": True})),
            self.assertLogs(autoposter.logger, level="INFO") as logs,
        ):
            self.assertTrue(await autoposter.autoposter(1, uid=2))

        output = "\n".join(logs.output)
        for expected in (
            "section=Results sid=7 scale=0.5 selected=True",
            "section=Results sid=8 scale=0.75 selected=False",
            "section=Methods sid=9 scale=0.25 selected=True",
            "section=Results sid=7 recommended=True preferred_boundary=b1",
            "section=Methods sid=9 recommended=False preferred_boundary=None",
            "section=Results sid=7 width=250",
        ):
            self.assertIn(expected, output)
        self.assertIn("'score': 90", output)
        self.assertIn("'score': 20", output)
        self.assertEqual(find_insertion.await_count, 2)
        insert.assert_awaited_once()

    async def test_missing_placement_and_insertion_result_are_logged(self):
        page_context = MagicMock()
        page_context.__aenter__.return_value = Mock()
        store = Mock(get=AsyncMock(return_value={"id": 1}),
                     optimization_snapshot=AsyncMock(return_value="snapshot"))
        with (
            patch.object(autoposter.posters, "store", return_value=store),
            patch.object(autoposter, "_poster_page", return_value=page_context),
            patch.object(autoposter, "analyze_layout", AsyncMock(return_value={"section_spacea": {}})),
            patch.object(autoposter, "wants_graphic", return_value=True),
            patch.object(autoposter, "find_suitable_graphic", AsyncMock(side_effect=[
                [({"sid": 7}, 0.5)], [({"sid": 9}, 0.5)],
            ])),
            patch.object(autoposter, "find_insertion_point", AsyncMock(side_effect=[
                None, {"placement_recommended": True, "text_with_graphic": "[[[G]]]"},
            ])),
            patch.object(autoposter, "insert_and_fit_graphic", AsyncMock(return_value=None)),
            patch.object(autoposter, "_graphic_preview_data", AsyncMock(return_value={})),
            patch.object(autoposter, "_physical_scale", AsyncMock(return_value=1)),
            patch.object(autoposter, "autofit", AsyncMock(return_value={"feasible": True})),
            self.assertLogs(autoposter.logger, level="INFO") as logs,
        ):
            await autoposter.autoposter(1, uid=2)

        output = "\n".join(logs.output)
        self.assertIn("section=Results sid=7 placement result unavailable", output)
        self.assertIn("section=Methods sid=9 insertion failed", output)

    async def test_recommended_placements_are_inserted_and_fitted(self):
        page = Mock()
        page_context = MagicMock()
        page_context.__aenter__.return_value = page
        analysis = {"section_spacea": {}}
        graphic = {"sid": 7, "width": 500, "height": 250, "mimetype": "image/png", "kind": "image", "filename": "chart.png"}
        store = Mock(get=AsyncMock(return_value={"id": 1}),
                     optimization_snapshot=AsyncMock(return_value="snapshot"))
        placement = {
            "placement_recommended": True,
            "text_with_graphic": "<p>Text</p> [[[G]]] <p>More</p>",
        }
        with (
            patch.object(autoposter.posters, "store", return_value=store),
            patch.object(autoposter, "_poster_page", return_value=page_context),
            patch.object(autoposter, "analyze_layout", new_callable=AsyncMock, return_value=analysis),
            patch.object(autoposter, "wants_graphic", return_value=True),
            patch.object(autoposter, "find_suitable_graphic", new_callable=AsyncMock,
                         return_value=[(graphic, 0.5)]) as find_graphic,
            patch.object(autoposter, "find_insertion_point", new_callable=AsyncMock,
                         return_value=placement),
            patch.object(autoposter, "insert_and_fit_graphic", new_callable=AsyncMock,
                         return_value=250) as insert_and_fit,
            patch.object(autoposter, "_graphic_data_url", AsyncMock(return_value="data:image/png;base64,test")),
            patch.object(autoposter, "_physical_scale", AsyncMock(return_value=.8)),
            patch.object(autoposter, "autofit", AsyncMock(return_value={"feasible": True})),
        ):
            self.assertTrue(await autoposter.autoposter(1, uid=2))

        self.assertEqual(
            [call.args[1] for call in find_graphic.await_args_list],
            ["Results", "Methods"],
        )
        self.assertEqual(
            [call.args[1] for call in insert_and_fit.await_args_list],
            ["Results", "Methods"],
        )
        for call in insert_and_fit.await_args_list:
            self.assertIs(call.args[0], page)
            self.assertEqual(call.args[2], "<p>Text</p> [[[G]]] <p>More</p>")
            self.assertIs(call.args[3], graphic)
            self.assertEqual(call.args[4], 0.5)
            self.assertEqual(call.kwargs["physical_scale"], .8)
            self.assertEqual(call.kwargs["image_url"], "data:image/png;base64,test")

    async def test_insert_and_fit_graphic_inserts_source_at_minimum_legible_width(self):
        source = SimpleNamespace(
            sid=7,
            kind="image",
            mimetype="image/png",
            filename="chart.png",
            width=500,
            height=250,
        )
        page = Mock(evaluate=AsyncMock(return_value=375))

        width = await autoposter.insert_and_fit_graphic(
            page,
            "Results",
            "<p>Text</p> [[[G]]] <p>More</p>",
            source,
            0.75,
        )

        self.assertEqual(width, 375)
        script, data = page.evaluate.await_args.args
        self.assertIn("section.innerHTML", script)
        self.assertIn("section.scrollWidth", script)
        self.assertEqual(data, {
            "section_key": "results",
            "text": "<p>Text</p> [[[G]]] <p>More</p>",
            "sid": 7,
            "type": "png",
            "filename": "chart.png",
            "minimum_width": 375,
            "ratio": 2,
        })

    async def test_selected_graphic_is_passed_to_placement_and_reaches_autofit(self):
        for wants_results, wants_methods in ((False, False), (False, True), (True, False), (True, True)):
            with self.subTest(wants_results=wants_results, wants_methods=wants_methods):
                page = Mock()
                page_context = MagicMock()
                page_context.__aenter__.return_value = page
                analysis = {"section_spacea": {}}
                graphic = {"description": "A diagram"}
                candidates = [(graphic, 0.5)]
                store = Mock(get=AsyncMock(return_value={"id": 1}),
                             optimization_snapshot=AsyncMock(return_value="snapshot"))
                with (
                    patch.object(autoposter.posters, "store", return_value=store),
                    patch.object(autoposter, "_poster_page", return_value=page_context),
                    patch.object(autoposter, "analyze_layout", new_callable=AsyncMock, return_value=analysis),
                    patch.object(autoposter, "wants_graphic", side_effect=[wants_results, wants_methods]),
                    patch.object(autoposter, "find_suitable_graphic", return_value=candidates) as find_graphic,
                    patch.object(autoposter, "find_insertion_point", new_callable=AsyncMock, return_value=None) as find_insertion,
                    patch.object(autoposter, "autofit", AsyncMock(return_value={"feasible": True})) as autofit,
                ):
                    self.assertTrue(await autoposter.autoposter(1, uid=2))

                autofit.assert_awaited_once_with(1, page, uid=2, snapshot="snapshot", on_event=None)
                expected_sections = [
                    section for section, wanted in (("Results", wants_results), ("Methods", wants_methods))
                    if wanted
                ]
                self.assertEqual(
                    [call.args for call in find_graphic.await_args_list],
                    [(analysis, section) for section in expected_sections],
                )
                self.assertEqual(
                    [call.args for call in find_insertion.await_args_list],
                    [(page, section, graphic) for section in expected_sections],
                )

    async def test_generated_sources_advance_snapshot_used_by_autofit(self):
        page_context = MagicMock()
        page_context.__aenter__.return_value = Mock()
        store = Mock(get=AsyncMock(return_value={"id": 1}),
                     optimization_snapshot=AsyncMock(return_value="initial"))

        async def generate(layout, section, *, optimization):
            optimization.fingerprint += f"-{section}"
            return None

        with (
            patch.object(autoposter.posters, "store", return_value=store),
            patch.object(autoposter, "_poster_page", return_value=page_context),
            patch.object(autoposter, "analyze_layout", AsyncMock(return_value={})),
            patch.object(autoposter, "wants_graphic", return_value=True),
            patch.object(autoposter, "find_suitable_graphic", side_effect=generate),
            patch.object(autoposter, "autofit", AsyncMock(return_value={"feasible": True})) as autofit,
        ):
            await autoposter.autoposter(1, uid=2)

        self.assertEqual(autofit.await_args.kwargs["snapshot"], "initial-Results-Methods")

    async def test_conflict_during_graphic_preparation_aborts_optimization(self):
        page_context = MagicMock()
        page_context.__aenter__.return_value = Mock()
        store = Mock(get=AsyncMock(return_value={"id": 1}),
                     optimization_snapshot=AsyncMock(return_value="initial"))
        with (
            patch.object(autoposter.posters, "store", return_value=store),
            patch.object(autoposter, "_poster_page", return_value=page_context),
            patch.object(autoposter, "analyze_layout", AsyncMock(return_value={})),
            patch.object(autoposter, "wants_graphic", return_value=True),
            patch.object(autoposter, "find_suitable_graphic", AsyncMock(
                side_effect=autoposter.content.OptimizationConflictError("Poster changed"),
            )),
            patch.object(autoposter, "autofit", AsyncMock()) as autofit,
        ):
            with self.assertRaises(HTTPException) as error:
                await autoposter.autoposter(1, uid=2)
        self.assertEqual(error.exception.status_code, 409)
        autofit.assert_not_awaited()


class OptimizationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.store = AsyncMock()
        self.store.get.return_value = replace(DRAFT, template="arena")
        self.store.content.return_value = (
            [("title", "Test"), ("results", "<p>Scientific results.</p>"),
             ("introduction", "<h2>Original heading</h2><p>Original introduction.</p>")], [],
        )
        self.store.section_aliases.return_value = {}
        self.store.optimization_snapshot.return_value = "snapshot"
        self.store.save_optimization.return_value = True
        self.sources = AsyncMock()
        self.sources.graphic_sources.return_value = []
        for target, value in ((posters, self.store), (autoposter.content, self.sources)):
            mocked = patch.object(target, "store", return_value=value)
            mocked.start()
            self.addCleanup(mocked.stop)
        balance = patch.object(layout, "balance_header_widths", AsyncMock(return_value={}))
        balance.start()
        self.addCleanup(balance.stop)
        render = layout.layout

        async def offline_render(*args, **kwargs):
            document = dom.document_fromstring(await render(*args, **kwargs))
            for link in document.xpath('//link[starts-with(@href, "https://")]'):
                link.getparent().remove(link)
            return dom.tostring(document, encoding="unicode", method="html")

        mocked = patch.object(layout, "layout", side_effect=offline_render)
        mocked.start()
        self.addCleanup(mocked.stop)

    async def settings(self, page, *, minimum_occupancy=None, images=None):
        sizes = await page.evaluate("""() => {
            const scale = new DOMMatrixReadOnly(getComputedStyle(document.getElementById('poster-content')).transform).a;
            return ['layout', 'title', 'authors'].map(id =>
                parseFloat(getComputedStyle(document.getElementById(id)).fontSize) * scale);
        }""")
        limits = [SizeRange(size, size, size, 1, 1) for size in sizes]
        return NativeSettings(*limits, images=images or {}, minimum_occupancy=minimum_occupancy)

    async def test_real_search_saves_replayable_native_settings_for_all_templates(self):
        for template in posters.TEMPLATES:
            with self.subTest(template=template):
                self.store.get.return_value = replace(DRAFT, template=template)
                async with magic._poster_page(11, uid=7, optimizer_preview=True) as page:
                    settings = await self.settings(page)
                    result = await autoposter.autofit(
                        11, page, uid=7, settings=settings,
                        options=Options(max_evaluations=30, max_coupled_pairs=0),
                    )
                    expected = await page.evaluate("""() => Object.fromEntries(
                        [...document.querySelectorAll('#layout .pane, #layout .section, #layout .section-parent')]
                            .map(element => [element.id, [element.offsetWidth, element.offsetHeight]]))""")
                self.assertTrue(result["feasible"], result["violations"])
                self.assertTrue(result["saved"])
                self.assertLessEqual(result["evaluations"], 30)
                kwargs = self.store.save_optimization.await_args.kwargs
                self.assertIsInstance(kwargs["sizing"], posters.LayoutSizing)
                self.assertIsInstance(kwargs["geometry"], posters.LayoutGeometry)
                self.assertEqual(self.store.save_optimization.await_args.args, (7, 11, template, "snapshot"))
                self.assertNotIn("introduction", kwargs["sections"])
                self.store.get.return_value = replace(
                    DRAFT, template=template, layout_settings={template: kwargs["sizing"].model_dump()},
                    layout_geometry={template: kwargs["geometry"].model_dump()},
                    font_sizing=kwargs["fonts"].model_dump(),
                )
                async with magic._poster_page(11, uid=7, optimizer_preview=True) as replay:
                    actual = await replay.evaluate("""() => Object.fromEntries(
                        [...document.querySelectorAll('#layout .pane, #layout .section, #layout .section-parent')]
                            .map(element => [element.id, [element.offsetWidth, element.offsetHeight]]))""")
                self.assertEqual(actual, expected)

    async def test_infeasible_occupancy_returns_violations_without_saving(self):
        on_event = AsyncMock()
        result = await autoposter.autofit(
            11, uid=7, options=Options(max_evaluations=10), on_event=on_event,
        )
        self.assertFalse(result["feasible"])
        self.assertFalse(result["saved"])
        self.assertIsNone(result["patch"])
        self.assertTrue(result["violations"])
        self.store.save_optimization.assert_not_awaited()
        self.assertEqual(
            [call.args[0]["stage"] for call in on_event.await_args_list],
            ["legibility", "search"],
        )

    async def test_inserted_graphic_reaches_real_search_and_canonical_save(self):
        graphic = SimpleNamespace(
            sid=7, width=200, height=100, kind="image", mimetype="image/svg+xml",
            filename="chart.svg", type="svg",
        )
        svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="200" height="100"><rect width="200" height="100" fill="blue"/></svg>'
        self.sources.graphic_source.return_value = (svg, "image/svg+xml")
        self.sources.graphic_sources.return_value = [graphic]
        fit = autoposter.autofit
        on_event = AsyncMock()

        async def optimize(pid, page, **kwargs):
            settings = await self.settings(
                page, images={"results/sid:7": SizeRange(100, 160, 800, 32, 1)},
            )
            return await fit(pid, page, settings=settings, options=Options(max_evaluations=30), **kwargs)

        with (
            patch.object(autoposter, "find_suitable_graphic", AsyncMock(return_value=[(graphic, .5)])),
            patch.object(autoposter, "wants_graphic", side_effect=[True, False]),
            patch.object(autoposter, "find_insertion_point", AsyncMock(return_value={
                "placement_recommended": True,
                "text_with_graphic": "<p>Scientific results.</p> [[[G]]]",
            })),
            patch.object(autoposter, "autofit", side_effect=optimize),
        ):
            self.assertTrue(await autoposter.autoposter(11, uid=7, on_event=on_event))
        events = [call.args[0] for call in on_event.await_args_list]
        self.assertEqual([event["stage"] for event in events[:-1]],
                         ["preview", "graphics", "legibility", "search", "save"])
        self.assertEqual(events[-1]["type"], "complete")
        self.assertTrue(events[-1]["saved"])
        self.assertNotIn("patch", events[-1])
        saved = self.store.save_optimization.await_args.kwargs["sections"]["results"]
        self.assertIn("Scientific results.", saved)
        self.assertIn('data-sid="7"', saved)
        self.assertIn('src="/layout/source?sid=7"', saved)
        self.assertNotIn("data:image", saved)
        self.assertNotIn("[[[G]]]", saved)

    async def test_default_limits_use_physical_legibility_not_current_display_width(self):
        evaluator = Mock(discover=Mock(return_value={
            "scale": .8, "sections": ["results", "information"],
            "poster_width": 4608, "poster_height": 3456,
            "fonts": {key: {"base": 32} for key in ("body_font", "title_font", "author_font")},
            "graphics": [
                {"id": "results/sid:7", "width": 20, "ratio": 2, "fixed": False},
                {"id": "information/qr", "width": 120, "fixed": True},
            ],
        }))
        self.sources.graphic_source.return_value = (b"image", "image/png")
        with patch.object(
            autoposter, "is_legible_at_scale",
            side_effect=lambda source, scale, data: source.width * scale >= 150,
        ):
            settings = await autoposter._optimization_settings(evaluator, uid=7, pid=11)
        self.assertGreaterEqual(settings.images["results/sid:7"].minimum, 150)
        self.assertLess(settings.images["results/sid:7"].minimum, 151)
        self.assertEqual(settings.images["information/qr"].minimum, 120)
        self.assertEqual(settings.minimum_occupancy, .60)

    async def test_default_limits_probe_fitting_sizes_without_oversized_raster(self):
        description = {
            "scale": .8, "sections": ["results"],
            "poster_width": 6912, "poster_height": 4608,
            "fonts": {key: {"base": 32} for key in ("body_font", "title_font", "author_font")},
            "graphics": [{"id": "results/sid:7", "width": 480, "ratio": 1, "fixed": False}],
        }
        evaluator = Mock(discover=Mock(return_value=description))
        self.sources.graphic_source.return_value = (b"image", "image/png")
        dimensions = []

        def estimate(image, width, height):
            autoposter.visionlegibility._target_size(width, height)
            dimensions.append((width, height))
            return 100 if width >= 10 else 0

        for current_width in (480, 4608):
            with self.subTest(current_width=current_width):
                description["graphics"][0]["width"] = current_width
                dimensions.clear()
                with (
                    patch.object(autoposter.visionlegibility, "estimate_legibility", side_effect=estimate),
                    patch.object(autoposter.graphics, "legibility_threshold", return_value=.95),
                ):
                    settings = await autoposter._optimization_settings(evaluator, uid=7, pid=11)

                limits = settings.images["results/sid:7"]
                self.assertEqual(limits.maximum, 4608)
                self.assertGreaterEqual(limits.minimum, 960)
                self.assertLess(limits.minimum, 961)
                self.assertLessEqual(max(width for width, _ in dimensions), 4608 / 96)

        description["graphics"][0]["width"] = 480
        with (
            patch.object(autoposter, "is_legible_at_scale", return_value=False),
            self.assertRaisesRegex(ValueError, "maximum poster size could not be tested"),
        ):
            await autoposter._optimization_settings(evaluator, uid=7, pid=11)

    async def test_unreadable_graphic_fails_at_poster_sized_maximum(self):
        evaluator = Mock(discover=Mock(return_value={
            "scale": .5, "sections": ["results"],
            "poster_width": 4000, "poster_height": 1000,
            "fonts": {key: {"base": 32} for key in ("body_font", "title_font", "author_font")},
            "graphics": [{"id": "results/sid:7", "width": 100, "ratio": 2, "fixed": False}],
        }))
        self.sources.graphic_source.return_value = (b"image", "image/png")
        with (
            patch.object(autoposter, "is_legible_at_scale", return_value=False) as check,
            self.assertRaisesRegex(ValueError, "not legible at its maximum size"),
        ):
            await autoposter._optimization_settings(evaluator, uid=7, pid=11)
        source, scale, _ = check.call_args.args
        self.assertEqual((source.width * scale, source.height * scale), (2000, 1000))

    async def test_discovery_reports_physical_poster_dimensions(self):
        async with magic._poster_page(11, uid=7, optimizer_preview=True) as page:
            evaluator = autoposter.NativeEvaluator(autoposter._OptimizerPage(page))
            description = await autoposter.run_in_threadpool(evaluator.discover)
        width, height = DRAFT.inches
        self.assertAlmostEqual(description["poster_width"], width * 96)
        self.assertAlmostEqual(description["poster_height"], height * 96)

    async def test_stale_preview_and_stale_commit_are_rejected(self):
        for stale_before_search in (True, False):
            with self.subTest(stale_before_search=stale_before_search):
                self.store.optimization_snapshot.return_value = "changed" if stale_before_search else "snapshot"
                self.store.save_optimization.return_value = False
                async with magic._poster_page(11, uid=7, optimizer_preview=True) as page:
                    settings = await self.settings(page)
                    with self.assertRaises(HTTPException) as error:
                        await autoposter.autofit(
                            11, page, uid=7, snapshot="snapshot", settings=settings,
                            options=Options(max_evaluations=10),
                        )
                self.assertEqual(error.exception.status_code, 409)

    async def test_existing_editor_is_not_mutated(self):
        page = Mock(evaluate=AsyncMock(return_value=False))
        with self.assertRaisesRegex(ValueError, "isolated optimizer preview"):
            await autoposter.autofit(11, page, uid=7)
        self.store.save_optimization.assert_not_awaited()

    def test_graphic_patch_preserves_canonical_text_and_placement(self):
        sections = {"results": '<p>Keep this.</p><span class="graphic" data-sid="7" data-type="png" data-placement="left" data-width="50"><img src="/layout/source?sid=7"></span>'}
        updated = autoposter._optimized_sections(
            sections, {"graphics": [{"section": "results", "sid": "7", "width": 200, "height": 100}]},
            {"results": "results"}, None,
        )
        self.assertIn("Keep this.", updated["results"])
        self.assertIn('data-placement="left"', updated["results"])
        self.assertIn('data-width="200"', updated["results"])
        self.assertIn('data-height="100"', updated["results"])
        with self.assertRaisesRegex(ValueError, "exactly one"):
            autoposter._optimized_sections(
                sections, {"graphics": [{"section": "results", "sid": "8", "width": 200, "height": 100}]},
                {"results": "results"}, None,
            )


class VisionLegibilityTests(unittest.TestCase):
    def test_legibility_is_checked_at_scaled_physical_dimensions_and_threshold(self):
        source = SimpleNamespace(width=960, height=480)
        with (
            patch.object(autoposter.visionlegibility, "estimate_legibility",
                         side_effect=[95, 94.9]) as estimate,
            patch.object(autoposter.graphics, "legibility_threshold", return_value=0.95),
        ):
            self.assertTrue(autoposter.is_legible_at_scale(source, 0.5, b"image"))
            self.assertFalse(autoposter.is_legible_at_scale(source, 0.5, b"image"))

        self.assertEqual(
            [call.args for call in estimate.call_args_list],
            [(b"image", 5.0, 2.5), (b"image", 5.0, 2.5)],
        )

    def test_legibility_requires_source_dimensions(self):
        source = SimpleNamespace(width=None, height=480)
        with (
            patch.object(autoposter.visionlegibility, "estimate_legibility") as estimate,
            self.assertRaisesRegex(ValueError, "Source dimensions are required"),
        ):
            autoposter.is_legible_at_scale(source, 0.5, b"image")

        estimate.assert_not_called()


class UpscaledGraphicTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        scale = patch.object(autoposter, "_physical_scale", AsyncMock(return_value=1))
        minimum = patch.object(autoposter, "GRAPHIC_MINIMUM_HEIGHT", 50)
        density = patch.object(autoposter.illustration, "PRINT_IMAGE_DENSITY", 150)
        for mocked in (scale, minimum, density):
            mocked.start()
            self.addCleanup(mocked.stop)

    async def test_candidates_are_scoped_to_the_requested_poster(self):
        cursor = MagicMock()
        cursor.fetchall.return_value = []
        connection = MagicMock()
        connection.__enter__.return_value.cursor.return_value.__enter__.return_value = cursor
        page = Mock(evaluate=AsyncMock(return_value={"aspect_ratio": 1, "width": 100, "height": 100}))
        with patch.dict("os.environ", {"DATABASE_URL": "postgresql://test"}), \
                patch.object(autoposter.psycopg, "connect", return_value=connection), \
                patch.object(autoposter.graphics, "complexity_threshold", return_value=0.4), \
                patch.object(autoposter.graphics, "legibility_threshold", return_value=0.8):
            self.assertIsNone(await autoposter.find_suitable_graphic(3, 9, page, "Results"))
            self.assertIsNone(await autoposter.find_suitable_graphic(
                {"_uid": 3, "_pid": 10, "_page": page}, "Results",
            ))

        for call, pid in zip(cursor.execute.call_args_list, (9, 10), strict=True):
            query, params = call.args
            self.assertIn("s.mimetype LIKE 'image/%%'", query)
            self.assertIn("AND s.pid = %s", query)
            self.assertIn("poster_access(p.uid, p.pid, %s, TRUE)", query)
            self.assertEqual(params, (pid, 0.4, 0.8, 3))

    async def test_missing_poster_id_is_rejected_before_querying(self):
        page = Mock(evaluate=AsyncMock())
        with patch.object(autoposter.psycopg, "connect") as connect:
            for args in ((3, page, "Results"), (3, None, page, "Results"),
                         ({"_uid": 3, "_page": page}, "Results")):
                with self.subTest(args=args), self.assertRaisesRegex(TypeError, "pid"):
                    await autoposter.find_suitable_graphic(*args)
        page.evaluate.assert_not_awaited()
        connect.assert_not_called()

    async def test_source_text_collects_pdf_and_docx_roots(self):
        store = autoposter.content.SourceStore()
        connection = AsyncMock()
        connection.execute.return_value.fetchall.return_value = [
            (1, "study.pdf", "PDF text", "application/pdf", True),
            (2, "study.docx", "DOCX text", autoposter.content.FORMATS[".docx"][0], True),
        ]
        with patch.object(store, "_connect", AsyncMock(return_value=connection)):
            snapshot = await store.source_text(3, 9)

        self.assertEqual(snapshot.text, "PDF text\n\nDOCX text")
        query, params = connection.execute.call_args.args
        self.assertIn("s.parent IS NULL", query)
        self.assertEqual(params, (3, 9))

    async def test_svg_candidates_are_checked_without_upscaling_or_replacing_vector(self):
        source = SimpleNamespace(sid=7, kind="svg", width=960, height=480, complexity=None)
        for legible in (True, False):
            with self.subTest(legible=legible):
                cursor = MagicMock()
                cursor.fetchall.return_value = [source]
                connection = MagicMock()
                connection.__enter__.return_value.cursor.return_value.__enter__.return_value = cursor
                page = Mock(evaluate=AsyncMock(return_value={
                    "aspect_ratio": 1.25, "width": 1000, "height": 800,
                }))
                store = Mock(
                    source_file=AsyncMock(return_value=(b"<svg/>", "image/svg+xml")),
                    add_upscaled=AsyncMock(),
                )
                with patch.dict("os.environ", {"DATABASE_URL": "postgresql://test"}), \
                        patch.object(autoposter.psycopg, "connect", return_value=connection), \
                        patch.object(autoposter.content, "store", return_value=store), \
                        patch.object(autoposter.upscaler, "_tool", return_value=b"preview") as render, \
                        patch.object(autoposter.upscaler, "upscale") as upscale, \
                        patch.object(autoposter, "is_legible_at_scale", return_value=legible) as check:
                    result = await autoposter.find_suitable_graphic(3, 9, page, "Results")
                query = cursor.execute.call_args_list[0].args[0]
                self.assertIn("(s.kind = 'svg' OR s.complexity <= %s)", query)
                self.assertIn("s.legibility >= %s", query)
                self.assertEqual(cursor.execute.call_count, 1)
                render.assert_called_once()
                self.assertEqual(render.call_args.args[1], b"<svg/>")
                upscale.assert_not_called()
                store.add_upscaled.assert_not_awaited()
                self.assertEqual(check.call_count, 5 if legible else 1)
                self.assertEqual(check.call_args_list[0].args, (source, 1000 / 960, b"preview"))
                if legible:
                    self.assertEqual(result, [(source, 32 / 480)])
                else:
                    self.assertIsNone(result)

    async def test_png_gif_and_other_pixel_kinds_use_the_raster_upscaler(self):
        for kind, mimetype in (
            ("png", "image/png"),
            ("gif", "image/gif"),
            ("image", "image/webp"),
        ):
            with self.subTest(kind=kind, mimetype=mimetype):
                source = SimpleNamespace(
                    sid=7, kind=kind, mimetype=mimetype,
                    width=100, height=100, complexity=0.2,
                )
                cursor = MagicMock()
                cursor.fetchall.return_value = [source]
                cursor.fetchone.return_value = None
                connection = MagicMock()
                connection.__enter__.return_value.cursor.return_value.__enter__.return_value = cursor
                page = Mock(evaluate=AsyncMock(return_value={
                    "aspect_ratio": 1, "width": 100, "height": 100,
                }))
                store = Mock(
                    source_file=AsyncMock(return_value=(b"pixel image", mimetype)),
                    add_upscaled=AsyncMock(return_value=SimpleNamespace(sid=8, width=100)),
                )
                upscaled = SimpleNamespace(png=b"raster png", size=(100, 100), scale=1)
                with patch.dict("os.environ", {"DATABASE_URL": "postgresql://test"}), \
                        patch.object(autoposter.psycopg, "connect", return_value=connection), \
                        patch.object(autoposter.content, "store", return_value=store), \
                        patch.object(autoposter.upscaler, "_tool") as render, \
                        patch.object(autoposter.upscaler, "upscale", return_value=upscaled) as upscale, \
                        patch.object(autoposter, "is_legible_at_scale", return_value=True):
                    result = await autoposter.find_suitable_graphic(3, 9, page, "Results")

                render.assert_not_called()
                upscale.assert_called()
                self.assertIsNotNone(result)

    async def test_generated_illustration_is_saved_and_replaces_candidates(self):
        generated = autoposter.SourceRow(
            sid=12, pid=9, kind="svg", parent=None, text=None, description=None,
            extracted=True, size=5, height=100, width=100, dpi=None,
            complexity=None, legibility=None, fileid=None, storage_uri=None,
            hash=None, filename="generated-illustration.svg", mimetype="image/svg+xml",
            added="", updated="", usable=True, search_vector=None, embedding=None,
        )
        existing = SimpleNamespace(sid=7, kind="math expression", width=100, height=200)
        for candidates, saved_row, passes in (
            ([], generated, True), ([existing], generated, True),
            ([], generated, False), ([], None, True),
        ):
            with self.subTest(candidates=candidates, saved_row=saved_row, passes=passes):
                cursor = MagicMock()
                cursor.fetchall.return_value = candidates
                cursor.fetchone.return_value = saved_row
                texts = MagicMock()
                texts.fetchone.return_value = ("section text",)
                connection = MagicMock()
                connection.__enter__.return_value = connection
                connection.cursor.side_effect = [
                    MagicMock(__enter__=Mock(return_value=cursor)),
                    MagicMock(__enter__=Mock(return_value=texts)),
                ]
                page = Mock(evaluate=AsyncMock(return_value={
                    "aspect_ratio": 2, "width": 1000, "height": 500,
                }))
                store = Mock(
                    add_generated_svg=AsyncMock(return_value=SimpleNamespace(sid=12)),
                    source_file=AsyncMock(return_value=(b"cached", "image/png")),
                    source_text=AsyncMock(return_value=SimpleNamespace(text="PDF text\n\nDOCX text")),
                )
                client = MagicMock()
                client.__aenter__.return_value = client
                with (
                    patch.dict("os.environ", {"DATABASE_URL": "postgresql://test"}),
                    patch.object(autoposter.psycopg, "connect", return_value=connection),
                    patch.object(autoposter.content, "store", return_value=store),
                    patch.object(autoposter.openai, "AsyncOpenAI", return_value=client),
                    patch.object(
                        autoposter.illustration, "generate_illustration",
                        new_callable=AsyncMock, return_value=(object(), b"svg bytes"),
                    ) as generate_illustration,
                    patch.object(autoposter.source_processing, "generated_svg_preview",
                                 return_value=(100, 100, b"preview")),
                    patch.object(autoposter, "is_legible_at_scale", return_value=passes) as legible,
                ):
                    if saved_row is None:
                        with self.assertRaisesRegex(RuntimeError, "source could not be found"):
                            await autoposter.find_suitable_graphic(3, 9, page, "Methods", generate="yes")
                    else:
                        result = await autoposter.find_suitable_graphic(3, 9, page, "Methods", generate="yes")
                        if passes:
                            self.assertEqual(result[0][0], generated)
                            self.assertGreater(result[0][1], 0)
                        else:
                            self.assertIsNone(result)
                        self.assertEqual(legible.call_count, 5 if passes else 1)
                        self.assertTrue(all(call.args[2] == b"preview" for call in legible.call_args_list))

                store.add_generated_svg.assert_awaited_once_with(3, 9, b"svg bytes", 100, 100, b"preview")
                store.source_text.assert_awaited_once_with(3, 9)
                self.assertEqual(generate_illustration.await_args.kwargs["general_source_content"], "PDF text\n\nDOCX text")
                self.assertEqual(generate_illustration.await_args.kwargs["section_content"], "section text")
                self.assertEqual(texts.execute.call_args.args[1], ("materials and methods", 3, 9))
                cursor.execute.assert_any_call(
                    "SELECT * FROM source WHERE sid = %s AND pid = %s", (12, 9),
                )

    async def test_generation_requires_source_text_and_section(self):
        for source_text, section_row in (("", ("section text",)), ("source text", None)):
            with self.subTest(source_text=source_text, section_row=section_row):
                cursor = MagicMock()
                cursor.fetchall.return_value = []
                texts = MagicMock()
                texts.fetchone.return_value = section_row
                connection = MagicMock()
                connection.__enter__.return_value = connection
                connection.cursor.side_effect = [
                    MagicMock(__enter__=Mock(return_value=cursor)),
                    MagicMock(__enter__=Mock(return_value=texts)),
                ]
                page = Mock(evaluate=AsyncMock(return_value={
                    "aspect_ratio": 2, "width": 4, "height": 2,
                }))
                store = Mock(source_text=AsyncMock(return_value=SimpleNamespace(text=source_text)))
                with (
                    patch.dict("os.environ", {"DATABASE_URL": "postgresql://test"}),
                    patch.object(autoposter.psycopg, "connect", return_value=connection),
                    patch.object(autoposter.content, "store", return_value=store),
                    patch.object(autoposter.illustration, "generate_illustration", new_callable=AsyncMock) as generate,
                ):
                    with self.assertRaisesRegex(RuntimeError, "Required source content not found"):
                        await autoposter.find_suitable_graphic(3, 9, page, "Methods", generate="yes")
                    generate.assert_not_awaited()

    async def test_upscaled_bytes_are_checked_and_search_stops_at_illegibility(self):
        for width, height, section_width, section_height in (
            (960, 480, 1000, 800),
            (480, 960, 1000, 800),
        ):
            with self.subTest(width=width, height=height):
                source = SimpleNamespace(sid=7, kind="chart", width=width, height=height)
                cursor = MagicMock()
                cursor.fetchall.return_value = [source]
                cursor.fetchone.side_effect = [None, None] + [SimpleNamespace(sid=8)] * 10
                connection = MagicMock()
                connection.__enter__.return_value.cursor.return_value.__enter__.return_value = cursor
                page = Mock(evaluate=AsyncMock(return_value={
                    "aspect_ratio": section_width / section_height,
                    "width": section_width, "height": section_height,
                }))
                store = Mock(
                    source_file=AsyncMock(side_effect=lambda uid, sid: (
                        (b"original", "image/jpeg") if sid == 7 else (b"cached", "image/png")
                    )),
                    add_upscaled=AsyncMock(return_value=SimpleNamespace(sid=8, width=width * 2)),
                )
                upscaled = SimpleNamespace(png=b"new png", size=(2, 2), scale=2)
                max_scale = min(section_width / width, section_height / height)
                optimization = autoposter.content.OptimizationSnapshot(9, "snapshot")
                with patch.dict("os.environ", {"DATABASE_URL": "postgresql://test"}), \
                        patch.object(autoposter.psycopg, "connect", return_value=connection), \
                        patch.object(autoposter.content, "store", return_value=store), \
                        patch.object(autoposter.upscaler, "upscale", return_value=upscaled), \
                        patch.object(autoposter, "is_legible_at_scale", side_effect=[True, False] + [False] * 10) as check:
                    result = await autoposter.find_suitable_graphic(
                        3, 9, page, "Results", optimization=optimization,
                    )
                self.assertEqual(store.add_upscaled.await_count, 1)
                self.assertTrue(all(
                    call.kwargs["optimization"] is optimization
                    for call in store.add_upscaled.await_args_list
                ))
                self.assertEqual([call.args[1] for call in check.call_args_list],
                                 [max_scale, max_scale / 2])
                self.assertEqual(check.call_args_list[1].args[2], b"new png")
                self.assertEqual(result, [(store.add_upscaled.return_value, max_scale / 2)])
                self.assertAlmostEqual(result[0][0].width * result[0][1], width * max_scale)

    async def test_cached_derivative_must_pass_at_each_scale(self):
        source = SimpleNamespace(sid=7, kind="chart", width=100, height=100)
        cached = SimpleNamespace(sid=8, width=200)
        cursor = MagicMock()
        cursor.fetchall.return_value = [source]
        cursor.fetchone.return_value = cached
        connection = MagicMock()
        connection.__enter__.return_value.cursor.return_value.__enter__.return_value = cursor
        page = Mock(evaluate=AsyncMock(return_value={"aspect_ratio": 1, "width": 100, "height": 100}))
        store = Mock(source_file=AsyncMock(return_value=(b"cached png", "image/png")), add_upscaled=AsyncMock())
        for threshold, expected in ((None, None), (0.6, 0.5)):
            with self.subTest(threshold=threshold), \
                    patch.dict("os.environ", {"DATABASE_URL": "postgresql://test"}), \
                    patch.object(autoposter.psycopg, "connect", return_value=connection), \
                    patch.object(autoposter.content, "store", return_value=store), \
                    patch.object(autoposter.upscaler, "upscale") as upscale, \
                    patch.object(autoposter, "is_legible_at_scale",
                                 side_effect=lambda source, scale, image: threshold is not None and scale >= threshold) as check:
                result = await autoposter.find_suitable_graphic(3, 9, page, "Results")
            self.assertEqual(result, None if expected is None else [(cached, expected)])
            self.assertEqual(check.call_count, 1 if threshold is None else 2)
            self.assertTrue(all(call.args[2] == b"cached png" for call in check.call_args_list))
            upscale.assert_not_called()
        store.add_upscaled.assert_not_awaited()

    async def test_search_uses_physical_minimum_height_and_poster_scale(self):
        source = SimpleNamespace(sid=7, kind="svg", width=1000, height=1000)
        for poster_scale, expected_scales in ((0.5, [0.5, 0.384]), (0.384, [0.384]), (0.3, [])):
            with self.subTest(poster_scale=poster_scale):
                cursor = MagicMock()
                cursor.fetchall.return_value = [source]
                connection = MagicMock()
                connection.__enter__.return_value.cursor.return_value.__enter__.return_value = cursor
                page = Mock(evaluate=AsyncMock(return_value={
                    "aspect_ratio": 1, "width": 1000, "height": 1000,
                }))
                store = Mock(source_file=AsyncMock(return_value=(b"<svg/>", "image/svg+xml")))
                with (
                    patch.dict("os.environ", {"DATABASE_URL": "postgresql://test"}),
                    patch.object(autoposter, "GRAPHIC_MINIMUM_HEIGHT", 600),
                    patch.object(autoposter, "_physical_scale", AsyncMock(return_value=poster_scale)),
                    patch.object(autoposter.psycopg, "connect", return_value=connection),
                    patch.object(autoposter.content, "store", return_value=store),
                    patch.object(autoposter.upscaler, "_tool", return_value=b"preview"),
                    patch.object(autoposter, "is_legible_at_scale", return_value=True) as check,
                ):
                    result = await autoposter.find_suitable_graphic(3, 9, page, "Results")
                self.assertEqual([call.args[1] for call in check.call_args_list], expected_scales)
                self.assertEqual(result, [(source, 0.384)] if expected_scales else None)
                if not expected_scales:
                    store.source_file.assert_not_awaited()

    async def test_missing_cached_derivative_is_not_accepted(self):
        source = SimpleNamespace(sid=7, kind="chart", width=100, height=100)
        cursor = MagicMock()
        cursor.fetchall.return_value = [source]
        cursor.fetchone.return_value = SimpleNamespace(sid=8)
        connection = MagicMock()
        connection.__enter__.return_value.cursor.return_value.__enter__.return_value = cursor
        page = Mock(evaluate=AsyncMock(return_value={"aspect_ratio": 1, "width": 100, "height": 100}))
        store = Mock(source_file=AsyncMock(return_value=None))
        with patch.dict("os.environ", {"DATABASE_URL": "postgresql://test"}), \
                patch.object(autoposter.psycopg, "connect", return_value=connection), \
                patch.object(autoposter.content, "store", return_value=store), \
                self.assertRaisesRegex(ValueError, "Source file not found"):
            await autoposter.find_suitable_graphic(3, 9, page, "Results")

    async def test_scale_search_terminates_and_rejects_unlegible_candidates(self):
        for legible in (True, False):
            with self.subTest(legible=legible):
                source = SimpleNamespace(sid=7, kind="chart", width=100, height=100)
                cursor = MagicMock()
                cursor.fetchall.return_value = [source]
                cursor.fetchone.return_value = None
                connection = MagicMock()
                connection.__enter__.return_value.cursor.return_value.__enter__.return_value = cursor
                page = Mock(evaluate=AsyncMock(return_value={"aspect_ratio": 1, "width": 1000, "height": 1000}))
                saved = SimpleNamespace(sid=8, width=100)
                store = Mock(
                    source_file=AsyncMock(return_value=(b"original", "image/jpeg")),
                    add_upscaled=AsyncMock(return_value=saved),
                )
                upscaled = SimpleNamespace(png=b"new png", size=(800, 800), scale=8)
                with patch.dict("os.environ", {"DATABASE_URL": "postgresql://test"}), \
                        patch.object(autoposter.psycopg, "connect", return_value=connection), \
                        patch.object(autoposter.content, "store", return_value=store), \
                        patch.object(autoposter.upscaler, "upscale", return_value=upscaled) as upscale, \
                        patch.object(autoposter, "is_legible_at_scale", return_value=legible) as check:
                    result = await autoposter.find_suitable_graphic(3, 9, page, "Results")
                self.assertEqual(check.call_count, 6 if legible else 1)
                self.assertEqual(upscale.call_args_list[0].kwargs["scale"], 8)
                if legible:
                    self.assertEqual(result, [(saved, 32 / 100)])
                else:
                    self.assertIsNone(result)

    async def test_sources_with_invalid_dimensions_are_skipped(self):
        cursor = MagicMock()
        cursor.fetchall.return_value = [
            SimpleNamespace(sid=7, kind="chart", width=0, height=100),
            SimpleNamespace(sid=8, kind="chart", width=100, height=-1),
        ]
        connection = MagicMock()
        connection.__enter__.return_value.cursor.return_value.__enter__.return_value = cursor
        page = Mock(evaluate=AsyncMock(return_value={"aspect_ratio": 1, "width": 100, "height": 100}))
        with patch.dict("os.environ", {"DATABASE_URL": "postgresql://test"}), \
                patch.object(autoposter.psycopg, "connect", return_value=connection):
            self.assertIsNone(await autoposter.find_suitable_graphic(3, 9, page, "Results"))


class BreakTaggingTests(unittest.TestCase):
    def test_graphic_and_math_subtrees_are_atomic(self):
        graphics = [
            r'<span class="graphic-math">\[\text{e.g.}\]</span>',
            r'<span class="graphic" data-type="math"><span class="graphic-math">'
            r'\[\text{e.g.}\]</span><div>More!<br>Data?</div></span>',
            '<span class="extra graphic"><img src="x" alt="Image."></span>',
            '<math><mtext>e.g.</mtext></math>',
            '<mjx-container><span>e.g.</span></mjx-container>',
            '<span class="graphic-math"/>',
            '<img class="graphic" src="x" alt="Image.">',
        ]
        for graphic in graphics:
            with self.subTest(graphic=graphic):
                source = f"<p>Before {graphic} after. Next.</p>"
                tagged = autoposter.tag_brs(source)
                result = "".join(tagged.parts)
                self.assertIn(graphic, result)
                self.assertEqual(
                    [candidate["boundary_type"] for candidate in tagged.candidates],
                    ["sentence", "sentence"],
                )
                self.assertEqual(autoposter.brtag(result), result)
                for part in tagged.boundary_parts.values():
                    marked = "".join(tagged.parts[:part]) + "[[[G]]]" + "".join(tagged.parts[part:])
                    self.assertIn(graphic, marked)

    def test_standalone_math_graphic_is_not_split(self):
        graphic = r'<span class="graphic-math">\[\text{e.g.}\]</span>'
        expected = graphic + '<br class="sentence">'
        self.assertEqual(autoposter.brtag(graphic), expected)
        self.assertEqual(autoposter.brtag(expected), expected)

    def test_brtag_merges_tagged_fragments_and_is_idempotent(self):
        cases = [
            (
                "First. Second.\n\nThird.",
                'First.<br class="sentence"> Second.<br class="sentence">'
                '\n\nThird.<br class="sentence">',
            ),
            (
                '<p>One.</p><ol><li>Two!</li></ol>',
                '<p>One.<br class="sentence"></p>'
                '<ol><li>Two!<br class="sentence"></li></ol>',
            ),
            (
                '<p>First.<br class="sentence" data-existing="yes"> Second.</p>'
                '<br class="paragraph" data-existing="yes">',
                '<p>First.<br class="sentence" data-existing="yes"> Second.'
                '<br class="sentence"></p><br class="paragraph" data-existing="yes">',
            ),
            (
                '<ul><li>One.<br class="sentence"></li><br class="list-item" data-x="1">'
                '</ul><br class="list" data-x="2">',
                '<ul><li>One.<br class="sentence"></li><br class="list-item" data-x="1">'
                '</ul><br class="list" data-x="2">',
            ),
            (
                'First.<br>',
                'First.<br class="sentence"><br>',
            ),
            ("", ""),
        ]
        for source, expected in cases:
            with self.subTest(source=source):
                tagged = autoposter.tag_brs(source)
                self.assertEqual("".join(tagged.parts), expected)
                self.assertEqual(autoposter.brtag(source), expected)
                self.assertEqual(autoposter.brtag(expected), expected)

    def test_existing_and_nested_boundaries_are_not_duplicated(self):
        cases = [
            '<ol><li><p><strong>A &amp; B.</strong></p></li></ol>',
            '<ul><li>One.</li><br class="paragraph"></ul><br class="list-item">',
            '<p>One.</p><br class="paragraph"><p>Two.</p>',
            'First.<br class="sentence"><br class="paragraph" data-x="1">',
        ]
        for source in cases:
            with self.subTest(source=source):
                tagged = autoposter.brtag(source)
                self.assertEqual(autoposter.brtag(tagged), tagged)

    def test_opening_blocks_separate_preceding_text(self):
        cases = [
            ("First line<div>Second line.</div>", "div"),
            ("First line<p>Second line.</p>", "p"),
            ("First line<ul><li>Second line.</li></ul>", "ul"),
        ]
        for source, tag in cases:
            with self.subTest(source=source):
                tagged = autoposter.tag_brs(source)
                self.assertEqual([paragraph["text"] for paragraph in tagged.paragraphs], [
                    "First line", "Second line."
                ])
                self.assertTrue(all(candidate["boundary_type"] == "sentence" for candidate in tagged.candidates))
                result = "".join(tagged.parts)
                self.assertEqual(autoposter.brtag(result), result)

    def test_opening_blocks_do_not_duplicate_existing_separators(self):
        for source in (
            '<p>First line</p> \n <div>Second line.</div>',
            'First line<br class="paragraph"> \n <div>Second line.</div>',
            '<div> <p>Second line.</p></div>',
        ):
            with self.subTest(source=source):
                tagged = autoposter.tag_brs(source)
                self.assertEqual(
                    [paragraph["text"] for paragraph in tagged.paragraphs],
                    ["First line", "Second line."] if "First line" in source else ["Second line."],
                )
                result = "".join(tagged.parts)
                self.assertEqual(autoposter.brtag(result), result)


class InsertionPointTests(unittest.IsolatedAsyncioTestCase):
    async def test_decimal_numbers_are_not_sentence_boundaries(self):
        cases = [
            (
                "<p>The measured rate was 0.05 mg/ml. The value was 3.14e-2.</p>",
                ["The measured rate was 0.05 mg/ml.", "The value was 3.14e-2."],
                '<p>The measured rate was 0.05 mg/ml.<br class="sentence">'
                '\n[[[G]]]\n The value was 3.14e-2.<br class="sentence"></p>',
            ),
            (
                "<p>The measured rate was 0.05</p>",
                ["The measured rate was 0.05"],
                '<p>The measured rate was 0.05<br class="sentence">'
                '\n[[[G]]]\n</p>',
            ),
        ]
        for html, expected_sentences, expected_html in cases:
            with self.subTest(html=html):
                placement = {
                    "image_id": "figure-1",
                    "section_id": "Results",
                    "placement_recommended": True,
                    "preferred_boundary": "B1",
                    "candidates": [],
                }
                client = Mock()
                client.__aenter__ = AsyncMock(return_value=client)
                client.__aexit__ = AsyncMock(return_value=None)
                client.responses = Mock(
                    create=AsyncMock(return_value=SimpleNamespace(output_text=json.dumps(placement)))
                )
                page = Mock(locator=Mock(return_value=Mock(inner_html=AsyncMock(return_value=html))))

                with (
                    patch.object(autoposter.openai, "AsyncOpenAI", return_value=client),
                    patch.object(autoposter, "tag_brs", wraps=autoposter.tag_brs) as tag_brs,
                ):
                    result = await autoposter.find_insertion_point(
                        page, "Results", {"description": "A bar chart"}
                    )

                tag_brs.assert_called_once_with(html)
                self.assertEqual(
                    result["text_with_graphic"].replace("\n[[[G]]]\n", ""),
                    autoposter.brtag(html),
                )
                self.assertEqual(
                    [sentence["text"] for sentence in result["paragraphs"][0]["sentences"]],
                    expected_sentences,
                )
                self.assertEqual(result["text_with_graphic"], expected_html)
                source = json.loads(client.responses.create.await_args.kwargs["input"][0]["content"][0]["text"])
                self.assertEqual(
                    [candidate["boundary_type"] for candidate in source["candidates"]],
                    ["sentence"] * len(expected_sentences),
                )

    async def test_returns_parsed_text_and_graphic_marker_at_selected_boundary(self):
        section_text = "Intro sentence. Next sentence.\n\nSecond paragraph."
        placement = {
            "image_id": "figure-1",
            "section_id": "Results",
            "placement_recommended": True,
            "preferred_boundary": "B2",
            "candidates": [],
        }
        client = Mock()
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=None)
        client.responses = Mock(
            create=AsyncMock(
                return_value=SimpleNamespace(output_text=json.dumps(placement))
            )
        )
        locator = Mock(inner_html=AsyncMock(return_value=section_text))
        page = Mock(locator=Mock(return_value=locator))

        with patch.object(autoposter.openai, "AsyncOpenAI", return_value=client):
            result = await autoposter.find_insertion_point(
                page, "Results", {"description": "A bar chart"}
            )

        self.assertEqual(
            result["paragraphs"],
            [
                {
                    "paragraph_index": 1,
                    "text": "Intro sentence. Next sentence.",
                    "character_start": 0,
                    "sentences": [
                        {
                            "sentence_index": 1,
                            "boundary_id": "B1",
                            "text": "Intro sentence.",
                            "character_start": 0,
                            "character_end": 15,
                        },
                        {
                            "sentence_index": 2,
                            "boundary_id": "B2",
                            "text": "Next sentence.",
                            "character_start": 16,
                            "character_end": 30,
                        },
                    ],
                    "character_end": 30,
                },
                {
                    "paragraph_index": 2,
                    "text": "Second paragraph.",
                    "character_start": 32,
                    "sentences": [
                        {
                            "sentence_index": 1,
                            "boundary_id": "B3",
                            "text": "Second paragraph.",
                            "character_start": 32,
                            "character_end": 49,
                        }
                    ],
                    "character_end": 49,
                },
            ],
        )
        self.assertEqual(
            result["text_with_graphic"],
            'Intro sentence.<br class="sentence"> Next sentence.<br class="sentence">'
            '\n[[[G]]]\n\n\nSecond paragraph.<br class="sentence">',
        )

    async def test_unrecommended_placement_has_no_graphic_marker(self):
        placement = {
            "image_id": "figure-1",
            "section_id": "Results",
            "placement_recommended": False,
            "preferred_boundary": None,
            "candidates": [],
        }
        client = Mock()
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=None)
        client.responses = Mock(
            create=AsyncMock(
                return_value=SimpleNamespace(output_text=json.dumps(placement))
            )
        )
        locator = Mock(inner_html=AsyncMock(return_value="One sentence."))
        page = Mock(locator=Mock(return_value=locator))

        with patch.object(autoposter.openai, "AsyncOpenAI", return_value=client):
            result = await autoposter.find_insertion_point(
                page, "Results", {"description": "A bar chart"}
            )

        self.assertIsNone(result["text_with_graphic"])

    async def test_paragraph_boundary_places_marker_after_paragraph(self):
        placement = {
            "image_id": "figure-1",
            "section_id": "Results",
            "placement_recommended": True,
            "preferred_boundary": "B1",
            "candidates": [],
        }
        client = Mock()
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=None)
        client.responses = Mock(
            create=AsyncMock(
                return_value=SimpleNamespace(output_text=json.dumps(placement))
            )
        )
        locator = Mock(inner_html=AsyncMock(return_value="First paragraph.\n\nSecond."))
        page = Mock(locator=Mock(return_value=locator))

        with patch.object(autoposter.openai, "AsyncOpenAI", return_value=client):
            result = await autoposter.find_insertion_point(
                page, "Results", {"description": "A bar chart"}
            )

        self.assertEqual(
            result["text_with_graphic"],
            'First paragraph.<br class="sentence">'
            '\n[[[G]]]\n\n\nSecond.<br class="sentence">',
        )

    async def test_preserves_existing_breaks_and_marks_missing_html_boundaries(self):
        html = (
            '<p>First <em>result.</em><br class="sentence" data-existing="yes">'
            ' Next result.</p><ol><li>One.</li><li>Two!</li></ol>'
            '<p>Last paragraph.</p>'
        )
        placement = {
            "image_id": "figure-1",
            "section_id": "Results",
            "placement_recommended": True,
            "preferred_boundary": "B1",
            "candidates": [],
        }
        client = Mock()
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=None)
        client.responses = Mock(
            create=AsyncMock(return_value=SimpleNamespace(output_text=json.dumps(placement)))
        )
        page = Mock(locator=Mock(return_value=Mock(inner_html=AsyncMock(return_value=html))))

        with patch.object(autoposter.openai, "AsyncOpenAI", return_value=client):
            result = await autoposter.find_insertion_point(
                page, "Results", {"description": "A bar chart"}
            )

        self.assertEqual(
            result["text_with_graphic"],
            '<p>First <em>result.</em><br class="sentence" data-existing="yes">'
            '\n[[[G]]]\n Next result.<br class="sentence"></p>'
            '<ol><li>One.<br class="sentence"></li>'
            '<li>Two!<br class="sentence"></li></ol>'
            '<p>Last paragraph.<br class="sentence"></p>',
        )
        source = json.loads(client.responses.create.await_args.kwargs["input"][0]["content"][0]["text"])
        self.assertEqual(
            {candidate["boundary_type"] for candidate in source["candidates"]},
            {"sentence"},
        )

    async def test_html_source_newlines_do_not_create_boundaries(self):
        html = (
            '<p>The measured rate\nwas unchanged.</p>\n'
            '<p>Next <em>result\nremained</em> stable.</p>'
        )
        placement = {
            "image_id": "figure-1",
            "section_id": "Results",
            "placement_recommended": True,
            "preferred_boundary": "B2",
            "candidates": [],
        }
        client = Mock()
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=None)
        client.responses = Mock(
            create=AsyncMock(return_value=SimpleNamespace(output_text=json.dumps(placement)))
        )
        page = Mock(locator=Mock(return_value=Mock(inner_html=AsyncMock(return_value=html))))

        with patch.object(autoposter.openai, "AsyncOpenAI", return_value=client):
            result = await autoposter.find_insertion_point(
                page, "Results", {"description": "A bar chart"}
            )

        self.assertEqual(
            [paragraph["text"] for paragraph in result["paragraphs"]],
            ["The measured rate was unchanged.", "Next result remained stable."],
        )
        self.assertEqual(
            [sentence["text"] for paragraph in result["paragraphs"] for sentence in paragraph["sentences"]],
            ["The measured rate was unchanged.", "Next result remained stable."],
        )
        self.assertEqual(
            result["text_with_graphic"],
            '<p>The measured rate\nwas unchanged.<br class="sentence"></p>\n'
            '<p>Next <em>result\nremained</em> stable.<br class="sentence">'
            '\n[[[G]]]\n</p>',
        )

    async def test_existing_list_breaks_are_not_duplicated(self):
        html = (
            '<ul><li>One.<br class="sentence"></li><br class="list-item" data-x="1">'
            '</ul><br class="list" data-x="2">'
        )
        placement = {
            "image_id": "figure-1",
            "section_id": "Results",
            "placement_recommended": True,
            "preferred_boundary": "B1",
            "candidates": [],
        }
        client = Mock()
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=None)
        client.responses = Mock(
            create=AsyncMock(return_value=SimpleNamespace(output_text=json.dumps(placement)))
        )
        page = Mock(locator=Mock(return_value=Mock(inner_html=AsyncMock(return_value=html))))

        with patch.object(autoposter.openai, "AsyncOpenAI", return_value=client):
            result = await autoposter.find_insertion_point(
                page, "Results", {"description": "A bar chart"}
            )

        self.assertEqual(
            result["text_with_graphic"],
            '<ul><li>One.<br class="sentence">\n[[[G]]]\n</li>'
            '<br class="list-item" data-x="1"></ul><br class="list" data-x="2">',
        )

    async def test_breaks_are_reused_only_for_their_boundary_type(self):
        cases = [
            (
                'First.<br class="sentence">',
                "B1",
                'First.<br class="sentence">\n[[[G]]]\n',
            ),
            (
                'First.<br class="sentence"><br class="paragraph" data-x="1">',
                "B1",
                'First.<br class="sentence">\n[[[G]]]\n<br class="paragraph" data-x="1">',
            ),
            (
                'First.<br>',
                "B1",
                'First.<br class="sentence">\n[[[G]]]\n<br>',
            ),
        ]
        for html, preferred, expected in cases:
            with self.subTest(html=html, preferred=preferred):
                placement = {
                    "image_id": "figure-1",
                    "section_id": "Results",
                    "placement_recommended": True,
                    "preferred_boundary": preferred,
                    "candidates": [],
                }
                client = Mock()
                client.__aenter__ = AsyncMock(return_value=client)
                client.__aexit__ = AsyncMock(return_value=None)
                client.responses = Mock(
                    create=AsyncMock(return_value=SimpleNamespace(output_text=json.dumps(placement)))
                )
                page = Mock(locator=Mock(return_value=Mock(inner_html=AsyncMock(return_value=html))))

                with patch.object(autoposter.openai, "AsyncOpenAI", return_value=client):
                    result = await autoposter.find_insertion_point(
                        page, "Results", {"description": "A bar chart"}
                    )

                self.assertEqual(result["text_with_graphic"], expected)

    async def test_mismatched_list_breaks_are_preserved(self):
        html = '<ul><li>One.</li><br class="paragraph"></ul><br class="list-item">'
        placement = {
            "image_id": "figure-1",
            "section_id": "Results",
            "placement_recommended": True,
            "preferred_boundary": "B1",
            "candidates": [],
        }
        client = Mock()
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=None)
        client.responses = Mock(
            create=AsyncMock(return_value=SimpleNamespace(output_text=json.dumps(placement)))
        )
        page = Mock(locator=Mock(return_value=Mock(inner_html=AsyncMock(return_value=html))))

        with patch.object(autoposter.openai, "AsyncOpenAI", return_value=client):
            result = await autoposter.find_insertion_point(
                page, "Results", {"description": "A bar chart"}
            )

        self.assertEqual(
            result["text_with_graphic"],
            '<ul><li>One.<br class="sentence">\n[[[G]]]\n</li>'
            '<br class="paragraph"></ul><br class="list-item">',
        )

    async def test_nested_paragraph_and_list_item_have_separate_boundaries(self):
        html = '<ol><li><p><strong>A &amp; B.</strong></p></li></ol>'
        placement = {
            "image_id": "figure-1",
            "section_id": "Results",
            "placement_recommended": True,
            "preferred_boundary": "B1",
            "candidates": [],
        }
        client = Mock()
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=None)
        client.responses = Mock(
            create=AsyncMock(return_value=SimpleNamespace(output_text=json.dumps(placement)))
        )
        page = Mock(locator=Mock(return_value=Mock(inner_html=AsyncMock(return_value=html))))

        with patch.object(autoposter.openai, "AsyncOpenAI", return_value=client):
            result = await autoposter.find_insertion_point(
                page, "Results", {"description": "A bar chart"}
            )

        self.assertEqual(
            result["text_with_graphic"],
            '<ol><li><p><strong>A &amp; B.</strong><br class="sentence">'
            '\n[[[G]]]\n</p>'
            '</li></ol>',
        )
