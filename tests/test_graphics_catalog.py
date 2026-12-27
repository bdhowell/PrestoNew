import unittest
import asyncio
import base64
import os
import tempfile
from dataclasses import replace
from unittest.mock import AsyncMock, Mock, patch

import cv2
import numpy
import psycopg

import content
import graphics
from tests.test_layout import DRAFT, LayoutDatabaseTests, LayoutRouteTests


class GraphicsSelectionTests(unittest.TestCase):
    def test_legibility_threshold_is_configurable_and_inclusive(self) -> None:
        with patch.dict(os.environ, {"DIAGRAM_LEGIBILITY_THRESHOLD": "0.8"}):
            with patch.object(content.processing, "image_legibility_score", return_value=0.8):
                result = graphics.image_legibility(b"image", "image/png")
        self.assertEqual(result, {
            "score": 0.8, "threshold": 0.8, "below_threshold": False,
        })
        with patch.dict(os.environ, {"DIAGRAM_LEGIBILITY_THRESHOLD": "0.9"}):
            with patch.object(content.processing, "image_legibility_score", return_value=0.8):
                result = graphics.image_legibility(b"image", "image/png")
        self.assertTrue(result["below_threshold"])
        for value in ("nan", "1.1"):
            with self.subTest(value=value), patch.dict(
                os.environ, {"DIAGRAM_LEGIBILITY_THRESHOLD": value},
            ):
                with self.assertRaises(ValueError):
                    graphics.legibility_threshold()

    def test_complexity_matches_canny_formula_and_threshold(self) -> None:
        image = numpy.random.default_rng(42).integers(0, 256, (150, 200), dtype=numpy.uint8)
        success, encoded = cv2.imencode(".png", image)
        self.assertTrue(success)
        edges = cv2.Canny(cv2.GaussianBlur(image, (3, 3), 0), 50, 150)
        expected = numpy.count_nonzero(edges) / image.size / (image.size / 10000) ** 0.15
        with patch.dict(os.environ, {"IMAGE_COMPLEXITY_THRESHOLD": str(expected),
                                    "IMAGE_COMPLEXITY_PENALTY_POWER": "0.15"}):
            result = graphics.image_complexity(encoded.tobytes())
            self.assertAlmostEqual(result["score"], expected)
            self.assertFalse(result["too_complex"])
        with patch.dict(os.environ, {"IMAGE_COMPLEXITY_THRESHOLD": str(expected / 2)}):
            self.assertTrue(graphics.image_complexity(encoded.tobytes())["too_complex"])

    def test_complexity_accepts_jpeg_and_rejects_bad_inputs(self) -> None:
        success, encoded = cv2.imencode(".jpg", numpy.zeros((20, 20), dtype=numpy.uint8))
        self.assertTrue(success)
        self.assertEqual(graphics.image_complexity(encoded.tobytes())["score"], 0)
        success, encoded = cv2.imencode(".tiff", numpy.zeros((20, 20), dtype=numpy.uint8))
        self.assertTrue(success)
        self.assertEqual(graphics.image_complexity(encoded.tobytes())["score"], 0)
        with self.assertRaises(ValueError):
            graphics.image_complexity(b"not an image")
        for key, value in (("IMAGE_COMPLEXITY_THRESHOLD", "nan"),
                           ("IMAGE_COMPLEXITY_THRESHOLD", "1.1"),
                           ("IMAGE_COMPLEXITY_PENALTY_POWER", "-1")):
            with self.subTest(key=key, value=value), patch.dict(os.environ, {key: value}):
                with self.assertRaises(ValueError):
                    graphics.image_complexity(encoded.tobytes())

    def test_math_only_sections_keep_source_order(self) -> None:
        items = [
            content.GraphicSource(1, "image.png"),
            content.GraphicSource(2, "formula.png", type="math"),
            content.GraphicSource(3, "qr.png", kind="qrcode", type="math"),
            content.GraphicSource(4, "formula2.png", type="math"),
        ]
        for section in ("abstract", "introduction", "conclusion"):
            with self.subTest(section=section):
                self.assertEqual([item.sid for item in graphics.suitable_graphics(section, items)], [2, 4])

    def test_assessed_sections_order_by_type_then_section_rating(self) -> None:
        items = [
            content.GraphicSource(1, "low.png", assessments={"results": {"rating": "weakly"}}),
            content.GraphicSource(2, "high.png", assessments={"results": {"rating": "highly"}}),
            content.GraphicSource(
                3, "other.svg", type="svg",
                assessments={"materials and methods": {"rating": "significantly"}},
            ),
            content.GraphicSource(4, "unrated.png"),
            content.GraphicSource(5, "qr.png", kind="qrcode"),
            content.GraphicSource(6, "unknown", type="unsupported"),
        ]
        self.assertEqual([item.sid for item in graphics.suitable_graphics("results", items)], [3, 2])
        self.assertEqual([item.sid for item in graphics.suitable_graphics("materials and methods", items)], [3, 2])

    def test_restricted_sections_are_rejected(self) -> None:
        for section in ("additional information", "literature cited", "acknowledgements", "title"):
            with self.subTest(section=section), self.assertRaises(ValueError):
                graphics.suitable_graphics(section, [])

    def test_graphic_is_rebuilt_from_owned_source_and_round_trips(self) -> None:
        source = content.GraphicSource(21, '<chart>.png')
        value = (
            '<p>Before</p><span class="graphic" data-sid="21" data-type="png" '
            'data-width="320" data-placement="left"><img src="https://evil.test/image" '
            'onerror="alert(1)"></span><p>After</p>'
        )
        result = graphics.clean_section(value, sources=[source], section="results")
        self.assertIn('src="/layout/source?sid=21"', result)
        self.assertIn('alt="&lt;chart&gt;.png"', result)
        self.assertIn('contenteditable="false" draggable="true"', result)
        self.assertIn('draggable="false"></span>', result)
        self.assertIn('data-placement="left"', result)
        self.assertNotIn("evil.test", result)
        self.assertNotIn("onerror", result)
        self.assertEqual(graphics.clean_section(result), result)

    def test_legacy_placements_are_rejected(self) -> None:
        for placement in ("free", "top-left", "left-middle", "bottom-right"):
            with self.subTest(placement=placement), self.assertRaises(ValueError):
                graphics.clean_section(
                    f'<span class="graphic" data-sid="21" data-type="png" '
                    f'data-placement="{placement}"></span>'
                )

    def test_editor_divs_around_graphic_remain_blocks_without_attributes(self) -> None:
        source = content.GraphicSource(21, "chart.png")
        value = (
            '<div>Before</div><div onclick="alert(1)"><div>'
            '<span class="graphic" data-sid="21" data-type="png"></span>'
            '</div></div><div>After</div>'
        )
        result = graphics.clean_section(value, sources=[source], section="results")
        self.assertTrue(result.startswith('<div>Before</div><div><div><span class="graphic"'))
        self.assertTrue(result.endswith('</span></div></div><div>After</div>'))
        self.assertNotIn("onclick", result)
        self.assertEqual(graphics.clean_section(result), result)

    def test_editor_divs_without_graphics_remain_blocks(self) -> None:
        self.assertEqual(
            graphics.clean_section('<div>First</div><div onclick="alert(1)">Second</div>'),
            "<div>First</div><div>Second</div>",
        )

    def test_rejects_graphics_from_another_poster_or_wrong_section(self) -> None:
        value = '<span class="graphic" data-sid="21" data-type="png"></span>'
        with self.assertRaises(ValueError):
            graphics.clean_section(value, sources=[], section="results")
        with self.assertRaises(ValueError):
            graphics.clean_section(value, sources=[content.GraphicSource(21, "a.png")],
                                   section="introduction")

    def test_math_uses_source_expressions_not_submitted_markup(self) -> None:
        value = (
            '<span class="graphic" data-sid="21" data-type="math">'
            '<span class="graphic-math">forged</span></span>'
        )
        source = content.GraphicSource(21, "formula.png", type="math", math_expressions=[r"x < y"])
        result = graphics.clean_section(value, sources=[source], section="abstract")
        self.assertIn(r'\[x &lt; y\]', result)
        self.assertNotIn("forged", result)
        self.assertEqual(graphics.clean_section(result), result)

    def test_math_graphic_font_size_survives_cleaning_and_rejects_invalid_values(self) -> None:
        source = content.GraphicSource(21, "formula.png", type="math", math_expressions=["x^2"])
        value = ('<span class="graphic" data-sid="21" data-type="math" '
                 'data-width="120" data-height="60" data-math-font-size="24.125"></span>')
        result = graphics.clean_section(value, sources=[source], section="abstract")
        self.assertIn('data-math-font-size="24.125"', result)
        self.assertIn("font-size:24.125px", result)
        self.assertEqual(graphics.clean_section(result), result)
        for invalid in ("0", "-1", "10000.1", "1e2", "1; color:red", "0.0000001"):
            with self.subTest(font_size=invalid), self.assertRaises(ValueError):
                graphics.clean_section(value.replace("24.125", invalid))

    def test_qr_is_scannable_and_rejects_non_http_urls(self) -> None:
        png = graphics.qr_png("https://example.test/subject?q=poster")
        image = cv2.imdecode(numpy.frombuffer(png, dtype=numpy.uint8), cv2.IMREAD_GRAYSCALE)
        decoded, _, _ = cv2.QRCodeDetector().detectAndDecode(image)
        self.assertEqual(decoded, "https://example.test/subject?q=poster")
        for value in (
            "javascript:alert(1)",
            "https://user:pass@example.test",
            "https://bad host/",
            "https://example.test:abc/",
            "https://example.test:99999/",
            "",
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                graphics.qr_png(value)

    def test_review_qr_encodes_visible_text_without_the_generated_heading(self) -> None:
        for value, expected in (
            ("<h2>(Additional Information QR code)</h2><p>https://example.test</p>",
             "https://example.test"),
            ("<h2>(Additional Information QR code)</h2><p>Visit our lab</p>", "Visit our lab"),
        ):
            with self.subTest(value=value):
                markup = graphics.additional_information_qr(value)
                data = markup.split("base64,", 1)[1].split('"', 1)[0]
                image = cv2.imdecode(
                    numpy.frombuffer(base64.b64decode(data), dtype=numpy.uint8),
                    cv2.IMREAD_GRAYSCALE,
                )
                decoded, _, _ = cv2.QRCodeDetector().detectAndDecode(image)
                self.assertEqual(decoded, expected)
        self.assertEqual(
            graphics.additional_information_qr(
                "<h2>(Additional Information QR code)</h2><p> </p>",
            ),
            "",
        )
        markup = graphics.additional_information_qr(
            "<h2>Visit us</h2><p>https://example.test</p>",
        )
        data = markup.split("base64,", 1)[1].split('"', 1)[0]
        image = cv2.imdecode(
            numpy.frombuffer(base64.b64decode(data), dtype=numpy.uint8),
            cv2.IMREAD_GRAYSCALE,
        )
        decoded, _, _ = cv2.QRCodeDetector().detectAndDecode(image)
        self.assertEqual(decoded, "Visit us\n\nhttps://example.test")

    def test_qr_replacement_preserves_text_and_other_graphics(self) -> None:
        section = '<p>Contact us</p>' + graphics.replace_qr("", 8) + "<p>More details</p>"
        result = graphics.replace_qr(section, 9)
        self.assertIn("<p>Contact us</p>", result)
        self.assertIn("<p>More details</p>", result)
        self.assertNotIn('data-sid="8"', result)
        self.assertEqual(graphics.graphic_ids(result), {9})
        self.assertIn('contenteditable="false" draggable="true"', result)
        self.assertEqual(graphics.clean_section(result), result)

    def test_qr_replacement_stays_at_original_position(self) -> None:
        section = (
            '<p>Before '
            '<span class="graphic" contenteditable="false" draggable="true" data-sid="8" '
            'data-type="qrcode" data-placement="center" data-width="240" '
            'style="width:240px"><img src="/layout/source?sid=8" alt="QR code" '
            'draggable="false"></span> after</p>'
        )
        result = graphics.replace_qr(section, 9)
        self.assertIn("<p>Before ", result)
        self.assertIn('data-sid="9"', result)
        self.assertIn(" after</p>", result)
        self.assertLess(result.index('data-sid="9"'), result.index(" after"))

    def test_qr_replacement_removes_duplicate_markers_and_preserves_tails(self) -> None:
        section = (
            '<p>First '
            '<span class="graphic" data-sid="8" data-type="qrcode" data-width="240">'
            '<img src="/layout/source?sid=8"></span> middle '
            '<span class="graphic" data-sid="8" data-type="qrcode" data-width="240">'
            '<img src="/layout/source?sid=8"></span> last</p>'
        )
        result = graphics.replace_qr(section, 9)
        self.assertEqual(graphics.graphic_ids(result), {9})
        self.assertIn(" middle ", result)
        self.assertIn(" last", result)


class GraphicsCatalogRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        LayoutRouteTests.setUp(self)
        self.store.invalidate = Mock()
        self.sources = AsyncMock()
        self.sources.graphic_sources.return_value = [
            content.GraphicSource(21, "formula.png", type="math", math_expressions=["x^2"]),
            content.GraphicSource(
                22, "chart.png", assessments={"results": {"rating": "highly"}}, complexity=0.8,
            ),
        ]
        mocked = patch.object(content, "store", return_value=self.sources)
        mocked.start()
        self.addCleanup(mocked.stop)

    def test_catalog_is_owner_scoped_and_filtered(self) -> None:
        response = self.client.get("/layout/graphics", params={"pid": 11, "section": "introduction"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "private, no-store")
        self.assertEqual([item["sid"] for item in response.json()["graphics"]], [21])
        self.assertEqual(response.json()["graphics"][0]["math_expressions"], ["x^2"])
        self.store.get.assert_awaited_once_with(7, 11)
        self.sources.graphic_sources.assert_awaited_once_with(
            7, 11, include_stale_assessments=True,
        )

    def test_formula_with_latex_is_offered_however_complex_its_image(self) -> None:
        self.sources.graphic_sources.return_value = [
            content.GraphicSource(21, "formula.png", type="math", math_expressions=["x^2"], complexity=0.9),
            content.GraphicSource(
                22, "chart.png", assessments={"introduction": {"rating": "highly"}}, complexity=0.9,
            ),
        ]
        response = self.client.get("/layout/graphics", params={"pid": 11, "section": "introduction"})
        self.assertEqual([item["sid"] for item in response.json()["graphics"]], [21])

    def test_catalog_keeps_previously_eligible_images_and_marks_stale_assessments(self) -> None:
        self.sources.graphic_sources.return_value = [
            content.GraphicSource(
                22, "chart.png", assessments={"results": {"rating": "highly"}},
                stale_assessments=["results"], complexity=0.1,
            ),
            content.GraphicSource(
                23, "weak.png", assessments={"results": {"rating": "weakly"}},
                stale_assessments=["results"], complexity=0.1,
            ),
            content.GraphicSource(24, "unassessed.png"),
        ]
        response = self.client.get("/layout/graphics", params={"pid": 11, "section": "results"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual([item["sid"] for item in response.json()["graphics"]], [22])
        self.assertEqual(response.json()["graphics"][0]["stale_assessments"], ["results"])

    def test_catalog_checks_identity_ownership_and_draft(self) -> None:
        params = {"pid": 11, "section": "results"}
        self.uid = None
        self.assertEqual(self.client.get("/layout/graphics", params=params).status_code, 401)
        self.uid = 7
        self.store.get.return_value = None
        self.assertEqual(self.client.get("/layout/graphics", params=params).status_code, 404)
        self.store.get.return_value = replace(DRAFT, purchased=True)
        self.assertEqual(self.client.get("/layout/graphics", params=params).status_code, 409)
        self.sources.graphic_sources.assert_not_awaited()

    def test_invalid_section_or_poster_is_rejected(self) -> None:
        for section in ("additional information", "literature cited", "acknowledgements", "invalid"):
            with self.subTest(section=section):
                self.assertEqual(self.client.get(
                    "/layout/graphics", params={"pid": 11, "section": section},
                ).status_code, 422)
        self.assertEqual(self.client.get(
            "/layout/graphics", params={"pid": 0, "section": "results"},
        ).status_code, 422)
        self.sources.graphic_sources.assert_not_awaited()

    def test_storage_errors_are_reported(self) -> None:
        self.sources.graphic_sources.side_effect = psycopg.OperationalError("down")
        with self.assertLogs("layout", "ERROR"):
            response = self.client.get("/layout/graphics", params={"pid": 11, "section": "results"})
        self.assertEqual(response.status_code, 503)

    def test_catalog_omits_complex_raster_but_not_svg(self) -> None:
        self.sources.graphic_sources.return_value[0] = content.GraphicSource(
            21, "formula.png", type="math", complexity=0.8,
            assessments={"results": {"rating": "highly"}},
        )
        self.sources.graphic_sources.return_value[1] = content.GraphicSource(
            22, "chart.png", complexity=0.8,
            assessments={"results": {"rating": "highly"}},
        )
        self.sources.graphic_sources.return_value.append(
            content.GraphicSource(
                23, "vector.svg", mimetype="image/svg+xml", type="svg",
                assessments={"results": {"rating": "highly"}},
            )
        )
        with patch.dict(os.environ, {"IMAGE_COMPLEXITY_THRESHOLD": "0.01"}):
            response = self.client.get("/layout/graphics", params={"pid": 11, "section": "results"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual([item["sid"] for item in response.json()["graphics"]], [23])
        self.sources.graphic_source.assert_not_awaited()

    def test_catalog_uses_stored_complexity_without_loading_image(self) -> None:
        self.sources.graphic_sources.return_value = [
            content.GraphicSource(
                22, "chart.png", complexity=0.1,
                assessments={"results": {"rating": "significantly"}},
            ),
        ]
        response = self.client.get("/layout/graphics", params={"pid": 11, "section": "results"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual([item["sid"] for item in response.json()["graphics"]], [22])
        self.sources.graphic_source.assert_not_awaited()

    def test_catalog_omits_graphics_without_a_suitable_assessment(self) -> None:
        self.sources.graphic_sources.return_value = [
            content.GraphicSource(21, "unrated.png"),
            content.GraphicSource(22, "weak.png", assessments={
                "materials and methods": {"rating": "weakly"},
                "results": {"rating": "somewhat"},
            }),
            content.GraphicSource(23, "suitable.png", assessments={
                "materials and methods": {"rating": "highly"},
            }),
        ]
        response = self.client.get("/layout/graphics", params={"pid": 11, "section": "results"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual([item["sid"] for item in response.json()["graphics"]], [23])

    def test_saving_graphics_checks_owner_source_and_section(self) -> None:
        self.store.save_section.return_value = True
        graphic = '<span class="graphic" data-sid="22" data-type="png" data-width="200"></span>'
        response = self.client.post("/layout/content", json={
            "pid": 11, "section": "results", "content": f"<p>Text</p>{graphic}",
        })
        self.assertEqual(response.status_code, 200)
        self.assertIn('src="/layout/source?sid=22"', response.json()["content"])
        self.assertEqual(self.store.save_section.await_args.args[3], response.json()["content"])
        self.assertEqual(self.client.post("/layout/content", json={
            "pid": 11, "section": "introduction", "content": graphic,
        }).status_code, 422)
        self.assertEqual(self.client.post("/layout/content", json={
            "pid": 11, "section": "results",
            "content": '<span class="graphic" data-sid="999" data-type="png"></span>',
        }).status_code, 422)

    def test_resizing_a_saved_graphic_does_not_require_a_current_assessment(self) -> None:
        self.store.save_section.return_value = True
        source = replace(self.sources.graphic_sources.return_value[1], complexity=0.1)
        self.sources.graphic_sources.return_value = [source]
        value = (
            '<p>Results text</p><span class="graphic" data-sid="22" data-type="png" '
            'data-width="200" data-height="100"><img src="/layout/source?sid=22"></span>'
        )
        response = self.client.post("/layout/content", json={
            "pid": 11, "section": "results", "content": value,
        })
        self.assertEqual(response.status_code, 200)
        for assessments in ({}, {"results": {"rating": "weakly"}}):
            with self.subTest(assessments=assessments):
                self.sources.graphic_sources.return_value = [replace(source, assessments=assessments)]
                catalog = self.client.get("/layout/graphics", params={"pid": 11, "section": "results"})
                self.assertEqual(catalog.json()["graphics"], [])
                response = self.client.post("/layout/content", json={
                    "pid": 11, "section": "results",
                    "content": value.replace('data-width="200"', 'data-width="300"')
                        .replace('data-height="100"', 'data-height="150"'),
                })
                self.assertEqual(response.status_code, 200, response.text)
                saved = response.json()["content"]
                self.assertIn("<p>Results text</p>", saved)
                self.assertIn('style="width:300px;height:150px"', saved)
                self.assertIn('src="/layout/source?sid=22"', saved)
                self.assertEqual(self.store.save_section.await_args.args[3], saved)

    def test_qr_status_and_generation_are_owner_scoped(self) -> None:
        self.sources.qr_exists.return_value = True
        self.sources.save_qr.return_value = '<p>QR saved</p>'
        response = self.client.get("/layout/qrcode/status", params={"pid": 11})
        self.assertEqual(response.json(), {"ok": True, "exists": True})
        response = self.client.post("/layout/qrcode", json={
            "pid": 11, "url": "https://example.test/", "replace": True,
        })
        self.assertEqual(response.json(), {"ok": True, "content": "<p>QR saved</p>"})
        self.assertEqual(self.sources.save_qr.await_args.args[:2], (7, 11))
        self.assertTrue(self.sources.save_qr.await_args.kwargs["replace"])
        self.assertTrue(self.sources.save_qr.await_args.args[2].startswith(b"\x89PNG"))
        self.assertEqual(self.client.post("/layout/qrcode", json={
            "pid": 11, "url": "javascript:alert(1)", "replace": False,
        }).status_code, 422)
        self.store.get.return_value = replace(DRAFT, purchased=True)
        self.assertEqual(self.client.post("/layout/qrcode", json={
            "pid": 11, "url": "https://example.test/", "replace": False,
        }).status_code, 409)


@unittest.skipUnless(os.environ.get("LAYOUT_TEST_DATABASE_URL"), "Set LAYOUT_TEST_DATABASE_URL for PostgreSQL tests")
class GraphicsDatabaseTests(unittest.TestCase):
    def setUp(self) -> None:
        LayoutDatabaseTests.setUp(self)
        self.store = content.SourceStore("LAYOUT_TEST_DATABASE_URL", self.schema)

    def test_qr_source_and_section_are_replaced_atomically(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ, {"SOURCES_DIR": directory, "GCS_BUCKET": ""},
        ):
            first = graphics.qr_png("https://example.test/first")
            second = graphics.qr_png("https://example.test/second")
            self.connection.execute(
                "INSERT INTO section (pid, which, content, updated) "
                "VALUES (%s, 'additional information', '<p>Contact</p>', now())", (self.pid,),
            )
            original_text = asyncio.run(self.store.source_text(7, self.pid))
            original_completion = asyncio.run(self.store.completion(7, self.pid))
            original_evaluation = asyncio.run(self.store.evaluation_sources(7, self.pid))
            self.assertFalse(asyncio.run(self.store.qr_exists(7, self.pid)))
            section = asyncio.run(self.store.save_qr(7, self.pid, first, replace=False))
            self.assertIn("<p>Contact</p>", section)
            sid = next(iter(graphics.graphic_ids(section)))
            self.assertEqual(asyncio.run(self.store.source_text(7, self.pid)), original_text)
            self.assertEqual(asyncio.run(self.store.completion(7, self.pid)), original_completion)
            self.assertEqual(asyncio.run(self.store.evaluation_sources(7, self.pid)), original_evaluation)
            qr_source = next(item for item in asyncio.run(self.store.list_sources(7, self.pid)) if item.sid == sid)
            self.assertTrue(qr_source.extracted)
            asyncio.run(self.store.extract(7, self.pid, sid))
            self.assertEqual(self.connection.execute(
                "SELECT kind FROM source WHERE sid = %s", (sid,),
            ).fetchone()[0], "qrcode")
            self.assertFalse(asyncio.run(self.store.save_graphic_evaluation(
                7, self.pid, sid, {}, "unused",
            )))
            self.assertEqual(asyncio.run(self.store.graphic_source(7, self.pid, sid)), (first, "image/png"))
            with self.assertRaises(content.SourceConflictError):
                asyncio.run(self.store.save_qr(7, self.pid, second, replace=False))
            updated = asyncio.run(self.store.save_qr(7, self.pid, second, replace=True))
            self.assertEqual(graphics.graphic_ids(updated), {sid})
            self.assertEqual(asyncio.run(self.store.graphic_source(7, self.pid, sid)), (second, "image/png"))
            self.assertEqual(self.connection.execute(
                "SELECT count(*) FROM source WHERE pid = %s AND kind = 'qrcode'", (self.pid,),
            ).fetchone()[0], 1)
            self.assertEqual(self.connection.execute(
                "SELECT content FROM section WHERE pid = %s AND which = 'additional information'",
                (self.pid,),
            ).fetchone()[0], updated)
