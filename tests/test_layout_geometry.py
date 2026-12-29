import asyncio
import os
import unittest
from dataclasses import replace
from unittest.mock import AsyncMock, patch

from lxml import html
from pydantic import ValidationError

import posters
from tests import test_layout, test_layout_resizing

ROOT = test_layout_resizing.ROOT
DRAFT = test_layout.DRAFT
GEOMETRY = {
    "scale": 1.0, "header": 0.1, "layout": 0.8,
    "columns": [0.25, 0.5, 0.25], "rows": [0.8, 0.2],
    "vertical": {"pane0": [0.5, 0.5], "pane1": [1.0], "pane2": [1.0]},
    "horizontal": {"pane3": [0.3, 0.3, 0.4]},
}


class GeometryRouteTests(unittest.TestCase):
    setUp = test_layout.LayoutRouteTests.setUp

    def payload(self, geometry: dict | None = None) -> dict:
        return {"pid": 11, "template": "arena", "geometry": geometry or GEOMETRY}

    def test_rejects_non_string_templates(self) -> None:
        for template in (None, 42, [], {}):
            with self.subTest(template=template):
                self.assertEqual(self.client.post(
                    "/layout/geometry", json=self.payload() | {"template": template},
                ).status_code, 422)
        self.store.set_layout_geometry.assert_not_awaited()

    def test_initializes_and_renders_the_stored_template_geometry(self) -> None:
        self.store.set_layout_geometry.return_value = posters.LayoutGeometry.model_validate(GEOMETRY)
        response = self.client.post("/layout/geometry", json=self.payload())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ok": True, "geometry": GEOMETRY})
        uid, pid, template, geometry = self.store.set_layout_geometry.await_args.args
        self.assertEqual((uid, pid, template), (7, 11, "arena"))
        self.assertEqual(geometry.model_dump(), GEOMETRY)
        self.store.get.return_value = replace(DRAFT, layout_geometry={"arena": GEOMETRY})
        document = html.fromstring(self.client.get("/layout/edit").text)
        self.assertEqual(
            document.get_element_by_id("layout").get("data-initial-geometry"),
            geometry.model_dump_json(),
        )
        self.assertTrue(document.xpath('//script[@src="/static/javascript/layout-geometry.js"]'))

    def test_ignores_geometry_from_the_previous_vertical_template_structure(self) -> None:
        previous_geometry = {
            "scale": 1.0, "header": 0.1, "layout": 0.8,
            "columns": [0.25, 0.5, 0.25], "rows": [0.8, 0.2],
            "vertical": {
                "pane0": [0.5, 0.5], "pane1": [1.0], "pane2": [1.0], "pane3": [1.0],
            },
            "horizontal": {"citations-acknowledgements-information-parent": [1 / 3] * 3},
        }
        self.store.get.return_value = replace(
            DRAFT, template="vertical", layout_geometry={"vertical": previous_geometry},
        )
        document = html.fromstring(self.client.get("/layout/edit").text)
        self.assertEqual(document.get_element_by_id("layout").get("data-initial-geometry"), "null")

    def test_accepts_geometry_for_the_current_vertical_template_structure(self) -> None:
        geometry = {
            "scale": 1.0, "header": 0.1, "layout": 0.8,
            "columns": [0.25, 0.5, 0.25], "rows": [0.8, 0.2],
            "vertical": {"pane0": [0.5, 0.5], "pane1": [1.0], "pane2": [0.5, 0.5]},
            "horizontal": {"pane3": [0.5, 0.5]},
        }
        self.store.get.return_value = replace(DRAFT, template="vertical")
        self.store.set_layout_geometry.return_value = posters.LayoutGeometry.model_validate(geometry)
        response = self.client.post(
            "/layout/geometry",
            json={"pid": 11, "template": "vertical", "geometry": geometry},
        )
        self.assertEqual(response.status_code, 200)
        self.store.set_layout_geometry.assert_awaited_once_with(
            7, 11, "vertical", posters.LayoutGeometry.model_validate(geometry),
        )

    def test_reinitializing_stale_geometry_replaces_only_the_stale_baseline(self) -> None:
        previous = {
            "scale": 1.0, "header": 0.1, "layout": 0.8,
            "columns": [0.25, 0.5, 0.25], "rows": [0.8, 0.2],
            "vertical": {
                "pane0": [0.5, 0.5], "pane1": [1.0], "pane2": [1.0], "pane3": [1.0],
            },
            "horizontal": {"citations-acknowledgements-information-parent": [1 / 3] * 3},
        }
        current = {
            "scale": 1.0, "header": 0.1, "layout": 0.8,
            "columns": [0.25, 0.5, 0.25], "rows": [0.8, 0.2],
            "vertical": {"pane0": [0.5, 0.5], "pane1": [1.0], "pane2": [0.5, 0.5]},
            "horizontal": {"pane3": [0.5, 0.5]},
        }
        self.store.get.return_value = replace(
            DRAFT, template="vertical", layout_geometry={"vertical": previous},
        )
        self.store.set_layout_geometry.return_value = posters.LayoutGeometry.model_validate(current)
        response = self.client.post(
            "/layout/geometry",
            json={"pid": 11, "template": "vertical", "geometry": current},
        )
        self.assertEqual(response.status_code, 200)
        self.store.set_layout_geometry.assert_awaited_once_with(
            7, 11, "vertical", posters.LayoutGeometry.model_validate(current),
            replace_stale=posters.LayoutGeometry.model_validate(previous),
        )

    def test_rejects_bad_geometry_identity_ownership_template_and_origin(self) -> None:
        for change in (
            {"scale": 0}, {"scale": 1.1}, {"header": -1}, {"layout": 2},
            {"columns": [0.5, 0.5]}, {"rows": [1.0]}, {"vertical": {}},
            {"horizontal": {"missing": [1.0]}}, {"rows": [0.8, 0.3]},
            {"columns": [True, 0.2, 0.3]},
        ):
            with self.subTest(change=change):
                self.assertEqual(self.client.post(
                    "/layout/geometry", json=self.payload(GEOMETRY | change),
                ).status_code, 422)
        for value in (float("nan"), float("inf")):
            with self.assertRaises(ValidationError):
                posters.LayoutGeometry.model_validate(GEOMETRY | {"columns": [value, 0.3, 0.4]})
        self.assertEqual(self.client.post(
            "/layout/geometry", json=self.payload(), headers={"Origin": "https://elsewhere.test"},
        ).status_code, 403)
        self.uid = None
        self.assertEqual(self.client.post("/layout/geometry", json=self.payload()).status_code, 401)
        self.uid = 7
        self.store.get.return_value = None
        self.assertEqual(self.client.post("/layout/geometry", json=self.payload()).status_code, 404)
        self.store.get.return_value = replace(DRAFT, purchased=True)
        self.assertEqual(self.client.post("/layout/geometry", json=self.payload()).status_code, 409)
        self.store.get.return_value = replace(DRAFT, template="central")
        self.assertEqual(self.client.post("/layout/geometry", json=self.payload()).status_code, 409)
        self.store.set_layout_geometry.assert_not_awaited()

    def test_reports_storage_errors_and_conflicts(self) -> None:
        self.store.set_layout_geometry.return_value = None
        self.assertEqual(self.client.post("/layout/geometry", json=self.payload()).status_code, 409)
        self.store.set_layout_geometry.side_effect = posters.psycopg.OperationalError("offline")
        with self.assertLogs("layout", "ERROR"):
            self.assertEqual(self.client.post("/layout/geometry", json=self.payload()).status_code, 503)


class GeometryStorageTests(unittest.IsolatedAsyncioTestCase):
    async def test_preserves_first_baseline_and_invalidates_owner_cache(self) -> None:
        store = posters.PosterStore()
        connection = AsyncMock()
        connection.execute.return_value.fetchone.return_value = (GEOMETRY,)
        with patch.object(store, "_connect", AsyncMock(return_value=connection)), patch.object(
            store, "invalidate", wraps=store.invalidate,
        ) as invalidate:
            geometry = posters.LayoutGeometry.model_validate(GEOMETRY)
            self.assertEqual(await store.set_layout_geometry(7, 11, "arena", geometry), geometry)
            statement, params = connection.execute.await_args.args
            self.assertIn("poster_access(p.uid, p.pid, %s, TRUE) AND p.pid = %s", statement)
            self.assertIn("coalesce(p.template, 'arena') = %s", statement)
            self.assertIn("NOT EXISTS", statement)
            self.assertIn("(%s::jsonb->'layout-geometry') || CASE", statement)
            self.assertEqual(params[1:], ("arena", None, "arena", 7, 11, "arena", "arena"))
            self.assertEqual(invalidate.call_count, 2)
            connection.execute.return_value.fetchone.return_value = None
            self.assertIsNone(await store.set_layout_geometry(8, 11, "arena", geometry))

    async def test_stale_geometry_replacement_compares_the_old_value_atomically(self) -> None:
        store = posters.PosterStore()
        connection = AsyncMock()
        connection.execute.return_value.fetchone.return_value = (GEOMETRY,)
        previous = posters.LayoutGeometry.model_validate(GEOMETRY)
        with patch.object(store, "_connect", AsyncMock(return_value=connection)):
            await store.set_layout_geometry(
                7, 11, "vertical", previous, replace_stale=previous,
            )
        statement, params = connection.execute.await_args.args
        self.assertIn(
            "p.attributes->'layout-geometry'->%s = %s::jsonb",
            statement,
        )
        self.assertEqual(params[1], "vertical")
        self.assertEqual(params[2].obj, previous.model_dump())
        self.assertEqual(params[3], "vertical")


@unittest.skipUnless(os.environ.get("LAYOUT_TEST_DATABASE_URL"), "Set LAYOUT_TEST_DATABASE_URL for PostgreSQL tests")
class GeometryDatabaseTests(unittest.TestCase):
    setUp = test_layout.LayoutDatabaseTests.setUp

    def test_first_geometry_survives_reinitialization_and_preserves_settings(self) -> None:
        self.connection.execute(
            "INSERT INTO userposter (uid, pid, editor, settings) VALUES (7, %s, 1, %s)",
            (self.pid, posters.Jsonb({"other": True})),
        )
        self.connection.execute(
            "UPDATE poster SET attributes = %s WHERE pid = %s",
            (posters.Jsonb({"font-sizing": {"title": 1.2}}), self.pid),
        )

        async def exercise() -> None:
            geometry = posters.LayoutGeometry.model_validate(GEOMETRY)
            self.assertEqual(await self.store.set_layout_geometry(7, self.pid, "arena", geometry), geometry)
            changed = geometry.model_copy(update={"header": 0.2})
            self.assertEqual(await self.store.set_layout_geometry(7, self.pid, "arena", changed), geometry)
            poster = await self.store.get(7, self.pid)
            self.assertEqual(poster.layout_geometry, {"arena": GEOMETRY})
            self.assertEqual(poster.font_sizing, {"title": 1.2})
            self.assertEqual(self.connection.execute(
                "SELECT settings FROM userposter WHERE uid = 7 AND pid = %s", (self.pid,),
            ).fetchone()[0], {"other": True})
            self.assertIsNone(await self.store.set_layout_geometry(8, self.pid, "arena", geometry))
            self.connection.execute(
                "INSERT INTO purchase VALUES (%s, 7, 10, 'test', now())", (self.pid,),
            )
            self.assertIsNone(await self.store.set_layout_geometry(7, self.pid, "arena", geometry))
        asyncio.run(exercise())


class GeometryBrowserTests(unittest.IsolatedAsyncioTestCase):
    setUp = test_layout.LayoutRouteTests.setUp
    asyncSetUp = test_layout_resizing.SizingBrowserTests.asyncSetUp
    editor = test_layout_resizing.SizingBrowserTests.editor
    geometry = test_layout_resizing.SizingBrowserTests.geometry
    drag = test_layout_resizing.SizingBrowserTests.drag

    async def test_alternate_columns_fill_layout_in_preview_and_editor(self) -> None:
        await self.editor("alternate", read_only=True)

        async def assert_columns_fill_layout() -> None:
            edges = await self.page.evaluate("""() => {
                const rect = id => document.getElementById(id).getBoundingClientRect();
                return [rect("layout").left, rect("layout").right,
                    rect("pane0").left, rect("pane1").right, rect("pane2").right];
            }""")
            self.assertAlmostEqual(edges[0], edges[2], delta=0.1)
            self.assertAlmostEqual(edges[1], edges[3], delta=0.1)
            self.assertAlmostEqual(edges[1], edges[4], delta=0.1)

        await assert_columns_fill_layout()
        await self.load("alternate")
        await assert_columns_fill_layout()
        initial = await self.page.evaluate("geometryRequests[0].data.geometry")
        self.store.get.return_value = replace(DRAFT, template="alternate")
        self.store.set_layout_geometry.return_value = posters.LayoutGeometry.model_validate(initial)
        response = self.client.post("/layout/geometry", json={
            "pid": 11, "template": "alternate", "geometry": initial,
        })
        self.assertEqual(response.status_code, 200, response.text)
        invalid = initial | {"columns": [0.25, 0.5, 0.25]}
        self.assertEqual(self.client.post("/layout/geometry", json={
            "pid": 11, "template": "alternate", "geometry": invalid,
        }).status_code, 422)
        await self.load("alternate", initial=initial, purchased=True)
        await assert_columns_fill_layout()

    async def test_alternate_resize_restores_column_and_bottom_positions(self) -> None:
        await self.load("alternate")
        initial = await self.page.evaluate("geometryRequests[0].data.geometry")
        before = await self.all_areas()
        await self.page.locator("[data-resize='left'] .resize-toggle").focus()
        await self.page.keyboard.press("Shift+ArrowRight")
        await self.page.locator("[data-resize='bottom'] .resize-toggle").focus()
        await self.page.keyboard.press("Shift+ArrowUp")
        await self.page.wait_for_function(
            "geometryRequests.some(request => request.url === '/layout/sizing')",
        )
        sizing = await self.page.evaluate(
            "geometryRequests.filter(request => request.url === '/layout/sizing').at(-1).data.sizing",
        )
        after = await self.all_areas()
        self.assertGreater(after["pane0"][0], before["pane0"][0])
        self.assertGreater(after["pane2"][1], before["pane2"][1])
        self.store.get.return_value = replace(DRAFT, template="alternate")
        self.store.set_layout_sizing.return_value = True
        response = self.client.post("/layout/sizing", json={
            "pid": 11, "template": "alternate", "sizing": sizing,
        })
        self.assertEqual(response.status_code, 200, response.text)
        await self.load("alternate", initial=initial, sizing=sizing)
        restored = await self.all_areas()
        for pane in ("pane0", "pane1", "pane2"):
            for actual, expected in zip(restored[pane], after[pane]):
                self.assertAlmostEqual(actual, expected, delta=0.1)

    async def load(
        self, template: str = "arena", initial: dict | None = None,
        sizing: dict | None = None, edited: bool = False, print_render: bool = False,
        purchased: bool = False,
    ) -> None:
        await self.page.goto("about:blank")
        await self.editor(template)
        self.errors = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        await self.page.evaluate("""({initial, sizing, edited, printRender, purchased}) => {
            if (printRender) document.body.dataset.printRender = "true";
            if (purchased) document.body.dataset.purchased = "true";
            const layout = document.getElementById('layout');
            layout.dataset.initialGeometry = JSON.stringify(initial);
            if (sizing) layout.dataset.resizeSettings = JSON.stringify(sizing);
            if (edited) {
                document.getElementById('poster-canvas').style.setProperty('--sections-font-scale', 1.5);
                document.getElementById('poster-canvas').style.setProperty('--title-font-scale', 1.5);
                document.getElementById('title').textContent = 'A longer title '.repeat(5);
                document.querySelector('#results .content').textContent = 'More findings '.repeat(1000);
            }
            window.geometryRequests = [];
            window.fetch = async (url, options) => {
                const data = JSON.parse(options.body);
                geometryRequests.push({url, data});
                return {ok: true, json: async () => ({ok: true, geometry: data.geometry})};
            };
        }""", {"initial": initial, "sizing": sizing, "edited": edited,
               "printRender": print_render, "purchased": purchased})
        await self.page.add_script_tag(path=str(ROOT / "static/javascript/layout-geometry.js"))
        await self.page.evaluate("window.posterGeometryReady")
        await self.page.add_script_tag(path=str(ROOT / "static/javascript/layout-resize.js"))
        await self.page.evaluate("window.posterSizingReady")
        if not print_render and not purchased:
            await self.page.wait_for_function("document.querySelector('.resize-overlay')")
        await self.page.wait_for_timeout(50)
        self.assertEqual(self.errors, [])

    async def test_purchased_layout_restores_geometry_without_writes_or_resize_handles(self) -> None:
        await self.load()
        initial = await self.page.evaluate("geometryRequests[0].data.geometry")
        expected = await self.all_areas()
        await self.load(initial=initial, purchased=True)
        self.assertEqual(await self.page.evaluate("geometryRequests"), [])
        self.assertEqual(await self.page.locator(".resize-overlay").count(), 0)
        self.assertEqual(await self.all_areas(), expected)
        await self.load(purchased=True)
        self.assertEqual(await self.page.evaluate("geometryRequests"), [])
        self.assertEqual(await self.page.locator(".resize-overlay").count(), 0)

    async def all_areas(self) -> dict:
        return await self.page.locator("#poster-header, #layout, #layout .pane, #layout .section, #layout .section-parent").evaluate_all(
            """elements => Object.fromEntries(elements.map(element => {
                const style = getComputedStyle(element);
                return [element.id, [parseFloat(style.width), parseFloat(style.height)]];
            }))""",
        )

    async def test_header_fits_both_font_sizes_and_restored_geometry(self) -> None:
        await self.load()
        initial = await self.page.evaluate("geometryRequests[0].data.geometry")
        await self.page.evaluate("""() => {
            document.getElementById('title').textContent = 'A detailed poster title '.repeat(5);
            document.getElementById('authors').textContent = 'Author and affiliation '.repeat(6);
        }""")
        await self.page.add_script_tag(path=str(ROOT / "static/javascript/layout-font-sizing.js"))

        async def assert_header_fits() -> float:
            actual, natural, contained, bottom_space, rem, padding, margin = await self.page.locator("#poster-header").evaluate("""header => {
                const bounds = header.getBoundingClientRect();
                const oldHeight = header.style.height;
                header.style.height = 'auto';
                const natural = header.getBoundingClientRect().height;
                header.style.height = oldHeight;
                const contained = [...header.children].every(child => {
                    const rect = child.getBoundingClientRect();
                    return rect.top >= bounds.top - 0.1 && rect.bottom <= bounds.bottom + 0.1;
                });
                const authors = header.querySelector('#authors');
                const authorsBounds = authors.getBoundingClientRect();
                const scale = bounds.width / parseFloat(getComputedStyle(header).width);
                return [bounds.height, natural, contained, (bounds.bottom - authorsBounds.bottom) / scale,
                    parseFloat(getComputedStyle(document.documentElement).fontSize),
                    parseFloat(getComputedStyle(header).paddingBottom),
                    parseFloat(getComputedStyle(authors).marginBottom)];
            }""")
            self.assertAlmostEqual(actual, natural, delta=0.1)
            self.assertTrue(contained)
            self.assertAlmostEqual(bottom_space, 3 * rem, delta=0.1)
            self.assertAlmostEqual(padding, rem, delta=0.1)
            self.assertAlmostEqual(margin, 2 * rem, delta=0.1)
            return actual

        heights = []
        for target, value in (("title", 125), ("authors", 125), ("title", 75), ("authors", 75)):
            await self.page.locator("#font-sizing").evaluate("""(select, target) => {
                select.value = target;
                select.dispatchEvent(new Event('change', {bubbles: true}));
            }""", target)
            await self.page.locator("#font-size").evaluate("""(slider, value) => {
                slider.value = value;
                slider.dispatchEvent(new Event('input', {bubbles: true}));
            }""", value)
            heights.append(await assert_header_fits())
        self.assertGreater(heights[1], heights[0])
        self.assertGreater(heights[0], heights[2])
        self.assertGreater(heights[2], heights[3])

        await self.load(initial=initial, edited=True)
        await assert_header_fits()
        await self.page.emulate_media(media="print")
        await assert_header_fits()

    async def test_geometry_rebalances_authors_after_canvas_resize(self) -> None:
        await self.load()
        await self.page.evaluate("""() => {
            const header = document.getElementById("poster-header");
            const authors = document.getElementById("authors");
            header.style.width = "390px";
            authors.style.cssText = "width:100%; font:20px/1.4 monospace";
            authors.innerHTML = Array(6).fill('<span class="poster-author">Person</span>').join(", ");
            const canvas = document.getElementById("poster-canvas");
            canvas.style.width = `${canvas.clientWidth + 10}px`;
        }""")
        await self.page.wait_for_function(
            "document.getElementById('authors').style.width !== '100%'",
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

    async def test_bottom_gutter_matches_header_gap_with_saved_geometry_and_canvas_resize(self) -> None:
        for template in posters.TEMPLATES:
            with self.subTest(template=template):
                await self.load(template)
                initial = await self.page.evaluate("geometryRequests[0].data.geometry")
                for factor in (0.9, 1.05):
                    with self.subTest(saved_layout_factor=factor):
                        await self.load(template, initial=initial | {"layout": initial["layout"] * factor})
                        for height_delta, zoom in ((0, "100"), (500, "50")):
                            await self.page.evaluate("""({delta, zoom}) => {
                                const canvas = document.getElementById('poster-canvas');
                                canvas.style.height = `${parseFloat(canvas.style.height) + delta}px`;
                                const slider = document.getElementById('poster-zoom');
                                slider.value = zoom;
                                slider.dispatchEvent(new Event('input'));
                            }""", {"delta": height_delta, "zoom": zoom})
                            await self.page.wait_for_timeout(100)
                            gaps = await self.page.evaluate("""() => {
                                const rect = id => document.getElementById(id).getBoundingClientRect();
                                const content = rect('poster-content');
                                const header = rect('poster-header');
                                const layout = rect('layout');
                                const paneBottom = Math.max(...[...document.querySelectorAll('#layout > .pane')]
                                    .map(pane => pane.getBoundingClientRect().bottom));
                                return {top: layout.top - header.bottom, bottom: content.bottom - layout.bottom,
                                    paneBottom: layout.bottom - paneBottom};
                            }""")
                            self.assertGreater(gaps["top"], 0)
                            self.assertAlmostEqual(gaps["bottom"], gaps["top"], delta=0.1)
                            self.assertAlmostEqual(gaps["paneBottom"], 0, delta=0.1)

    async def test_new_vertical_boundaries_restore_with_fixed_geometry_and_print(self) -> None:
        for template, handle, target in (
            ("central", "conclusions", "conclusions"),
            ("vertical", "bottom", "pane3"),
        ):
            with self.subTest(template=template):
                await self.load(template)
                initial = await self.page.evaluate("geometryRequests[0].data.geometry")
                before = await self.all_areas()
                await self.drag(handle, y=10000 if template == "central" else -10000)
                await self.page.wait_for_function("geometryRequests.some(request => request.data.sizing)")
                sizing = await self.page.evaluate(
                    "geometryRequests.find(request => request.data.sizing).data.sizing",
                )
                resized = await self.all_areas()
                self.assertNotEqual(resized[target][1], before[target][1])
                for print_render in (False, True):
                    await self.load(template, initial=initial, sizing=sizing, print_render=print_render)
                    restored = await self.all_areas()
                    self.assertAlmostEqual(restored[target][1], resized[target][1], delta=0.1)

    async def test_vertical_conclusions_information_divider_resizes_and_restores(self) -> None:
        await self.load("vertical")
        initial = await self.page.evaluate("geometryRequests[0].data.geometry")
        await self.page.evaluate("""() => {
            document.querySelector('#information > .content').insertAdjacentHTML(
                'beforebegin', '<div class="additional-information-qr"><img alt="QR code"></div>');
        }""")
        qr = self.page.locator("#information .additional-information-qr")
        qr_before = await qr.bounding_box()
        before = await self.all_areas()
        toggle = self.page.locator("[data-resize='conclusions'] .resize-toggle")
        self.assertEqual(await toggle.get_attribute("aria-label"),
                         "Resize conclusions and information height")
        await toggle.scroll_into_view_if_needed()
        await toggle.click()
        handle = self.page.locator("#resize-conclusions")
        box = await handle.bounding_box()
        x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        await self.page.mouse.move(x, y)
        await self.page.mouse.down()
        await self.page.mouse.move(x, y + 100, steps=5)
        await self.page.mouse.up()
        await self.page.wait_for_function("geometryRequests.some(request => request.data.sizing)")
        sizing = await self.page.evaluate(
            "geometryRequests.find(request => request.data.sizing).data.sizing",
        )
        resized = await self.all_areas()
        qr_after = await qr.bounding_box()
        self.assertGreater(resized["conclusions"][1], before["conclusions"][1])
        self.assertLess(resized["information"][1], before["information"][1])
        self.assertLess(qr_after["height"], qr_before["height"])
        self.assertIsNotNone(sizing["conclusions"])
        await toggle.focus()
        await self.page.keyboard.press("Home")
        qr_grown = await qr.bounding_box()
        self.assertGreater(qr_grown["height"], qr_after["height"])
        for print_render in (False, True):
            await self.load("vertical", initial=initial, sizing=sizing, print_render=print_render)
            restored = await self.all_areas()
            for section in ("conclusions", "information"):
                self.assertAlmostEqual(restored[section][1], resized[section][1], delta=0.1)

    async def test_central_conclusions_divider_still_responds_to_keyboard(self) -> None:
        await self.load("central")
        before = await self.all_areas()
        toggle = self.page.locator("[data-resize='conclusions'] .resize-toggle")
        self.assertEqual(await toggle.get_attribute("aria-label"),
                         "Resize conclusions and citations height")
        await toggle.focus()
        await self.page.keyboard.press("End")
        await self.page.wait_for_function("geometryRequests.some(request => request.data.sizing)")
        after = await self.all_areas()
        self.assertGreater(after["conclusions"][1], before["conclusions"][1])

    async def test_initial_geometry_does_not_change_with_section_content_or_font_size(self) -> None:
        for template in posters.TEMPLATES:
            with self.subTest(template=template):
                await self.load(template)
                before = await self.all_areas()
                await self.page.evaluate("""() => {
                    for (const element of document.querySelectorAll('#layout .content')) {
                        element.textContent = 'Additional scientific observations. '.repeat(1000);
                    }
                    document.getElementById('poster-canvas').style.setProperty('--sections-font-scale', 1.5);
                    document.getElementById('poster-canvas').dispatchEvent(new Event('poster-font-size'));
                }""")
                await self.page.wait_for_timeout(150)
                self.assertEqual(await self.all_areas(), before)
                self.assertTrue(await self.page.locator("#results").evaluate(
                    "element => element.scrollHeight > element.clientHeight && getComputedStyle(element).overflowY === 'scroll'",
                ))
                self.assertEqual(await self.page.evaluate("geometryRequests.length"), 1)
                self.store.get.return_value = replace(DRAFT, template=template)
                measured = await self.page.evaluate("geometryRequests[0].data.geometry")
                self.store.set_layout_geometry.return_value = posters.LayoutGeometry.model_validate(measured)
                response = self.client.post("/layout/geometry", json={
                    "pid": 11, "template": template, "geometry": measured,
                })
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(self.errors, [])

    async def test_overflowing_sections_scroll_without_changing_geometry(self) -> None:
        for template in posters.TEMPLATES:
            with self.subTest(template=template):
                await self.load(template)
                before = await self.all_areas()
                for colored_headers in (False, True):
                    await self.page.locator("body").evaluate(
                        """(body, enabled) => {
                            body.classList.toggle("colored-poster-header", enabled);
                            body.classList.toggle("colored-section-headers", enabled);
                        }""", colored_headers,
                    )
                    selectors = ["#results", "#methods"]
                    if await self.page.locator(".pane.horizontal .section").count():
                        selectors.append(".pane.horizontal .section")
                    for selector in selectors:
                        with self.subTest(colored_headers=colored_headers, section=selector):
                            section = self.page.locator(selector).first
                            result = await section.evaluate("""section => {
                                section.querySelector(".content").innerHTML =
                                    "<p>Scientific observations.</p>".repeat(1000)
                                    + "<p>End of section</p>";
                                section.scrollTop = section.scrollHeight;
                                return {
                                    overflow: getComputedStyle(section).overflowY,
                                    clientHeight: section.clientHeight,
                                    scrollHeight: section.scrollHeight,
                                    scrollTop: section.scrollTop,
                                };
                            }""")
                            self.assertEqual(result["overflow"], "scroll")
                            self.assertGreater(result["scrollHeight"], result["clientHeight"])
                            self.assertGreater(result["scrollTop"], 0)
                            self.assertAlmostEqual(
                                result["scrollTop"] + result["clientHeight"],
                                result["scrollHeight"], delta=1,
                            )
                self.assertEqual(await self.all_areas(), before)
                await self.page.emulate_media(media="print")
                self.assertEqual(
                    await self.page.locator("#results").evaluate(
                        "section => getComputedStyle(section).overflowY",
                    ),
                    "hidden",
                )
                await self.page.emulate_media(media="screen")

    async def test_reopening_restores_baseline_and_manual_resizing_still_works(self) -> None:
        for template in posters.TEMPLATES:
            with self.subTest(template=template):
                await self.load(template)
                initial = await self.page.evaluate("geometryRequests[0].data.geometry")
                await self.load(template, initial=initial, edited=True)
                before = await self.all_areas()
                await self.load(template, initial=initial, edited=True)
                self.assertEqual(await self.all_areas(), before)
                self.assertEqual(await self.page.evaluate("geometryRequests.length"), 0)
                first, second = (
                    ("abstract", "introduction") if template == "arena-abstract"
                    else ("introduction", "methods")
                )
                await self.drag(first, y=10000)
                current = await self.geometry()
                self.assertAlmostEqual(
                    current[first]["height"] / (current[first]["height"] + current[second]["height"]),
                    0.75, delta=0.001,
                )
                await self.page.wait_for_timeout(350)
                sizing = await self.page.evaluate("geometryRequests.at(-1).data.sizing")
                resized = await self.all_areas()
                await self.load(template, initial=initial, sizing=sizing, edited=True)
                self.assertEqual(await self.all_areas(), resized)

    async def test_storage_failure_is_visible_without_releasing_fixed_areas(self) -> None:
        await self.load()
        await self.page.goto("about:blank")
        await self.editor()
        await self.page.evaluate("""() => {
            window.fetch = async () => ({ok: false, json: async () => ({detail: 'Storage unavailable'})});
        }""")
        await self.page.add_script_tag(path=str(ROOT / "static/javascript/layout-geometry.js"))
        await self.page.evaluate("window.posterGeometryReady")
        self.assertIn("Storage unavailable", await self.page.locator("#content-save-status").inner_text())
        self.assertEqual(await self.page.locator("#poster-content").get_attribute("data-fixed-geometry"), "true")

    async def test_manual_columns_bottom_and_sections_keep_their_adjustments_after_edits(self) -> None:
        await self.load()
        initial = await self.geometry()
        await self.drag("left", x=initial["layout"]["width"] * 0.1)
        await self.drag("bottom", y=-initial["layout"]["height"] * 0.1)
        await self.drag("pane3-0", x=-10000)
        before = await self.all_areas()
        await self.page.evaluate("""() => {
            document.querySelector('#citations .content').textContent = 'References '.repeat(1000);
            document.getElementById('poster-canvas').style.setProperty('--sections-font-scale', 1.5);
            document.getElementById('poster-canvas').dispatchEvent(new Event('poster-font-size'));
        }""")
        await self.page.wait_for_timeout(150)
        self.assertEqual(await self.all_areas(), before)
        geometry = await self.geometry()
        self.assertAlmostEqual(
            (geometry["pane0"]["width"] - initial["pane0"]["width"]) / geometry["layout"]["width"],
            0.1, delta=0.001,
        )
        self.assertAlmostEqual(geometry["citations"]["width"] / geometry["layout"]["width"], 0.2, delta=0.001)
        self.assertEqual(self.errors, [])
