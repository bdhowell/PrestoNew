import asyncio
import io
import json
import os
import shutil
import tempfile
import unittest
import uuid
import zipfile
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import quote

import psycopg
from fastapi import Depends, FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient
from google.api_core.exceptions import Forbidden, NotFound, ServiceUnavailable
from PIL import Image
from starlette.requests import HTTPConnection

import content
import source_processing
import posters
from evaluation import EvaluationResponse
from tests import test_posters
from routers import content as routes
from tests.test_posters import DRAFT, ROOT

ITEM = content.Source(1, "<paper>.pdf", "application/pdf", 12, "2026-10-25")

def sample_png():
    buffer = io.BytesIO()
    Image.new("RGB", (32, 32), "white").save(buffer, format="PNG")
    return buffer.getvalue()


class ContentRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.uid = 7
        self.session = {"poster_id": 11}
        self.posters = AsyncMock(spec=posters.PosterStore)
        self.posters.section_aliases.return_value = {}
        self.posters.get.return_value = DRAFT
        self.sources = AsyncMock()
        self.sources.list_sources.return_value = []
        self.sources.add.return_value = ITEM
        self.sources.completion.return_value = (0, 0)
        self.sources.evaluation_sources.return_value = []
        mocked = patch.object(routes.autoposter, "autoposter", AsyncMock(return_value=True))
        self.optimize = mocked.start()
        self.addCleanup(mocked.stop)
        for target, value in (("posters.store", self.posters), ("content.store", self.sources)):
            mocked = patch(target, return_value=value)
            mocked.start()
            self.addCleanup(mocked.stop)

        async def identity(connection: HTTPConnection) -> None:
            connection.state.user_id = self.uid
            connection.state.user = {"user-name": "<Ada>"}
            connection.scope["session"] = self.session

        application = FastAPI(dependencies=[Depends(identity)])
        application.include_router(routes.router)
        application.mount("/static", StaticFiles(directory=ROOT / "static"))
        self.client = TestClient(application)

    def upload(self, data=b"%PDF-1.7\n", filename="paper.pdf", **kwargs):
        return self.client.post("/content/upload", content=data, headers={
            "Content-Type": "application/octet-stream", "X-Filename": quote(filename),
            **kwargs,
        })

    def test_empty_page_shows_introduction_and_all_supported_extensions(self) -> None:
        response = self.client.get("/content/upload")
        self.assertEqual(response.status_code, 200)
        self.assertIn("upload your source content", response.text)
        self.assertIn("Apple Numbers, Pages, and Keynote", response.text)
        self.assertIn("Markdown (MD)", response.text)
        self.assertIn('id="items-list"', response.text)
        self.assertNotIn('id="finish-upload"', response.text)
        initial_message = json.loads(response.text.split("window.wikkit.say(", 1)[1].split(");", 1)[0])
        self.assertNotIn('data-does="finished-uploading"', initial_message)
        self.assertIn("/static/javascript/pages/content-upload.js", response.text)
        for suffix in content.FORMATS:
            self.assertIn(suffix, response.text)
        self.sources.list_sources.assert_awaited_once_with(7, 11)

    def test_content_pages_save_the_requested_resumption_url(self) -> None:
        for path in ("/content/upload", "/content/extract", "/content/elucidate", "/content/evaluate", "/content/optimize"):
            for query in ("tag=a%2Fb&tag=two", "tag=a%2Fb&tag=two&xyzzy=arpa"):
                with self.subTest(path=path, query=query):
                    self.posters.set_resumption.reset_mock()
                    response = self.client.get(f"{path}?{query}")
                    self.assertEqual(response.status_code, 200)
                    marker = "" if query.endswith("xyzzy=arpa") else "&xyzzy=arpa"
                    self.posters.set_resumption.assert_awaited_once_with(
                        7, 11, f"http://testserver{path}?{query}{marker}",
                    )

    def test_return_to_upload_preserves_template_flow(self) -> None:
        for path in ("/content/extract", "/content/elucidate"):
            for query, href in (("?from=template", "/content/upload?from=template"),
                                ("", "/content/upload")):
                with self.subTest(path=path, query=query):
                    response = self.client.get(path + query)
                    self.assertIn(f'href="{href}">Back to source uploads</a>', response.text)

    def test_evaluate_continues_to_the_page_selected_by_advanced_features(self) -> None:
        for value in (None, "false", "FaLsE", "true", ""):
            with self.subTest(value=value), patch.dict(os.environ):
                if value is None:
                    os.environ.pop("ENABLE_POLO", None)
                else:
                    os.environ["ENABLE_POLO"] = value
                response = self.client.get("/content/evaluate?from=template")
                disabled = value is not None and value.lower() == "false"
                destination = "/layout/edit" if disabled else "/content/optimize"
                label = "Poster" if disabled else "Optimization"
                self.assertEqual(response.status_code, 200)
                self.assertIn(f'"next_page": "{destination}"', response.text)
                self.assertIn(f'"continue_label": "Continue to {label}"', response.text)
                self.assertNotIn('id="continue-poster"', response.text)

    def test_processing_pages_show_their_wizard_banners(self) -> None:
        for page, graphic in (("extract", "extract"), ("elucidate", "elucidate"), ("evaluate", "evaluate")):
            with self.subTest(page=page):
                response = self.client.get(f"/content/{page}")
                self.assertEqual(response.status_code, 200)
                self.assertIn(f'src="/static/graphics/wizard-{graphic}.svg"', response.text)

    def test_existing_files_escape_names_and_do_not_repeat_first_upload_intro(self) -> None:
        self.sources.list_sources.return_value = [ITEM]
        response = self.client.get("/content/upload")
        self.assertIn("&lt;paper&gt;.pdf", response.text)
        self.assertNotIn("upload your source content", response.text)
        self.assertNotIn("Rich Text Format", response.text)
        initial_message = json.loads(response.text.split("window.wikkit.say(", 1)[1].split(");", 1)[0])
        self.assertIn(
            '<br><button class="action finish-upload-action" data-does="finished-uploading">'
            'I&rsquo;m Finished</button>', initial_message,
        )

    def test_reduced_conversion_notice_is_visible_on_page_and_upload_response(self) -> None:
        for value in ("yes", "true"):
            with self.subTest(value=value), patch.dict(os.environ, {
                "DOCLING_ENABLE_ENRICHMENT": "false", "REDUCED_FEATURE_NOTIFICATION": value,
            }):
                page = self.client.get("/content/upload")
                response = self.upload(filename=f"{value}.pdf")
                self.assertIn(source_processing.REDUCED_FEATURE_NOTICE, page.text)
                self.assertEqual(response.status_code, 201)
                self.assertIn(source_processing.REDUCED_FEATURE_NOTICE, response.json()["say"])
        with patch.dict(os.environ, {
            "DOCLING_ENABLE_ENRICHMENT": "false", "REDUCED_FEATURE_NOTIFICATION": "no",
        }):
            page = self.client.get("/content/upload")
            response = self.upload(filename="quiet.pdf")
        self.assertNotIn(source_processing.REDUCED_FEATURE_NOTICE, page.text)
        self.assertNotIn(source_processing.REDUCED_FEATURE_NOTICE, response.json()["say"])
        with patch.dict(os.environ, {
            "DOCLING_ENABLE_ENRICHMENT": "true", "REDUCED_FEATURE_NOTIFICATION": "yes",
        }):
            self.assertNotIn(source_processing.REDUCED_FEATURE_NOTICE, self.client.get("/content/upload").text)

    def test_upload_returns_metadata_and_passes_owner_checked_poster(self) -> None:
        response = self.upload(filename="résumé.pdf")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["item"]["sid"], 1)
        self.assertNotIn("storage_uri", response.text)
        self.sources.add.assert_awaited_once_with(7, 11, "résumé.pdf", b"%PDF-1.7\n")
        self.posters.get.assert_awaited_once_with(7, 11)

    def test_upload_requires_identity_owned_selected_draft(self) -> None:
        self.uid = None
        response = self.client.get("/content/upload", follow_redirects=False)
        self.assertEqual(response.headers["location"], "/account/signin")
        self.assertEqual(self.upload().status_code, 401)
        self.uid = 7
        self.session.clear()
        self.assertEqual(self.upload().status_code, 409)
        self.session["poster_id"] = 11
        self.posters.get.return_value = None
        self.assertEqual(self.upload().status_code, 404)
        self.posters.get.return_value = replace(DRAFT, purchased=True)
        self.assertEqual(self.upload().status_code, 409)
        self.sources.add.assert_not_awaited()

    def test_invalid_requests_are_rejected_before_storage(self) -> None:
        self.assertEqual(self.client.post("/content/upload", json={}).status_code, 415)
        self.assertEqual(self.upload(Origin="https://evil.example").status_code, 403)
        for name in ("", "../paper.pdf", "folder\\paper.pdf", "file.exe", "a\n.pdf", "a" * 260 + ".pdf", "file.rtf"):
            self.assertEqual(self.upload(filename=name).status_code, 422)
        self.sources.add.assert_not_awaited()

    def test_streamed_upload_limit_is_enforced_without_content_length(self) -> None:
        with patch.dict(os.environ, {"POSTER_UPLOAD_MAX_MB": "1"}):
            self.assertEqual(self.upload(data=(b"x" * 524288 for _ in range(3))).status_code, 413)
        self.sources.add.assert_not_awaited()

    def test_validation_and_storage_failures_are_explicit(self) -> None:
        self.sources.add.side_effect = ValueError("Empty files cannot be uploaded.")
        self.assertEqual(self.upload(data=b"").status_code, 422)
        for error in (psycopg.OperationalError("down"), OSError("disk full"), ServiceUnavailable("down")):
            self.sources.add.side_effect = error
            with self.assertLogs("routers.content", "ERROR"):
                self.assertEqual(self.upload().status_code, 503)
        self.sources.list_sources.side_effect = psycopg.OperationalError("down")
        with self.assertLogs("routers.content", "ERROR"):
            self.assertEqual(self.client.get("/content/upload").status_code, 503)

    def test_extracted_checks_empty_no_text_and_exact_configured_threshold(self) -> None:
        with patch.dict(os.environ, {"SOURCE_TEXT_MIN_LENGTH": "4000"}):
            for count, length, message in (
                (0, 0, "you can&rsquo;t have a poster without any content!"),
                (1, 0, "I can&rsquo;t magic a complete poster out of thin air."),
                (1, 3999, "I&rsquo;m unable to conjure enough content to create a useful poster."),
            ):
                self.sources.completion.return_value = (count, length)
                response = self.client.post("/content/extracted", json={})
                self.assertEqual(response.status_code, 409)
                self.assertNotIn("redirect", response.json())
                self.assertIn("&lt;Ada&gt;", response.json()["say"])
                self.assertIn(message, response.json()["say"])
            for length in (4000, 4001):
                self.sources.completion.return_value = (1, length)
                response = self.client.post("/content/extracted", json={})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json(), {"ok": True, "redirect": "/content/elucidate", "say": ""})
        self.sources.completion.assert_awaited_with(7, 11)

    def test_finish_requires_same_origin_json_and_editable_owner(self) -> None:
        self.assertEqual(self.client.post("/content/finished", json={}, headers={"Origin": "https://evil.example"}).status_code, 403)
        self.assertEqual(self.client.post("/content/finished", content="").status_code, 415)
        self.posters.get.return_value = replace(DRAFT, purchased=True)
        self.assertEqual(self.client.post("/content/finished", json={}).status_code, 409)
        self.sources.completion.assert_not_awaited()

    def test_extracted_default_minimum_is_four_thousand_and_errors_are_visible(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            self.sources.completion.return_value = (1, 3999)
            self.assertEqual(self.client.post("/content/extracted", json={}).status_code, 409)
            self.sources.completion.return_value = (1, 4000)
            self.assertEqual(self.client.post("/content/extracted", json={}).status_code, 200)
        self.sources.completion.side_effect = psycopg.OperationalError("down")
        with self.assertLogs("routers.content", "ERROR"):
            self.assertEqual(self.client.post("/content/extracted", json={}).status_code, 503)

    def test_finished_uploads_go_to_reading_page_before_text_validation(self) -> None:
        self.assertEqual(self.client.post("/content/finished", json={}).status_code, 409)
        self.sources.list_sources.return_value = [replace(ITEM, extracted=False)]
        response = self.client.post("/content/finished", json={})
        self.assertEqual(response.json(), {"ok": True, "redirect": "/content/extract"})
        self.sources.completion.assert_not_awaited()

    def test_reading_page_lists_only_pending_originals_and_announces_upload_completion(self) -> None:
        self.sources.list_sources.return_value = [
            replace(ITEM, extracted=False), replace(ITEM, sid=2),
            replace(ITEM, sid=3, parent=1, extracted=False),
        ]
        response = self.client.get("/content/extract")
        self.assertEqual(response.status_code, 200)
        self.assertIn("your content has finished uploading", response.text)
        self.assertIn("reading through it now", response.text)
        self.assertIn('/static/graphics/wizard-extract.svg', response.text)
        self.assertIn('alt="Wikkit reading among books in his laboratory"', response.text)
        self.assertIn("/static/javascript/pages/content-extract.js", response.text)
        self.assertIn("/static/css/pages/content-extract.css", response.text)
        self.assertIn('id="retry-extraction" type="button" hidden disabled', response.text)
        self.assertIn('"sid": 1', response.text)
        self.assertNotIn('"sid": 2', response.text)
        self.assertNotIn('"sid": 3', response.text)
        self.assertNotIn("<paper>.pdf", response.text)
        self.uid = None
        response = self.client.get("/content/extract", follow_redirects=False)
        self.assertEqual(response.headers["location"], "/account/signin")

    def test_extraction_is_owner_checked_and_reports_failures(self) -> None:
        response = self.client.post("/content/extract/1", json={})
        self.assertEqual(response.json(), {"ok": True})
        self.sources.extract.assert_awaited_once_with(7, 11, 1)
        for error, code in (
            (content.SourceConflictError("Source not found"), 409),
            (source_processing.ProcessingError("Docling is unavailable"), 503),
            (OSError("missing original"), 503),
            (ValueError("Invalid source"), 422),
        ):
            self.sources.extract.side_effect = error
            if code == 409:
                self.assertEqual(self.client.post("/content/extract/1", json={}).status_code, code)
            else:
                with self.assertLogs("routers.content", "ERROR"):
                    self.assertEqual(self.client.post("/content/extract/1", json={}).status_code, code)

    def test_extraction_rejects_cross_origin_non_json_and_unowned_poster(self) -> None:
        for url in ("/content/extract/1", "/content/extracted"):
            self.assertEqual(self.client.post(url, json={}, headers={"Origin": "https://evil.example"}).status_code, 403)
            self.assertEqual(self.client.post(url, content="").status_code, 415)
        self.posters.get.return_value = None
        self.assertEqual(self.client.post("/content/extract/1", json={}).status_code, 404)
        self.sources.extract.assert_not_awaited()

    def test_completion_cannot_skip_pending_extraction(self) -> None:
        self.sources.list_sources.return_value = [replace(ITEM, extracted=False)]
        self.assertEqual(self.client.post("/content/extracted", json={}).status_code, 409)
        self.sources.completion.assert_not_awaited()

    def test_processing_service_configuration_errors_are_reported_explicitly(self) -> None:
        self.sources.add.side_effect = source_processing.ProcessingError("DOCLING_SERVICE_URL is required")
        with self.assertLogs("routers.content", "ERROR"):
            response = self.upload()
        self.assertEqual(response.status_code, 503)
        self.assertIn("DOCLING_SERVICE_URL", response.json()["detail"])

    def test_size_warning_counts_exact_threshold_and_first_description_line(self) -> None:
        small = replace(ITEM, width=299, height=1000, description="<Logo>\nsecond line")
        large = replace(ITEM, sid=2, width=300, height=300)
        self.assertTrue(small.ill_sized)
        self.assertFalse(large.ill_sized)
        self.assertFalse(ITEM.ill_sized)
        self.assertIn("One file will likely", routes.size_warning([small, large]))
        self.assertIn("Two files will likely", routes.size_warning([small, small]))
        self.sources.list_sources.return_value = [small, large]
        response = self.client.get("/content/upload")
        self.assertIn('class="ill-sized"', response.text)
        self.assertIn("&lt;Logo&gt;", response.text)
        self.assertNotIn("second line", response.text)
        self.assertIn("/content/1/thumbnail", response.text)
        self.assertNotIn('id="finish-upload"', response.text)

    def test_thumbnail_is_owner_checked_and_reencoded_as_private_png(self) -> None:
        from PIL import Image
        buffer = io.BytesIO()
        Image.new("RGB", (1000, 500)).save(buffer, format="JPEG")
        self.sources.thumbnail_source.return_value = (buffer.getvalue(), "image/jpeg")
        response = self.client.get("/content/1/thumbnail")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "private, no-store")
        with Image.open(io.BytesIO(response.content)) as image:
            self.assertEqual(image.size, (160, 80))
            self.assertEqual(image.format, "PNG")
        self.sources.thumbnail_source.assert_awaited_once_with(7, 11, 1)
        self.sources.thumbnail_source.return_value = None
        self.assertEqual(self.client.get("/content/99/thumbnail").status_code, 404)

    def test_svg_thumbnail_is_owner_checked_and_sandboxed(self) -> None:
        svg = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 20"/>'
        self.sources.thumbnail_source.return_value = (svg, "image/svg+xml")
        response = self.client.get("/content/1/thumbnail")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, svg)
        self.assertEqual(response.headers["content-type"], "image/svg+xml")
        self.assertIn("sandbox", response.headers["content-security-policy"])
        self.sources.thumbnail_source.assert_awaited_once_with(7, 11, 1)
        self.assertFalse(replace(ITEM, mimetype="image/svg+xml", width=40, height=20).ill_sized)

    def test_tiff_thumbnail_is_reencoded_as_png(self) -> None:
        from PIL import Image
        image = io.BytesIO()
        Image.new("RGB", (200, 100)).save(image, format="TIFF")
        self.sources.thumbnail_source.return_value = (image.getvalue(), "image/tiff")
        response = self.client.get("/content/1/thumbnail")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "image/png")
        with Image.open(io.BytesIO(response.content)) as preview:
            self.assertEqual(preview.size, (160, 80))

    def test_graphic_evaluation_page_prepares_without_unfiltered_counts(self) -> None:
        self.sources.evaluation_sources.return_value = [
            content.GraphicEvaluationSource(1, "upload.png", "image/png", None, None, None),
            content.GraphicEvaluationSource(2, "extract.png", "image/png", 1, None, None),
        ]
        response = self.client.get("/content/evaluate")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("predicting", response.text)
        self.assertIn('/static/graphics/wizard-evaluate.svg', response.text)
        self.assertIn('alt="Wikkit examining a diagram in his laboratory"', response.text)
        self.assertIn("/static/javascript/pages/content-evaluate.js", response.text)
        self.assertIn('"pid": 11', response.text)
        self.sources.evaluation_sources.assert_not_awaited()

    def test_graphic_evaluation_streams_persists_and_groups_source_results(self) -> None:
        self.sources.evaluation_sources.return_value = [
            content.GraphicEvaluationSource(
                1, "uploaded.png", "image/png", None, None, None,
                "tables", "<table><tr><td>Data</td></tr></table>",
            ),
            content.GraphicEvaluationSource(2, "extracted.jpg", "image/jpeg", 1, None, None),
        ]
        self.sources.source_text.return_value = content.SourceText(
            1, "Original research context", "fingerprint", 27,
        )
        self.posters.content.return_value = (
            [("materials and methods", "<p>Experimental methods</p>"),
             ("results", "<p>Observed results</p>")], [],
        )
        self.sources.graphic_source.return_value = (sample_png(), "image/png")
        self.sources.save_graphic_evaluation.return_value = True
        evaluation_result = {
            "image_analysis": {
                "classification": "image",
                "math_expressions": [],
                "description": "A research image",
            },
            "evaluations": {
                "materials_and_methods": {"rating": "significantly"},
                "results": {"rating": "weakly"},
            },
        }
        client = Mock()
        with patch.object(routes.openai, "OpenAI", return_value=client) as openai_client, \
                patch.object(routes.poster_graphics, "image_legibility", return_value={
                    "score": 1.0, "threshold": 0.95, "below_threshold": False,
                }), \
                patch.object(
                    routes.graphic_evaluation, "evaluate_image",
                    return_value=Mock(model_dump=Mock(return_value=evaluation_result)),
                ) as evaluate:
            response = self.client.post("/content/evaluate/11", json={})

        self.assertEqual(response.status_code, 200)
        events = [json.loads(line) for line in response.text.splitlines()]
        self.assertEqual(
            [event["type"] for event in events],
            ["start", "progress", "result", "progress", "result", "complete"],
        )
        self.assertEqual(events[0], {
            "type": "start", "total": 2, "uploaded": 1, "extracted": 1,
            "estimate_seconds": 20, "estimate_word": "zero point three",
        })
        # Graphics are evaluated concurrently, so results arrive as they finish.
        by_category = {events[index]["source"]["category"]: events[index] for index in (2, 4)}
        self.assertEqual(set(by_category), {"uploaded", "extracted"})
        uploaded = by_category["uploaded"]
        self.assertEqual(uploaded["source"]["type"], "tables")
        self.assertEqual(uploaded["complexity"]["score"], 0)
        self.assertFalse(uploaded["complexity"]["too_complex"])
        self.assertEqual(
            uploaded["source"]["table_html"], "<table><tr><td>Data</td></tr></table>",
        )
        self.assertEqual(evaluate.call_count, 2)
        self.assertEqual(evaluate.call_args.args[1:], (
            "Original research context", "Experimental methods", "Observed results",
        ))
        self.assertEqual(self.sources.save_graphic_evaluation.await_count, 2)
        self.assertIn(
            (
                7, 11, 1, evaluation_result,
                content.graphic_evaluation_hash("fingerprint", "Experimental methods", "Observed results", None),
            ),
            [call.args for call in self.sources.save_graphic_evaluation.await_args_list],
        )
        openai_client.assert_called_once_with()
        client.close.assert_called_once_with()
        self.optimize.assert_not_awaited()

    def test_graphic_evaluation_is_owner_checked_and_reports_empty_sources(self) -> None:
        self.sources.evaluation_sources.return_value = []
        response = self.client.post("/content/evaluate/11", json={})
        events = [json.loads(line) for line in response.text.splitlines()]
        self.assertEqual(response.status_code, 200)
        self.assertEqual([event["type"] for event in events], ["start", "empty"])
        self.optimize.assert_not_awaited()
        self.assertEqual(events[0]["total"], 0)
        self.assertEqual(self.client.post("/content/evaluate/12", json={}).status_code, 409)
        self.assertEqual(self.client.post(
            "/content/evaluate/11", json={}, headers={"Origin": "https://evil.example"},
        ).status_code, 403)
        self.assertEqual(self.client.post("/content/evaluate/11", content="").status_code, 415)
        self.uid = None
        self.assertEqual(self.client.post("/content/evaluate/11", json={}).status_code, 401)

    def test_optimization_failure_offers_retry_or_continue_to_editing(self):
        self.optimize.side_effect = ValueError("Invalid source")
        with self.assertLogs("routers.content", "ERROR"):
            response = self.client.post("/content/optimize/11", json={})
        events = [json.loads(line) for line in response.text.splitlines()]
        self.assertEqual([event["type"] for event in events], ["error"])
        self.assertIn("could not be optimized", events[-1]["detail"])
        self.assertIn("continue to edit", events[-1]["detail"])
        self.assertEqual(events[-1]["reason"], "Invalid source")
        self.assertEqual(events[-1]["stage"], "preview")

    def test_infeasible_optimization_is_reported(self):
        async def optimize(pid, *, uid, on_event):
            await on_event({"type": "progress", "stage": "search"})
            await on_event({
                "type": "complete", "feasible": False, "saved": False,
                "violations": {"section/results/empty_space": .2},
                "evaluations": 350, "termination": "evaluation_limit",
            })
            return False

        self.optimize.side_effect = optimize
        response = self.client.post("/content/optimize/11", json={})
        events = [json.loads(line) for line in response.text.splitlines()]
        self.assertEqual(events[0], {"type": "progress", "stage": "search"})
        self.assertEqual(events[-1]["violations"], {"section/results/empty_space": .2})
        self.assertFalse(events[-1]["saved"])
        self.assertEqual(events[-1]["termination"], "evaluation_limit")

    def test_optimization_page_and_endpoint_require_the_selected_editable_draft(self):
        response = self.client.get("/content/optimize?from=template")
        self.assertEqual(response.status_code, 200)
        self.assertIn("/static/javascript/pages/content-optimize.js", response.text)
        self.assertIn('id="optimization-steps"', response.text)
        self.assertIn('id="optimization-details"', response.text)
        self.assertEqual(self.client.post("/content/optimize/12", json={}).status_code, 409)
        self.assertEqual(self.client.post(
            "/content/optimize/11", json={}, headers={"Origin": "https://evil.example"},
        ).status_code, 403)
        self.assertEqual(self.client.post("/content/optimize/11", content="").status_code, 415)
        self.optimize.assert_not_awaited()
        self.uid = None
        self.assertEqual(self.client.post("/content/optimize/11", json={}).status_code, 401)
        self.assertEqual(self.client.get("/content/optimize", follow_redirects=False).status_code, 303)

    def test_prefilter_counts_only_pending_images_that_pass_both_thresholds(self) -> None:
        saved = {
            "image_analysis": {"classification": "image", "math_expressions": []},
            "evaluations": {},
        }
        self.sources.evaluation_sources.return_value = [
            content.GraphicEvaluationSource(1, "saved.png", "image/png", None, saved, None),
            content.GraphicEvaluationSource(2, "complex.png", "image/png", None, None, None),
            content.GraphicEvaluationSource(3, "illegible.png", "image/png", 1, None, None, dpi=300),
            content.GraphicEvaluationSource(4, "valid.png", "image/png", 1, None, None),
            content.GraphicEvaluationSource(5, "upload.png", "image/png", None, None, None),
        ]
        self.sources.source_text.return_value = content.SourceText(1, "Research", "fingerprint", 8)
        self.posters.content.return_value = ([], [])
        self.sources.graphic_source.side_effect = lambda uid, pid, sid: (bytes([sid]), "image/png")
        self.sources.save_graphic_evaluation.return_value = True

        def complexity(data, **kwargs):
            return {"score": 0.6 if data == b"\x02" else 0.1, "threshold": 0.5,
                    "too_complex": data == b"\x02"}

        def legibility(data, mimetype, **kwargs):
            return {"score": 0.8 if data == b"\x03" else 1.0, "threshold": 0.95,
                    "below_threshold": data == b"\x03"}

        with patch.object(routes.poster_graphics, "image_complexity", side_effect=complexity) as complexity_mock, \
                patch.object(routes.poster_graphics, "image_legibility", side_effect=legibility) as legibility_mock, \
                patch.object(routes.source_processing, "image_dimensions", return_value=(300, 150)), \
                patch.object(routes.openai, "OpenAI"), \
                patch.object(routes.graphic_evaluation, "evaluate_image",
                             return_value=Mock(model_dump=Mock(return_value=saved))) as evaluate:
            response = self.client.post("/content/evaluate/11", json={})
        events = [json.loads(line) for line in response.text.splitlines()]
        self.assertEqual(complexity_mock.call_args_list[2].kwargs,
                         {"dpi": 300, "physical_width_mm": 25.4})
        self.assertEqual(legibility_mock.call_args_list[2].kwargs,
                         {"dpi": 300, "physical_width_mm": 25.4})
        self.assertEqual(events[0], {
            "type": "start", "total": 2, "uploaded": 1, "extracted": 1,
            "estimate_seconds": 20, "estimate_word": "zero point three",
        })
        progress = [event for event in events if event["type"] == "progress"]
        self.assertEqual([(event["current"], event["total"]) for event in progress], [(1, 2), (2, 2)])
        self.assertEqual(evaluate.call_count, 2)
        self.assertEqual(sorted(call.args[2] for call in self.sources.save_graphic_evaluation.await_args_list),
                         [4, 5])
        rejected = [event for event in events if event["type"] == "result"
                    and event["source"]["sid"] in (2, 3)]
        self.assertEqual(len(rejected), 2)
        self.assertTrue(all(event["evaluation"] is None for event in rejected))

    def test_prefilter_estimate_allows_for_concurrency_and_latex(self) -> None:
        self.sources.source_text.return_value = content.SourceText(1, "Research", "fingerprint", 8)
        self.posters.content.return_value = ([], [])
        self.sources.graphic_source.return_value = (sample_png(), "image/png")
        self.sources.save_graphic_evaluation.return_value = True
        evaluation = {
            "image_analysis": {"classification": "image", "math_expressions": []},
            "evaluations": {},
        }
        with patch.object(routes.poster_graphics, "image_legibility", return_value={
            "score": 1.0, "threshold": 0.95, "below_threshold": False,
        }), patch.object(routes.openai, "OpenAI"), patch.object(
            routes.graphic_evaluation, "evaluate_image",
            return_value=Mock(model_dump=Mock(return_value=evaluation)),
        ):
            # 20 s per image and 10 s per arXiv formula, four at a time.
            for count, latex, seconds, estimate in (
                (1, 0, 20, "zero point three"), (4, 0, 20, "zero point three"),
                (8, 0, 40, "zero point seven"), (8, 4, 30, "zero point five"),
            ):
                with self.subTest(count=count, latex=latex), \
                        patch.dict(os.environ, {"OPENAI_EVALUATE_CONCURRENCY": "4"}):
                    self.sources.evaluation_sources.return_value = [
                        content.GraphicEvaluationSource(
                            index, "upload.png", "image/png", None, None, None,
                            exact_latex="E=mc^2" if index < latex else None,
                        )
                        for index in range(count)
                    ]
                    response = self.client.post("/content/evaluate/11", json={})
                    start = json.loads(response.text.splitlines()[0])
                    self.assertEqual(start["total"], count)
                    self.assertEqual(start["estimate_seconds"], seconds)
                    self.assertEqual(start["estimate_word"], estimate)

    def _evaluate_pending(self, graphics, evaluate) -> list[dict]:
        self.sources.source_text.return_value = content.SourceText(1, "Research", "fingerprint", 8)
        self.posters.content.return_value = ([], [])
        self.sources.graphic_source.return_value = (sample_png(), "image/png")
        self.sources.save_graphic_evaluation.return_value = True
        self.sources.evaluation_sources.return_value = graphics
        with patch.object(routes.poster_graphics, "image_legibility", return_value={
            "score": 1.0, "threshold": 0.95, "below_threshold": False,
        }), patch.object(routes.openai, "OpenAI"), \
                patch.object(routes.graphic_evaluation, "evaluate_image", side_effect=evaluate):
            response = self.client.post("/content/evaluate/11", json={})
        return [json.loads(line) for line in response.text.splitlines()]

    def test_formulas_with_arxiv_latex_are_evaluated_from_their_latex(self) -> None:
        received = []

        def evaluate(image_url, *args, client, latex=None):
            received.append(latex)
            return Mock(model_dump=Mock(return_value={
                "image_analysis": {"classification": "math expression", "math_expressions": []},
                "evaluations": {},
            }))

        events = self._evaluate_pending([
            content.GraphicEvaluationSource(1, "formula-1.png", "image/png", 9, None, None,
                                            exact_latex=r"E=mc^2"),
            content.GraphicEvaluationSource(2, "formula-2.png", "image/png", 9, None, None),
        ], evaluate)
        self.assertEqual(events[-1]["type"], "complete")
        self.assertEqual(sorted(received, key=str), [r"E=mc^2", None])

    def test_formula_drawn_from_latex_skips_image_complexity_and_legibility(self) -> None:
        self.sources.source_text.return_value = content.SourceText(1, "Research", "fingerprint", 8)
        self.posters.content.return_value = ([], [])
        self.sources.graphic_source.return_value = (sample_png(), "image/png")
        self.sources.save_graphic_evaluation.return_value = True
        self.sources.evaluation_sources.return_value = [
            content.GraphicEvaluationSource(1, "formula.png", "image/png", 9, None, None,
                                            exact_latex=r"E=mc^2"),
            content.GraphicEvaluationSource(2, "figure.png", "image/png", 9, None, None),
        ]
        illegible = {"score": 0.1, "threshold": 0.7, "below_threshold": True}
        parsed = Mock(model_dump=Mock(return_value={
            "image_analysis": {"classification": "math expression", "math_expressions": [r"E=mc^2"]},
            "evaluations": {},
        }))
        with patch.object(routes.poster_graphics, "image_legibility", return_value=illegible) as legibility, \
                patch.object(routes.poster_graphics, "image_complexity", wraps=routes.poster_graphics.image_complexity) \
                as complexity, patch.object(routes.openai, "OpenAI"), \
                patch.object(routes.graphic_evaluation, "evaluate_image", return_value=parsed) as evaluate:
            response = self.client.post("/content/evaluate/11", json={})
        events = [json.loads(line) for line in response.text.splitlines()]
        self.assertEqual(events[0]["total"], 1)
        self.assertEqual(legibility.call_count, 1)
        self.assertEqual(complexity.call_count, 1)
        self.assertEqual(evaluate.call_args.kwargs["latex"], r"E=mc^2")
        results = {event["source"]["sid"]: event for event in events if event["type"] == "result"}
        self.assertEqual(results[1]["legibility"], routes.DRAWN_FROM_LATEX)
        self.assertEqual(results[1]["complexity"], routes.DRAWN_FROM_LATEX)
        self.assertIsNotNone(results[1]["evaluation"])
        self.assertTrue(results[2]["legibility"]["below_threshold"])
        self.assertIsNone(results[2]["evaluation"])

    def test_graphics_are_evaluated_a_few_at_a_time(self) -> None:
        import threading
        import time as clock
        lock = threading.Lock()
        running = peak = 0

        def evaluate(*args, client, **kwargs):
            nonlocal running, peak
            with lock:
                running += 1
                peak = max(peak, running)
            clock.sleep(0.05)
            with lock:
                running -= 1
            return Mock(model_dump=Mock(return_value={
                "image_analysis": {"classification": "image", "math_expressions": []},
                "evaluations": {},
            }))

        with patch.dict(os.environ, {"OPENAI_EVALUATE_CONCURRENCY": "2"}):
            events = self._evaluate_pending([
                content.GraphicEvaluationSource(index, f"figure-{index}.png", "image/png", 9, None, None)
                for index in range(6)
            ], evaluate)
        self.assertEqual(peak, 2)
        self.assertEqual(sorted(event["source"]["sid"] for event in events if event["type"] == "result"),
                         list(range(6)))
        self.assertEqual([event["current"] for event in events if event["type"] == "progress"],
                         [1, 2, 3, 4, 5, 6])
        self.assertEqual(events[-1]["type"], "complete")

    def test_graphic_evaluation_reports_current_saved_results(self) -> None:
        evaluation_result = {
            "image_analysis": {"classification": "image", "math_expressions": []},
            "evaluations": {},
        }
        self.sources.evaluation_sources.return_value = [
            content.GraphicEvaluationSource(
                1, "saved.png", "image/png", None, evaluation_result, None,
            ),
        ]
        self.sources.source_text.return_value = content.SourceText(
            1, "Original research context", "fingerprint", 27,
        )
        self.sources.graphic_source.return_value = (sample_png(), "image/png")
        self.posters.content.return_value = ([], [])
        with patch.object(
            routes.poster_graphics, "image_legibility",
            return_value={"score": 1.0, "threshold": 0.95, "below_threshold": False},
        ), patch.object(routes.openai, "OpenAI") as openai_client:
            response = self.client.post("/content/evaluate/11", json={})
        events = [json.loads(line) for line in response.text.splitlines()]
        self.assertEqual([event["type"] for event in events], ["start", "already-evaluated"])
        self.optimize.assert_not_awaited()
        openai_client.assert_not_called()
        self.sources.graphic_source.assert_awaited_once_with(7, 11, 1)
        self.sources.save_graphic_evaluation.assert_not_awaited()

    def test_cached_complex_graphic_is_reported_without_reassessment(self) -> None:
        import cv2
        import numpy as np

        evaluation_result = {
            "image_analysis": {"classification": "image", "math_expressions": []},
            "evaluations": {},
        }
        self.sources.evaluation_sources.return_value = [
            content.GraphicEvaluationSource(1, "saved.png", "image/png", None, evaluation_result, None),
        ]
        self.sources.source_text.return_value = content.SourceText(1, "Research", "fingerprint", 8)
        self.posters.content.return_value = ([], [])
        image = np.random.default_rng(12).integers(0, 256, (100, 100), dtype=np.uint8)
        _, encoded = cv2.imencode(".png", image)
        self.sources.graphic_source.return_value = (encoded.tobytes(), "image/png")
        with patch.dict(os.environ, {"IMAGE_COMPLEXITY_THRESHOLD": "0.01"}), \
                patch.object(routes.openai, "OpenAI") as client:
            response = self.client.post("/content/evaluate/11", json={})
        events = [json.loads(line) for line in response.text.splitlines()]
        self.assertEqual([event["type"] for event in events], ["start", "result", "complete"])
        self.assertTrue(events[1]["complexity"]["too_complex"])
        self.assertIsNone(events[1]["evaluation"])
        client.assert_not_called()
        self.sources.save_graphic_evaluation.assert_not_awaited()

    def test_cached_low_legibility_graphic_is_reported_without_reassessment(self) -> None:
        evaluation_result = {
            "image_analysis": {"classification": "image", "math_expressions": []},
            "evaluations": {},
        }
        self.sources.evaluation_sources.return_value = [
            content.GraphicEvaluationSource(
                1, "saved.png", "image/png", None, evaluation_result, None,
            ),
        ]
        self.sources.source_text.return_value = content.SourceText(1, "Research", "fingerprint", 8)
        self.posters.content.return_value = ([], [])
        self.sources.graphic_source.return_value = (sample_png(), "image/png")
        with patch.object(routes.poster_graphics, "image_complexity", return_value={
            "score": 0.1, "threshold": 0.5, "too_complex": False,
        }), patch.object(routes.poster_graphics, "image_legibility", return_value={
            "score": 0.8, "threshold": 0.95, "below_threshold": True,
        }), patch.object(routes.openai, "OpenAI") as client:
            response = self.client.post("/content/evaluate/11", json={})
        events = [json.loads(line) for line in response.text.splitlines()]
        self.assertEqual([event["type"] for event in events], ["start", "result", "complete"])
        self.assertTrue(events[1]["legibility"]["below_threshold"])
        self.assertIsNone(events[1]["evaluation"])
        client.assert_not_called()
        self.sources.save_graphic_evaluation.assert_not_awaited()
        self.sources.mark_graphic_unusable.assert_awaited_once_with(7, 11, 1, None)

    def test_graphic_evaluation_reports_invalid_raster(self) -> None:
        self.sources.evaluation_sources.return_value = [
            content.GraphicEvaluationSource(1, "bad.png", "image/png", None, None, None),
        ]
        self.sources.source_text.return_value = content.SourceText(1, "Research", "fingerprint", 8)
        self.posters.content.return_value = ([], [])
        self.sources.graphic_source.return_value = (b"invalid", "image/png")
        with patch.object(routes.openai, "OpenAI"), self.assertLogs("routers.content", "ERROR"):
            response = self.client.post("/content/evaluate/11", json={})
        events = [json.loads(line) for line in response.text.splitlines()]
        self.assertEqual(events[-1]["type"], "error")
        self.sources.save_graphic_evaluation.assert_not_awaited()
        self.optimize.assert_not_awaited()

    def test_new_complex_graphic_is_not_evaluated_or_saved(self) -> None:
        self.sources.evaluation_sources.return_value = [
            content.GraphicEvaluationSource(1, "new.png", "image/png", None, None, None),
        ]
        self.sources.source_text.return_value = content.SourceText(1, "Research", "fingerprint", 8)
        self.posters.content.return_value = ([], [])
        self.sources.graphic_source.return_value = (sample_png(), "image/png")
        with patch.object(routes.poster_graphics, "image_complexity", return_value={
            "score": 0.2, "threshold": 0.1, "too_complex": True,
        }), patch.object(routes.poster_graphics, "image_legibility", return_value={
            "score": 1.0, "threshold": 0.95, "below_threshold": False,
        }), patch.object(routes.openai, "OpenAI") as client, patch.object(
            routes.graphic_evaluation, "evaluate_image",
        ) as evaluate:
            response = self.client.post("/content/evaluate/11", json={})
        events = [json.loads(line) for line in response.text.splitlines()]
        self.assertEqual([event["type"] for event in events],
                         ["start", "result", "complete"])
        self.assertEqual(events[0]["total"], 0)
        self.assertTrue(events[1]["complexity"]["too_complex"])
        self.assertIsNone(events[1]["evaluation"])
        client.assert_not_called()
        evaluate.assert_not_called()
        self.sources.save_graphic_evaluation.assert_not_awaited()
        self.sources.mark_graphic_unusable.assert_awaited_once_with(7, 11, 1, None)

    def test_new_low_legibility_graphic_is_not_evaluated_or_saved(self) -> None:
        self.sources.evaluation_sources.return_value = [
            content.GraphicEvaluationSource(1, "new.png", "image/png", None, None, None),
        ]
        self.sources.source_text.return_value = content.SourceText(1, "Research", "fingerprint", 8)
        self.posters.content.return_value = ([], [])
        self.sources.graphic_source.return_value = (sample_png(), "image/png")
        with patch.object(routes.poster_graphics, "image_complexity", return_value={
            "score": 0.1, "threshold": 0.5, "too_complex": False,
        }), patch.object(routes.poster_graphics, "image_legibility", return_value={
            "score": 0.8, "threshold": 0.95, "below_threshold": True,
        }), patch.object(routes.openai, "OpenAI") as client, patch.object(
            routes.graphic_evaluation, "evaluate_image",
        ) as evaluate:
            response = self.client.post("/content/evaluate/11", json={})
        events = [json.loads(line) for line in response.text.splitlines()]
        self.assertEqual(events[0]["total"], 0)
        self.assertEqual(events[1]["type"], "result")
        self.assertIsNone(events[1]["evaluation"])
        self.assertTrue(events[1]["legibility"]["below_threshold"])
        client.assert_not_called()
        evaluate.assert_not_called()
        self.sources.save_graphic_evaluation.assert_not_awaited()

    def test_unsuitable_graphics_are_marked_unusable_before_completion(self) -> None:
        def assessment(methods: str, results: str) -> dict:
            return {
                "image_analysis": {"classification": "image", "math_expressions": []},
                "evaluations": {
                    "materials_and_methods": {"rating": methods},
                    "results": {"rating": results},
                },
            }

        self.sources.evaluation_sources.return_value = [
            content.GraphicEvaluationSource(1, "complex.png", "image/png", None, None, "one"),
            content.GraphicEvaluationSource(2, "cached.png", "image/png", None,
                                            assessment("weakly", "somewhat"), "two"),
            content.GraphicEvaluationSource(3, "new.png", "image/png", None, None, "three"),
            content.GraphicEvaluationSource(4, "suitable.png", "image/png", None,
                                            assessment("weakly", "significantly"), "four"),
        ]
        self.sources.source_text.return_value = content.SourceText(1, "Research", "fingerprint", 8)
        self.posters.content.return_value = ([], [])
        self.sources.graphic_source.side_effect = lambda uid, pid, sid: (bytes([sid]), "image/png")
        self.sources.save_graphic_evaluation.return_value = True
        self.sources.mark_graphic_unusable.return_value = True
        with patch.object(routes.poster_graphics, "image_complexity", side_effect=lambda data, **kwargs: {
            "score": 0.6 if data == b"\x01" else 0.1, "threshold": 0.5,
            "too_complex": data == b"\x01",
        }), patch.object(routes.poster_graphics, "image_legibility", return_value={
            "score": 1.0, "threshold": 0.95, "below_threshold": False,
        }), patch.object(routes.openai, "OpenAI"), patch.object(
            routes.graphic_evaluation, "evaluate_image",
            return_value=Mock(model_dump=Mock(return_value=assessment("none", "weakly"))),
        ):
            response = self.client.post("/content/evaluate/11", json={})
        events = [json.loads(line) for line in response.text.splitlines()]
        self.assertEqual(events[-1]["type"], "complete")
        self.assertEqual(
            [call.args for call in self.sources.mark_graphic_unusable.await_args_list],
            [
                (7, 11, 1, "one"),
                (7, 11, 2, "two", content.graphic_evaluation_hash(
                    "fingerprint", "No Materials and Methods text was provided.",
                    "No Results text was provided.", "two",
                )),
            ],
        )
        self.assertEqual(
            sorted(call.args[2] for call in self.sources.save_graphic_evaluation.await_args_list),
            [3],
        )

    def test_cannot_complete_when_marking_unsuitable_graphic_fails(self) -> None:
        self.sources.evaluation_sources.return_value = [
            content.GraphicEvaluationSource(1, "complex.png", "image/png", None, None, "digest"),
        ]
        self.sources.source_text.return_value = content.SourceText(1, "Research", "fingerprint", 8)
        self.posters.content.return_value = ([], [])
        self.sources.graphic_source.return_value = (sample_png(), "image/png")
        self.sources.mark_graphic_unusable.return_value = False
        with patch.object(routes.poster_graphics, "image_complexity", return_value={
            "score": 0.6, "threshold": 0.5, "too_complex": True,
        }), patch.object(routes.poster_graphics, "image_legibility", return_value={
            "score": 1.0, "threshold": 0.95, "below_threshold": False,
        }), self.assertLogs("routers.content", "ERROR"):
            response = self.client.post("/content/evaluate/11", json={})
        self.assertEqual(json.loads(response.text.splitlines()[-1])["type"], "error")

    def test_jpeg_chart_is_scored_again_after_png_normalization(self) -> None:
        import cv2
        import numpy as np

        evaluation_result = {
            "image_analysis": {"classification": "chart", "math_expressions": []},
            "evaluations": {
                "materials_and_methods": {"rating": "significantly"},
                "results": {"rating": "none"},
            },
        }
        self.sources.evaluation_sources.return_value = [
            content.GraphicEvaluationSource(1, "chart.jpg", "image/jpeg", None, None, None),
        ]
        self.sources.source_text.return_value = content.SourceText(1, "Research", "fingerprint", 8)
        self.posters.content.return_value = ([], [])
        self.sources.save_graphic_evaluation.return_value = True
        image = np.random.default_rng(12).integers(0, 256, (100, 100), dtype=np.uint8)
        _, jpeg = cv2.imencode(".jpg", image)
        self.sources.graphic_source.side_effect = [(jpeg.tobytes(), "image/jpeg"), (sample_png(), "image/png")]
        with patch.object(routes.poster_graphics, "image_complexity", side_effect=[
            {"score": 0.001, "threshold": 0.01, "too_complex": False},
            {"score": 0, "threshold": 0.01, "too_complex": False},
        ]), patch.object(routes.poster_graphics, "image_legibility", side_effect=[
            {"score": 1.0, "threshold": 0.95, "below_threshold": False},
            {"score": 0.8, "threshold": 0.95, "below_threshold": True},
        ]), \
                patch.object(routes.openai, "OpenAI"), \
                patch.object(routes.graphic_evaluation, "evaluate_image",
                             return_value=Mock(model_dump=Mock(return_value=evaluation_result))):
            response = self.client.post("/content/evaluate/11", json={})
        events = [json.loads(line) for line in response.text.splitlines()]
        self.assertEqual(events[2]["complexity"]["score"], 0)
        self.assertFalse(events[2]["complexity"]["too_complex"])
        self.assertTrue(events[2]["legibility"]["below_threshold"])
        self.assertEqual(self.sources.graphic_source.await_count, 2)
        self.sources.mark_graphic_unusable.assert_awaited_once_with(
            7, 11, 1, content.source_hash(sample_png()),
        )

    def test_graphic_evaluation_recalculates_saved_results_without_latex_field(self) -> None:
        legacy_result = {
            "image_analysis": {"classification": "image"},
            "evaluations": {},
        }
        evaluation_result = {
            "image_analysis": {"classification": "chart", "math_expressions": []},
            "evaluations": {},
        }
        expected_hash = content.graphic_evaluation_hash(
            "fingerprint", "No Materials and Methods text was provided.",
            "No Results text was provided.", None,
        )
        self.sources.evaluation_sources.return_value = [
            content.GraphicEvaluationSource(
                1, "saved.png", "image/png", None, legacy_result, None,
            ),
        ]
        self.sources.source_text.return_value = content.SourceText(
            1, "Original research context", "fingerprint", 27,
        )
        self.posters.content.return_value = ([], [])
        self.sources.graphic_source.return_value = (sample_png(), "image/png")
        self.sources.save_graphic_evaluation.return_value = True
        with patch.object(routes.openai, "OpenAI"), patch.object(
            routes.poster_graphics, "image_legibility", return_value={
                "score": 1.0, "threshold": 0.95, "below_threshold": False,
            },
        ), patch.object(
            routes.graphic_evaluation, "evaluate_image",
            return_value=Mock(model_dump=Mock(return_value=evaluation_result)),
        ) as evaluate:
            response = self.client.post("/content/evaluate/11", json={})
        events = [json.loads(line) for line in response.text.splitlines()]
        self.assertEqual(
            [event["type"] for event in events],
            ["start", "progress", "result", "complete"],
        )
        self.assertEqual(events[2]["evaluation"]["image_analysis"]["classification"], "chart")
        evaluate.assert_called_once()
        self.sources.save_graphic_evaluation.assert_awaited_once_with(
            7, 11, 1, evaluation_result, expected_hash,
        )

    def test_graphic_evaluation_reuses_current_results_and_reevaluates_stale_results(self) -> None:
        evaluation_result = {
            "image_analysis": {"classification": "image", "math_expressions": []},
            "evaluations": {},
        }
        expected_hash = content.graphic_evaluation_hash(
            "fingerprint", "No Materials and Methods text was provided.",
            "No Results text was provided.", None,
        )
        self.sources.evaluation_sources.return_value = [
            content.GraphicEvaluationSource(
                1, "saved.png", "image/png", None, evaluation_result, None,
            ),
            content.GraphicEvaluationSource(
                2, "stale.png", "image/png", None, None, None,
            ),
        ]
        self.sources.source_text.return_value = content.SourceText(
            1, "Original research context", "fingerprint", 27,
        )
        self.posters.content.return_value = ([], [])
        self.sources.graphic_source.return_value = (sample_png(), "image/png")
        self.sources.save_graphic_evaluation.return_value = True
        with patch.object(routes.openai, "OpenAI"), patch.object(
            routes.poster_graphics, "image_legibility", return_value={
                "score": 1.0, "threshold": 0.95, "below_threshold": False,
            },
        ), patch.object(
            routes.graphic_evaluation, "evaluate_image",
            return_value=Mock(model_dump=Mock(return_value=evaluation_result)),
        ) as evaluate:
            response = self.client.post("/content/evaluate/11", json={})
        events = [json.loads(line) for line in response.text.splitlines()]
        self.assertEqual([event["type"] for event in events], [
            "start", "result", "progress", "result", "complete",
        ])
        self.assertEqual(events[1]["source"]["sid"], 1)
        self.assertEqual(events[3]["source"]["sid"], 2)
        evaluate.assert_called_once()
        self.assertEqual([call.args for call in self.sources.graphic_source.await_args_list],
                         [(7, 11, 1), (7, 11, 2)])
        self.sources.save_graphic_evaluation.assert_awaited_once_with(
            7, 11, 2, evaluation_result, expected_hash,
        )

    def test_resumed_evaluation_finishes_only_graphics_not_saved_before_interruption(self) -> None:
        evaluation_result = {
            "image_analysis": {"classification": "image", "math_expressions": []},
            "evaluations": {},
        }
        expected_hash = content.graphic_evaluation_hash(
            "fingerprint", "No Materials and Methods text was provided.",
            "No Results text was provided.", None,
        )
        self.sources.evaluation_sources.return_value = [
            content.GraphicEvaluationSource(
                sid, f"image-{sid}.png", "image/png", None, None, None,
            )
            for sid in (1, 2)
        ]
        self.sources.source_text.return_value = content.SourceText(
            1, "Original research context", "fingerprint", 27,
        )
        self.posters.content.return_value = ([], [])
        self.sources.graphic_source.return_value = (sample_png(), "image/png")

        async def save_result(uid, pid, sid, result, fingerprint):
            self.sources.evaluation_sources.return_value[sid - 1] = content.GraphicEvaluationSource(
                sid, f"image-{sid}.png", "image/png", None, result, None,
            )
            return True

        self.sources.save_graphic_evaluation.side_effect = save_result
        parsed = Mock(model_dump=Mock(return_value=evaluation_result))
        with patch.object(routes.openai, "OpenAI"), patch.object(
            routes.poster_graphics, "image_legibility", return_value={
                "score": 1.0, "threshold": 0.95, "below_threshold": False,
            },
        ), patch.object(
            routes.graphic_evaluation, "evaluate_image",
            side_effect=[parsed, RuntimeError("Interrupted")],
        ), self.assertLogs("routers.content", "ERROR"), \
                patch.dict(os.environ, {"OPENAI_EVALUATE_CONCURRENCY": "1"}):  # first graphic succeeds
            response = self.client.post("/content/evaluate/11", json={})
        self.assertEqual(json.loads(response.text.splitlines()[-1])["type"], "error")
        self.sources.save_graphic_evaluation.assert_awaited_once_with(
            7, 11, 1, evaluation_result, expected_hash,
        )

        self.posters.set_resumption.reset_mock()
        response = self.client.get("/content/evaluate?xyzzy=arpa")
        self.assertEqual(response.status_code, 200)
        self.posters.set_resumption.assert_awaited_once_with(
            7, 11, "http://testserver/content/evaluate?xyzzy=arpa",
        )
        self.sources.graphic_source.reset_mock()
        with patch.object(routes.openai, "OpenAI"), patch.object(
            routes.poster_graphics, "image_legibility", return_value={
                "score": 1.0, "threshold": 0.95, "below_threshold": False,
            },
        ), patch.object(
            routes.graphic_evaluation, "evaluate_image", return_value=parsed,
        ) as evaluate:
            response = self.client.post("/content/evaluate/11", json={})
        events = [json.loads(line) for line in response.text.splitlines()]
        self.assertEqual([event["type"] for event in events], [
            "start", "result", "progress", "result", "complete",
        ])
        self.assertEqual([call.args for call in self.sources.graphic_source.await_args_list],
                         [(7, 11, 1), (7, 11, 2)])
        evaluate.assert_called_once()

    def test_source_image_route_is_owner_checked_and_private(self) -> None:
        self.sources.graphic_source.return_value = (b"image-bytes", "image/png")
        response = self.client.get("/content/1/image")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"image-bytes")
        self.assertEqual(response.headers["content-type"], "image/png")
        self.assertEqual(response.headers["cache-control"], "private, no-store")
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")
        self.sources.graphic_source.assert_awaited_once_with(7, 11, 1)
        self.sources.graphic_source.return_value = None
        self.assertEqual(self.client.get("/content/99/image").status_code, 404)


class EvaluationModelTests(unittest.TestCase):
    def test_math_classification_includes_latex_expressions(self) -> None:
        criteria = {
            key: "Assessment." for key in (
                "relevance", "technical_accuracy", "specificity", "completeness",
                "evidentiary_support", "potential_for_misinterpretation",
            )
        }
        section = {
            "rating": "significantly", "explanation": "Supports the methods.",
            "criteria": criteria, "supported_elements": [], "limitations": [],
            "suggested_improvements": [],
        }
        response = EvaluationResponse.model_validate({
            "image_analysis": {
                "classification": "math expression",
                "math_expressions": [r"E=mc^2", r"\frac{1}{2}"],
                "type": "Equation", "description": "Two equations.",
                "research_context": "Research.",
            },
            "evaluations": {
                "materials_and_methods": section,
                "results": section,
            },
        })
        self.assertEqual(
            response.image_analysis.math_expressions,
            [r"E=mc^2", r"\frac{1}{2}"],
        )


class SourceFileTests(unittest.TestCase):
    def test_hash_handles_text_and_bytes_consistently(self) -> None:
        self.assertEqual(content.source_hash("résumé"), content.source_hash("résumé".encode()))
        self.assertEqual(len(content.source_hash(b"research")), 64)

    def test_all_supported_formats_validate_and_reject_mismatches(self) -> None:
        headers = {
            ".pdf": b"%PDF-1.7", ".png": b"\x89PNG\r\n\x1a\n",
            ".jpg": b"\xff\xd8\xff", ".jpeg": b"\xff\xd8\xff",
            ".tif": b"II*\0", ".tiff": b"MM\0*",
            ".md": b"# Research",
        }
        for suffix in content.FORMATS:
            if suffix in headers:
                data = headers[suffix]
            else:
                buffer = io.BytesIO()
                with zipfile.ZipFile(buffer, "w") as archive:
                    prefix = {".docx": "word/", ".pptx": "ppt/", ".xlsx": "xl/", ".xlsm": "xl/"}.get(suffix, "Index/")
                    archive.writestr(prefix + "document.xml", "document")
                data = buffer.getvalue()
            with self.subTest(suffix=suffix):
                self.assertEqual(content.validate_file("source" + suffix, data), content.FORMATS[suffix])
                with self.assertRaises(ValueError):
                    content.validate_file("source" + suffix, b"")
                if suffix != ".md":
                    with self.assertRaises(ValueError):
                        content.validate_file("source" + suffix, b"not this file format")
        with self.assertRaises(ValueError):
            content.validate_file("file.md", b"\xff")
        with self.assertRaises(ValueError):
            content.validate_file("file.md", b"binary\0text")

    def test_local_files_are_uuid_named_and_sharded_across_ten_directories(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"SOURCES_DIR": directory, "GCS_BUCKET": ""}):
            files = content.SourceFiles()
            files.prepare_directories()
            self.assertEqual(
                {path.name for path in Path(directory).iterdir()},
                {str(shard) for shard in range(10)},
            )
            for number in range(10):
                fileid = uuid.UUID(int=number)
                uri = files.put(fileid, b"source", "application/pdf")
                self.assertEqual(Path(uri).relative_to(Path(directory).resolve()).as_posix(), f"{number}/{fileid}")
                self.assertEqual(Path(uri).read_bytes(), b"source")
                files.delete(uri)
                self.assertFalse(Path(uri).exists())
                files.delete(uri)

    def test_local_delete_preserves_permission_errors(self) -> None:
        with patch.object(Path, "unlink", side_effect=PermissionError("denied")):
            with self.assertRaises(PermissionError):
                content.SourceFiles().delete("/sources/one")

    def test_gcs_uses_configured_bucket_and_uuid_key(self) -> None:
        client = Mock()
        with patch.dict(os.environ, {"GCS_BUCKET": "source-test"}), patch.object(content.storage, "Client", return_value=client):
            files = content.SourceFiles()
            fileid = uuid.UUID(int=17)
            uri = files.put(fileid, b"source", "application/pdf")
            self.assertEqual(uri, f"gs://source-test/7/{fileid}")
            client.bucket.assert_called_with("source-test")
            client.bucket().blob.assert_called_with(f"7/{fileid}")
            client.bucket().blob().upload_from_string.assert_called_once_with(
                b"source", content_type="application/pdf", if_generation_match=0, timeout=60,
            )
            files.delete(uri)
            client.bucket().blob().delete.assert_called_once_with(timeout=60)

    def test_gcs_delete_tolerates_only_missing_objects(self) -> None:
        client = Mock()
        with patch.object(content.storage, "Client", return_value=client):
            files = content.SourceFiles()
            client.bucket().blob().delete.side_effect = NotFound("missing")
            files.delete("gs://source-test/one")
            for error in (Forbidden("denied"), ServiceUnavailable("down")):
                with self.subTest(error=type(error).__name__):
                    client.bucket().blob().delete.side_effect = error
                    with self.assertRaises(type(error)):
                        files.delete("gs://source-test/one")


class SourceStoreTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        for name, value in (
            ("extract", Mock(return_value=content.processing.Processed(text="text"))),
            ("summarize", AsyncMock(return_value="Summary")),
        ):
            mocked = patch.object(content.processing, name, value)
            mocked.start()
            self.addCleanup(mocked.stop)

    async def test_cached_unusable_verdict_rejects_changed_inputs_or_assessments(self) -> None:
        for current_hash, current_assessments, expected in (
            ("changed", 2, False), ("expected", 1, False), ("expected", 2, True),
        ):
            with self.subTest(current_hash=current_hash, current_assessments=current_assessments):
                store = content.SourceStore()
                connection = AsyncMock()
                locked, assessments, updated = AsyncMock(), AsyncMock(), AsyncMock()
                locked.fetchone.return_value = ("digest",)
                assessments.fetchone.return_value = (current_assessments,)
                updated.fetchone.return_value = (1,)
                connection.execute.side_effect = [locked, assessments, updated]
                with patch.object(store, "_connect", AsyncMock(return_value=connection)), \
                        patch.object(store, "_graphic_evaluation_hash", AsyncMock(return_value=current_hash)):
                    result = await store.mark_graphic_unusable(7, 11, 1, "digest", "expected")
                self.assertEqual(result, expected)
                if current_hash == "expected":
                    query = connection.execute.await_args_list[1].args[0]
                    self.assertIn("a.rating NOT IN", query)
                    self.assertIn("section.updated > a.created", query)

    async def test_list_sources_scopes_owner_and_poster_and_orders_chronologically(self) -> None:
        store = content.SourceStore()
        connection = AsyncMock()
        connection.execute.return_value.fetchall.return_value = [
            (1, "file.md", "text/markdown", 4, "now", None, None, None, None,
             "text", True, 0.75),
        ]
        with patch.object(store, "_connect", AsyncMock(return_value=connection)):
            items = await store.list_sources(7, 11)
        self.assertEqual(items, [
            content.Source(1, "file.md", "text/markdown", 4, "now",
                           kind="text", legibility=0.75),
        ])
        statement, params = connection.execute.call_args.args
        self.assertIn("poster_access(p.uid, p.pid, %s) AND p.pid = %s", statement)
        self.assertIn("ORDER BY s.added, s.sid", statement)
        self.assertEqual(params, (7, 11))

    async def test_graphic_previews_do_not_require_evaluation_columns(self) -> None:
        store = content.SourceStore()
        connection = AsyncMock()
        connection.execute.return_value.fetchall.return_value = [
            (
                21, "chart.png", "image/png", "image", "A chart", None,
                None, None, None, None, None, None, None, None, None, None,
                datetime(2026, 11, 10, tzinfo=timezone.utc), None, [], None,
            ),
            (
                22, "paper figure.jpg", "image/jpeg", "image", None, 1,
                None, None, None, None, None, None, None, None, None, None,
                datetime(2026, 11, 10, tzinfo=timezone.utc), None, [], None,
            ),
        ]
        with patch.object(store, "_connect", AsyncMock(return_value=connection)):
            items = await store.graphic_sources(7, 11)
        self.assertEqual(items, [
            content.GraphicSource(
                21, "chart.png", "image/png", "image", "A chart", None, "png", {},
            ),
            content.GraphicSource(
                22, "paper figure.jpg", "image/jpeg", "image", None, 1, "jpg", {},
            ),
        ])
        statement, params = connection.execute.await_args.args
        self.assertNotIn("evaluation", statement)
        self.assertIn("LEFT JOIN assessment a", statement)
        self.assertIn("poster_access(p.uid, p.pid, %s) AND p.pid = %s", statement)
        self.assertIn("s.width IS NOT NULL", statement)
        self.assertIn("s.height IS NOT NULL", statement)
        self.assertIn("s.storage_uri IS NOT NULL", statement)
        self.assertIn(
            "s.mimetype IN ('image/svg+xml', 'image/png', 'image/jpeg', 'image/gif')",
            statement,
        )
        self.assertIn("s.kind <> 'thumbnail'", statement)
        self.assertIn("coalesce(s.filename, parent.filename, 'Untitled source')", statement)
        self.assertIn("ORDER BY (s.parent IS NOT NULL), s.sid, a.section", statement)
        self.assertEqual(params, (*content.MATH_EXPRESSIONS_PARAMS, 7, 11))

    async def test_graphic_sources_include_only_current_assessments(self) -> None:
        store = content.SourceStore()
        connection = AsyncMock()
        cursor = AsyncMock()
        updated = datetime(2026, 11, 10, tzinfo=timezone.utc)

        def row(section: str, created: datetime) -> tuple:
            return (
                21, "chart.png", "image/png", "chart", "A chart", None,
                section, "highly", "Supports results.", {"relevance": "Relevant"},
                ["Data"], ["None"], ["Add a key"], created, updated, updated, updated, None, [],
                None,
            )

        cursor.fetchall.return_value = [
            row("materials and methods", updated),
            row("results", updated.replace(day=9)),
        ]
        connection.execute.return_value = cursor
        with patch.object(store, "_connect", AsyncMock(return_value=connection)):
            graphic = (await store.graphic_sources(7, 11))[0]

        self.assertEqual(graphic.type, "png")
        self.assertEqual(graphic.assessments, {
            "materials and methods": {
                "rating": "highly",
                "explanation": "Supports results.",
                "criteria": {"relevance": "Relevant"},
                "supported_elements": ["Data"],
                "limitations": ["None"],
                "suggested_improvements": ["Add a key"],
            },
        })
        self.assertEqual(graphic.stale_assessments, [])
        with patch.object(store, "_connect", AsyncMock(return_value=connection)):
            previous = (await store.graphic_sources(
                7, 11, include_stale_assessments=True,
            ))[0]
        self.assertEqual(set(previous.assessments), {"materials and methods", "results"})
        self.assertEqual(previous.assessments["results"]["rating"], "highly")
        self.assertEqual(previous.stale_assessments, ["results"])

    async def test_graphic_sources_use_evaluated_or_extracted_latex(self) -> None:
        store = content.SourceStore()
        connection = AsyncMock()
        updated = datetime(2026, 11, 10, tzinfo=timezone.utc)

        def row(sid: int, kind: str, text: str | None, expressions: list[str]) -> tuple:
            return (
                sid, "formula.png", "image/png", kind, None, None,
                None, None, None, None, None, None, None, None, None, None,
                updated, text, expressions, None,
            )

        connection.execute.return_value.fetchall.return_value = [
            row(1, "math expression", "old", [r"E=mc^2", r"\frac{1}{2}"]),
            row(2, "math expression", r"x^2", []),
            row(3, "math expression", "   ", []),
            row(4, "image", "not a formula", []),
            row(5, "table", "<table><tr><td>Table</td></tr></table>", []),
        ]
        with patch.object(store, "_connect", AsyncMock(return_value=connection)):
            graphics = await store.graphic_sources(7, 11)

        self.assertEqual([graphic.math_expressions for graphic in graphics], [
            [r"E=mc^2", r"\frac{1}{2}"], [r"x^2"], [], [], [],
        ])
        self.assertEqual(
            graphics[4].table_html,
            "<table><tbody><tr><td>Table</td></tr></tbody></table>",
        )
        statement, _ = connection.execute.await_args.args
        self.assertIn("formula.pid = s.pid AND formula.parent = s.sid", statement)
        self.assertIn("ORDER BY formula.sid", statement)

    def test_graphic_types_follow_source_classification_and_image_format(self) -> None:
        for values, expected in (
            (("image/svg+xml", "image", "figure.svg"), "svg"),
            (("image/png", "table", "table.png"), "tables"),
            (("image/png", "math expression", "formula.png"), "math"),
            (("image/jpeg", "image", "photo.jpeg"), "jpeg"),
            (("image/jpeg", "image", "photo.jpg"), "jpg"),
            (("image/gif", "image", "animation.gif"), "gif"),
            (("text/plain", "image", "figure.txt"), None),
        ):
            with self.subTest(values=values):
                self.assertEqual(content.graphic_type(*values), expected)

    async def test_evaluation_sources_rebuilds_results_from_current_assessments(self) -> None:
        store = content.SourceStore()
        connection = AsyncMock()
        cursor = AsyncMock()
        updated = datetime(2026, 11, 10, tzinfo=timezone.utc)
        criteria = {"relevance": "Relevant"}

        def assessment_row(section: str, rating: str) -> tuple:
            return (
                21, "figure.png", "image/png", None, "table", "A table",
                "digest", [], section, rating, "Assessment explanation.",
                criteria, ["Supported"], ["Limitation"], ["Improvement"],
                updated, updated, updated, updated,
                "<table><tr><td>Data</td></tr></table><script>alert(1)</script>", 300.0, None,
            )

        rows = [
            assessment_row("materials and methods", "significantly"),
            assessment_row("results", "highly"),
        ]
        stale_rows = [
            (*row[:17], updated.replace(day=11), *row[18:])
            for row in rows
        ]
        cursor.fetchall.side_effect = [rows, stale_rows]
        connection.execute.return_value = cursor
        with patch.object(store, "_connect", AsyncMock(return_value=connection)):
            graphic = (await store.evaluation_sources(7, 11))[0]
            stale_graphic = (await store.evaluation_sources(7, 11))[0]

        self.assertEqual(graphic.type, "tables")
        self.assertEqual(graphic.dpi, 300.0)
        self.assertEqual(
            graphic.table_html,
            "<table><tbody><tr><td>Data</td></tr></tbody></table>alert(1)",
        )
        self.assertEqual(graphic.evaluation, {
            "image_analysis": {
                "classification": "table",
                "description": "A table",
                "math_expressions": [],
            },
            "evaluations": {
                "materials_and_methods": {
                    "rating": "significantly",
                    "explanation": "Assessment explanation.",
                    "criteria": criteria,
                    "supported_elements": ["Supported"],
                    "limitations": ["Limitation"],
                    "suggested_improvements": ["Improvement"],
                },
                "results": {
                    "rating": "highly",
                    "explanation": "Assessment explanation.",
                    "criteria": criteria,
                    "supported_elements": ["Supported"],
                    "limitations": ["Limitation"],
                    "suggested_improvements": ["Improvement"],
                },
            },
        })
        self.assertIsNone(stale_graphic.evaluation)
        statement, params = connection.execute.await_args.args
        self.assertNotIn("s.evaluation", statement)
        self.assertNotIn("evaluation_hash", statement)
        self.assertIn("LEFT JOIN assessment a", statement)
        self.assertIsNone(graphic.exact_latex)
        self.assertEqual(
            params,
            (*content.MATH_EXPRESSIONS_PARAMS, f"{content.EXACT_MATH_FILENAME_PREFIX}%", 7, 11),
        )

    async def test_thumbnail_replacement_does_not_require_evaluation_columns(self) -> None:
        store = content.SourceStore()
        connection = AsyncMock()
        updated = datetime(2026, 11, 10, tzinfo=timezone.utc)
        owner, state, existing, saved = (AsyncMock() for _ in range(4))
        owner.fetchone.return_value = (11,)
        state.fetchone.return_value = (updated, None, None)
        existing.fetchone.return_value = (22, "/sources/old-thumbnail")
        connection.execute.side_effect = [owner, state, existing, saved]
        files = Mock()
        files.put.return_value = "/sources/new-thumbnail"
        with patch.object(store, "_connect", AsyncMock(return_value=connection)), \
                patch.object(content, "SourceFiles", return_value=files), \
                patch.object(content.processing, "image_dimensions", return_value=(640, 480)), \
                patch.object(content.processing, "image_dpi", return_value=None), \
                patch.object(content.processing, "image_complexity_score", return_value=0.25), \
                patch.object(content.processing, "image_legibility_score", return_value=0.8):
            self.assertTrue(await store.save_thumbnail(
                7, 11, b"\x89PNG\r\n\x1a\nimage", (updated, None),
            ))
        statement, params = connection.execute.await_args_list[-1].args
        self.assertNotIn("evaluation", statement)
        self.assertIn("legibility = %s", statement)
        self.assertEqual(params[-2], 0.8)
        self.assertEqual(params[-1], 22)
        files.delete.assert_called_once_with("/sources/old-thumbnail")

    async def test_delete_removes_source_files_before_deleting_poster_record(self) -> None:
        store = content.SourceStore()
        connection = AsyncMock()
        owner, poster, sources, memory, deleted = (
            AsyncMock(), AsyncMock(), AsyncMock(), AsyncMock(), AsyncMock(),
        )
        owner.fetchone.return_value = (7,)
        poster.fetchone.return_value = (11,)
        memory.fetchone.return_value = (None,)
        deleted.fetchone.return_value = (11,)
        with tempfile.TemporaryDirectory() as directory:
            paths = [Path(directory) / "one", Path(directory) / "two"]
            for path in paths:
                path.write_bytes(b"source")
            sources.fetchall.return_value = [(str(path),) for path in paths]
            poster_delete_saw_missing_files = []
            responses = iter((owner, poster, sources, memory, deleted))

            async def execute(statement: str, params: tuple = ()) -> AsyncMock:
                if isinstance(statement, str) and statement.startswith("DELETE FROM poster WHERE"):
                    poster_delete_saw_missing_files.append(
                        all(not path.exists() for path in paths)
                    )
                return next(responses)

            connection.execute.side_effect = execute
            with patch.object(store, "_connect", AsyncMock(return_value=connection)):
                self.assertTrue(await store.delete(7, 11))

            self.assertEqual(poster_delete_saw_missing_files, [True])
            self.assertIn(
                "SELECT DISTINCT storage_uri FROM source",
                connection.execute.await_args_list[2].args[0],
            )

    async def test_delete_keeps_poster_record_when_source_file_cannot_be_removed(self) -> None:
        store = content.SourceStore()
        connection = AsyncMock()
        owner, poster, sources = AsyncMock(), AsyncMock(), AsyncMock()
        owner.fetchone.return_value = (7,)
        poster.fetchone.return_value = (11,)
        sources.fetchall.return_value = [("/sources/one",)]
        connection.execute.side_effect = [owner, poster, sources]
        with tempfile.TemporaryDirectory() as directory:
            source_path = Path(directory) / "source"
            source_path.write_bytes(b"source")
            sources.fetchall.return_value = [(str(source_path),)]
            with patch.object(store, "_connect", AsyncMock(return_value=connection)), \
                    patch.object(content, "run_in_threadpool", AsyncMock(side_effect=OSError("permission denied"))):
                with self.assertRaises(content.SourceDeletionError):
                    await store.delete(7, 11)
        self.assertEqual(connection.execute.await_count, 3)

    async def test_delete_missing_source_still_removes_memory_and_poster(self) -> None:
        store = content.SourceStore()
        connection = AsyncMock()
        owner, poster, sources, memory, cleared, deleted = (
            AsyncMock(), AsyncMock(), AsyncMock(), AsyncMock(), AsyncMock(), AsyncMock(),
        )
        poster.fetchone.return_value = (11,)
        memory.fetchone.return_value = (f"{store.schema}.poster_memory",)
        deleted.fetchone.return_value = (11,)
        connection.execute.side_effect = [owner, poster, sources, memory, cleared, deleted]
        with tempfile.TemporaryDirectory() as directory:
            sources.fetchall.return_value = [(str(Path(directory) / "missing"),)]
            with patch.object(store, "_connect", AsyncMock(return_value=connection)):
                self.assertTrue(await store.delete(7, 11))
        memory_statement, memory_params = connection.execute.await_args_list[4].args
        self.assertIn("poster_memory", memory_statement.as_string())
        self.assertEqual(memory_params, (11,))
        self.assertEqual(connection.execute.await_args_list[5].args, (
            "DELETE FROM poster WHERE uid = %s AND pid = %s RETURNING pid", (7, 11),
        ))

    async def test_failed_database_insert_removes_saved_file(self) -> None:
        store = content.SourceStore()
        connection = AsyncMock()
        owner, poster = AsyncMock(), AsyncMock()
        owner.fetchone.return_value = (7,)
        poster.fetchone.return_value = (11,)
        connection.execute.side_effect = [owner, poster, psycopg.OperationalError("down")]
        files = Mock()
        files.put.return_value = "/sources/1/test"
        with patch.object(store, "_connect", AsyncMock(return_value=connection)), patch.object(content, "SourceFiles", return_value=files):
            with self.assertRaises(psycopg.OperationalError):
                await store.add(7, 11, "file.md", b"text")
        files.delete.assert_called_once_with("/sources/1/test")

    async def test_upscaled_source_stores_new_bytes_and_parent_metadata(self) -> None:
        store = content.SourceStore()
        connection = AsyncMock()
        parent, inserted, updated = AsyncMock(), AsyncMock(), AsyncMock()
        parent.fetchone.return_value = (
            11, "chart", "figure.jpg", "text", "description", True, 100,
            content.source_hash(b"original"),
        )
        inserted.fetchone.return_value = (
            22, "figure-upscaled.png", "image/png", 8, "now", 7,
            "description", 20, 40, "chart", True, 0.8,
        )
        connection.execute.side_effect = [parent, inserted, updated]
        with tempfile.TemporaryDirectory() as directory, \
                patch.dict(os.environ, {"SOURCES_DIR": directory}, clear=False), \
                patch.dict(os.environ, {"GCS_BUCKET": ""}), \
                patch.object(store, "_connect", AsyncMock(return_value=connection)), \
                patch.object(content.processing, "image_complexity_score", return_value=0.25), \
                patch.object(content.processing, "image_legibility_score", return_value=0.8):
            result = await store.add_upscaled(3, 7, b"original", b"new data", (20, 40), 2)
            params = connection.execute.await_args_list[1].args[1]
            self.assertEqual(Path(params[8]).read_bytes(), b"new data")

        self.assertEqual(result.sid, 22)
        self.assertEqual(params[:6], (11, "chart", 7, "figure-upscaled.png", "image/png", 8))
        self.assertIsInstance(params[6], uuid.UUID)
        self.assertEqual(params[7], content.source_hash(b"new data"))
        self.assertEqual(params[9:17], ("text", "description", 20, 40, True, 200, 0.25, 0.8))
        statement, values = connection.execute.await_args_list[2].args
        self.assertIn("embedding = parent.embedding", statement)
        self.assertEqual(values, (22, 7))

    async def test_upscaled_source_cleans_file_after_database_failure(self) -> None:
        store = content.SourceStore()
        connection = AsyncMock()
        parent = AsyncMock()
        parent.fetchone.return_value = (
            11, "image", "figure.png", None, None, True, None,
            content.source_hash(b"original"),
        )
        connection.execute.side_effect = [parent, psycopg.OperationalError("down")]
        files = Mock()
        files.put.return_value = "/sources/new"
        with patch.object(store, "_connect", AsyncMock(return_value=connection)), \
                patch.object(content, "SourceFiles", return_value=files), \
                patch.object(content.processing, "image_complexity_score", return_value=0.25), \
                patch.object(content.processing, "image_legibility_score", return_value=0.8):
            with self.assertRaises(psycopg.OperationalError):
                await store.add_upscaled(3, 7, b"original", b"new", (20, 40), 2)
        files.delete.assert_called_once_with("/sources/new")

    async def test_upscaled_source_rejects_changed_parent_before_writing(self) -> None:
        store = content.SourceStore()
        connection = AsyncMock()
        connection.execute.return_value.fetchone.return_value = (
            11, "image", "figure.png", None, None, True, None, content.source_hash(b"changed"),
        )
        files = Mock()
        with patch.object(store, "_connect", AsyncMock(return_value=connection)), \
                patch.object(content, "SourceFiles", return_value=files):
            with self.assertRaises(content.SourceConflictError):
                await store.add_upscaled(3, 7, b"original", b"new", (20, 40), 2)
        files.put.assert_not_called()

    async def test_failed_upscaled_commit_does_not_advance_optimization_snapshot(self) -> None:
        store = content.SourceStore()
        connection = AsyncMock()
        parent = AsyncMock()
        parent.fetchone.return_value = (
            11, "image", "figure.png", None, None, True, None, content.source_hash(b"original"),
        )
        connection.execute.side_effect = [AsyncMock(), parent, AsyncMock()]
        connection.__aexit__.side_effect = psycopg.OperationalError("commit failed")
        snapshot = content.OptimizationSnapshot(11, "before")
        with (
            patch.object(store, "_connect", AsyncMock(return_value=connection)),
            patch.object(store, "_optimization_snapshot", AsyncMock(side_effect=["before", "after"])),
            patch.object(store, "_insert_source", AsyncMock(return_value=ITEM)),
        ):
            with self.assertRaises(psycopg.OperationalError):
                await store.add_upscaled(
                    3, 7, b"original", b"new", (20, 40), 2, optimization=snapshot,
                )
        self.assertEqual(snapshot.fingerprint, "before")

    async def test_successful_insert_preserves_file_and_records_source_metadata(self) -> None:
        store = content.SourceStore()
        connection = AsyncMock()
        owner, poster, inserted = AsyncMock(), AsyncMock(), AsyncMock()
        owner.fetchone.return_value = (7,)
        poster.fetchone.return_value = (11,)
        inserted.fetchone.return_value = (1, "file.md", "text/markdown", 4, "now")
        connection.execute.side_effect = [owner, poster, inserted]
        files = Mock()
        files.put.return_value = "/sources/1/test"
        with patch.object(store, "_connect", AsyncMock(return_value=connection)), patch.object(content, "SourceFiles", return_value=files):
            result = await store.add(7, 11, "file.md", b"text")
        self.assertEqual(result.filename, "file.md")
        files.delete.assert_not_called()
        statement, params = connection.execute.await_args_list[2].args
        self.assertEqual(params[:6], (11, "text", None, "file.md", "text/markdown", 4))
        self.assertIsInstance(params[6], uuid.UUID)
        self.assertEqual(params[7:11], (content.source_hash(b"text"), "/sources/1/test", None, None))
        self.assertIs(params[13], False)
        self.assertIsNone(params[14])
        content.processing.extract.assert_not_called()
        content.processing.summarize.assert_not_awaited()

    async def test_foreign_or_purchased_poster_never_writes_a_file(self) -> None:
        store = content.SourceStore()
        connection = AsyncMock()
        owner, poster = AsyncMock(), AsyncMock()
        owner.fetchone.return_value = (7,)
        poster.fetchone.return_value = None
        connection.execute.side_effect = [owner, poster]
        files = Mock()
        with patch.object(store, "_connect", AsyncMock(return_value=connection)), patch.object(content, "SourceFiles", return_value=files):
            with self.assertRaises(ValueError):
                await store.add(7, 99, "file.md", b"text")
        files.put.assert_not_called()

    async def test_generated_svg_is_scored_and_saved_as_an_extracted_vector(self) -> None:
        store = content.SourceStore()
        connection = AsyncMock()
        owner, poster, duplicate, inserted = (AsyncMock() for _ in range(4))
        owner.fetchone.return_value = (7,)
        poster.fetchone.return_value = (11,)
        duplicate.fetchone.return_value = None
        inserted.fetchone.return_value = (
            1, "generated-illustration.svg", "image/svg+xml", 5, "now",
            None, None, 96, 48, "svg", True, 0.8,
        )
        connection.execute.side_effect = [owner, poster, duplicate, inserted]
        files = Mock()
        files.put.return_value = "/sources/1/test"
        with (
            patch.object(store, "_connect", AsyncMock(return_value=connection)),
            patch.object(content, "SourceFiles", return_value=files),
            patch.object(content.processing, "image_legibility_score", return_value=0.8) as score,
        ):
            result = await store.add_generated_svg(7, 11, b"<svg>", 96, 48, b"preview")
        self.assertEqual((result.kind, result.width, result.height, result.extracted), ("svg", 96, 48, True))
        score.assert_called_once_with(
            b"<svg>", "image/svg+xml", raster_data=b"preview", physical_width_mm=None, dpi=None,
        )
        files.put.assert_called_once()
        self.assertEqual(files.put.call_args.args[1:], (b"<svg>", "image/svg+xml"))
        self.assertEqual(connection.execute.await_args_list[3].args[1][11:14], (96, 48, True))

    async def test_generated_svg_rejects_unavailable_poster_before_writing(self) -> None:
        store = content.SourceStore()
        connection = AsyncMock()
        owner, poster = AsyncMock(), AsyncMock()
        owner.fetchone.return_value = (7,)
        poster.fetchone.return_value = None
        connection.execute.side_effect = [owner, poster]
        files = Mock()
        with (
            patch.object(store, "_connect", AsyncMock(return_value=connection)),
            patch.object(content, "SourceFiles", return_value=files),
            self.assertRaises(ValueError),
        ):
            await store.add_generated_svg(7, 99, b"<svg>", 96, 48, b"preview")
        files.put.assert_not_called()

    def test_generated_svg_preview_validates_and_bounds_raster(self) -> None:
        svg = (b'<!DOCTYPE svg PUBLIC "-//W3C//DTD SVG 1.1//EN" '
               b'"http://www.w3.org/Graphics/SVG/1.1/DTD/svg11.dtd">'
               b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 3000 1500"/>')
        with patch.object(source_processing.subprocess, "run", return_value=Mock(stdout=sample_png())) as render:
            width, height, preview = source_processing.generated_svg_preview(svg)
        self.assertEqual((width, height), (4000, 2000))
        self.assertEqual(preview, sample_png())
        self.assertEqual(render.call_args.args[0][-4:], ["--width", "2048", "--height", "1024"])

    def test_generated_svg_preview_rejects_external_resources_and_entities(self) -> None:
        for body in (
            b'<image href="file:///etc/passwd"/>',
            b'<rect style="fill:url(https://example.com/a)"/>',
            b'<rect style="fill:u\\72l(file:///etc/passwd)"/>',
            b'<style>@\\69mport "file:///etc/passwd";</style>',
            b'<use xml:base="file:///etc/passwd" href="#fragment"/>',
            b'<script/>',
        ):
            svg = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 72 36">' + body + b'</svg>'
            with self.subTest(body=body), patch.object(source_processing.subprocess, "run") as render:
                with self.assertRaises(ValueError):
                    source_processing.generated_svg_preview(svg)
                render.assert_not_called()
        with self.assertRaises(ValueError):
            source_processing.generated_svg_preview(b'<?xml-stylesheet href="file:///etc/passwd"?>')
        with self.assertRaises(source_processing.ProcessingError):
            source_processing.generated_svg_preview(
                b'<!DOCTYPE svg [<!ENTITY x "x">]><svg xmlns="http://www.w3.org/2000/svg">&x;</svg>'
            )

    @unittest.skipUnless(shutil.which("rsvg-convert"), "rsvg-convert is required")
    def test_generated_svg_preview_renders_pixels(self) -> None:
        svg = (b'<svg xmlns="http://www.w3.org/2000/svg" width="72pt" height="36pt" '
               b'viewBox="0 0 72 36"><rect width="72" height="36" fill="red"/></svg>')
        width, height, preview = source_processing.generated_svg_preview(svg)
        self.assertEqual((width, height), (96, 48))
        with Image.open(io.BytesIO(preview)) as image:
            self.assertEqual(image.size, (96, 48))
            self.assertEqual(image.convert("RGB").getpixel((48, 24)), (255, 0, 0))

    def test_generated_svg_preview_rejects_zero_pixel_dimensions(self) -> None:
        svg = (b'<svg xmlns="http://www.w3.org/2000/svg" width="0px" height="36px" '
               b'viewBox="0 0 72 36"/>')
        with self.assertRaises(source_processing.ProcessingError):
            source_processing.generated_svg_preview(svg)

    @unittest.skipUnless(shutil.which("rsvg-convert"), "rsvg-convert is required")
    def test_generated_svg_preview_accepts_both_illustration_formats(self) -> None:
        import illustration

        spec = illustration.IllustrationSpec(
            suitable=True, recommended=True, graphic_type="bar_chart", rendering_method="chart",
            chart_specification={
                "categories": ["A", "B"],
                "series": [{"label": "Values", "values": [1, 2]}],
            },
        )
        chart = illustration._render_chart(spec, 6, 4)
        vector = (b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 300 200">'
                  b'<rect width="300" height="200" fill="red"/></svg>')
        generated = illustration._extend_illustration_background(vector, "600x400", 600, 400)
        for svg in (chart, generated):
            with self.subTest(format="chart" if svg == chart else "generated"):
                width, height, preview = source_processing.generated_svg_preview(svg)
                self.assertEqual((width, height), (576, 384) if svg == chart else (600, 400))
                self.assertEqual(source_processing.image_dimensions(preview), (width, height))

    async def test_identical_graphics_reuse_existing_poster_scoped_record(self) -> None:
        store = content.SourceStore()
        connection = AsyncMock()
        connection.execute.return_value.fetchone.return_value = (
            1, "figure.png", "image/png", 10, "now", None, "figure", 300, 400, "image",
        )
        files = Mock()
        asset = source_processing.Asset("figure.png", b"image", "image/png", "image", width=300, height=400)
        result = await store._insert_source(connection, files, [], 11, asset, 7)
        self.assertEqual(result.sid, 1)
        statement, params = connection.execute.call_args.args
        self.assertIn("s.pid = %s AND s.hash = %s", statement)
        self.assertEqual(params, (11, content.source_hash(b"image")))
        files.put.assert_not_called()

    async def test_math_expressions_are_saved_as_distinct_latex_child_sources(self) -> None:
        store = content.SourceStore()
        connection = AsyncMock()
        digest = content.source_hash(b"source image")
        locked, sections, prior, deleted = (
            AsyncMock(), AsyncMock(), AsyncMock(), AsyncMock(),
        )
        locked.fetchone.return_value = (
            1, digest, None, "equation.png", "image/png", "/sources/source", None, None, None, False,
        )
        sections.fetchall.return_value = []
        prior.fetchall.return_value = []
        inserted = []
        for index, expression in enumerate((r"E=mc^2", r"\frac{1}{2}"), start=1):
            cursor = AsyncMock()
            cursor.fetchone.return_value = (
                index + 10, f"evaluation-math-expression-{index}.tex", "text/plain",
                len(expression), "now", 1, "LaTeX expression", None, None,
                "math expression", True,
            )
            inserted.append(cursor)
        connection.execute.side_effect = [
            locked, sections, prior, deleted, *inserted,
            AsyncMock(), AsyncMock(), AsyncMock(),
        ]
        files = Mock()
        files.put.side_effect = ["/sources/equation-1", "/sources/equation-2"]
        snapshot = content.SourceText(1, "", "fingerprint", 0)
        expected_hash = content.graphic_evaluation_hash(
            snapshot.fingerprint, "No Materials and Methods text was provided.",
            "No Results text was provided.", digest,
        )
        criteria = {
            key: "Assessment." for key in (
                "relevance", "technical_accuracy", "specificity", "completeness",
                "evidentiary_support", "potential_for_misinterpretation",
            )
        }
        section = {
            "rating": "significantly", "explanation": "Supports the methods.",
            "criteria": criteria, "supported_elements": [], "limitations": [],
            "suggested_improvements": [],
        }
        result = {
            "image_analysis": {
                "classification": "math expression",
                "math_expressions": [r"E=mc^2", r"\frac{1}{2}"],
            },
            "evaluations": {
                "materials_and_methods": section, "results": section,
            },
        }
        with patch.object(store, "_connect", AsyncMock(return_value=connection)), \
                patch.object(store, "source_text", AsyncMock(return_value=snapshot)), \
                patch.object(content, "SourceFiles", return_value=files):
            self.assertTrue(await store.save_graphic_evaluation(
                7, 11, 1, result, expected_hash,
            ))
        self.assertEqual(
            [call.args[1] for call in files.put.call_args_list],
            [b"E=mc^2", b"\\frac{1}{2}"],
        )
        source_inserts = [
            call.args[1] for call in connection.execute.await_args_list
            if "INSERT INTO source" in call.args[0]
        ]
        self.assertEqual([params[2] for params in source_inserts], [1, 1])
        self.assertEqual([params[9] for params in source_inserts], [r"E=mc^2", r"\frac{1}{2}"])

    async def test_logo_replacement_uses_pixel_area_and_keeps_smaller_as_image(self) -> None:
        for old_area, expected_kind in ((100, "logo"), (1000000, "image"), (90000, "image")):
            with self.subTest(old_area=old_area):
                store = content.SourceStore()
                connection = AsyncMock()
                missing, old, inserted, updated = AsyncMock(), AsyncMock(), AsyncMock(), AsyncMock()
                missing.fetchone.return_value = None
                old.fetchone.return_value = (9, old_area)
                inserted.fetchone.return_value = (
                    10, "logo.png", "image/png", 5, "now", None, "A logo", 300, 300, expected_kind,
                )
                connection.execute.side_effect = (
                    [missing, old, updated, inserted] if expected_kind == "logo"
                    else [missing, old, inserted]
                )
                files = Mock()
                files.put.return_value = "/sources/logo"
                asset = source_processing.Asset("logo.png", b"image", "image/png", "image",
                                                description="A logo", width=300, height=300)
                with patch.object(content.processing, "image_complexity_score", return_value=0.25), \
                        patch.object(content.processing, "image_legibility_score", return_value=0.8):
                    result = await store._insert_source(connection, files, [], 11, asset, None)
                self.assertEqual(result.kind, expected_kind)
                self.assertEqual(connection.execute.await_args_list[-1].args[1][1], expected_kind)
                statement, params = connection.execute.await_args_list[-1].args
                self.assertIn("dpi, complexity, legibility)", statement)
                self.assertEqual(params[-2:], (0.25, 0.8))
                if expected_kind == "logo":
                    self.assertIn("UPDATE source SET kind = 'image'", connection.execute.await_args_list[2].args[0])

    async def test_extracted_density_is_stored_and_used_for_scoring(self) -> None:
        store = content.SourceStore()
        connection = AsyncMock()
        missing, inserted = AsyncMock(), AsyncMock()
        missing.fetchone.return_value = None
        inserted.fetchone.return_value = (
            10, "figure.png", "image/png", 5, "now", 7, None, 300, 150, "image", True, 0.8,
        )
        connection.execute.side_effect = [missing, inserted]
        files = Mock()
        files.put.return_value = "/sources/figure"
        asset = source_processing.Asset(
            "figure.png", b"image", "image/png", "image", width=300, height=150,
            physical_width_mm=25.4, dpi=300,
        )
        with patch.object(content.processing, "image_complexity_score", return_value=0.25) as complexity, \
                patch.object(content.processing, "image_legibility_score", return_value=0.8) as legibility:
            await store._insert_source(connection, files, [], 11, asset, 7)
        self.assertEqual(complexity.call_args.kwargs, {"physical_width_mm": 25.4, "dpi": 300})
        self.assertEqual(legibility.call_args.kwargs["dpi"], 300)
        self.assertEqual(connection.execute.await_args_list[-1].args[1][-3:], (300, 0.25, 0.8))

    async def test_children_record_document_parent_and_all_files_rollback_on_failure(self) -> None:
        store = content.SourceStore()
        connection = AsyncMock()
        poster, original, updated, missing = AsyncMock(), AsyncMock(), AsyncMock(), AsyncMock()
        poster.fetchone.return_value = (11,)
        original.fetchone.return_value = ("file.md", "/sources/document", "text", False)
        missing.fetchone.return_value = None
        connection.execute.side_effect = [poster, original, updated, missing, psycopg.OperationalError("down")]
        files = Mock()
        files.read.return_value = b"text"
        files.put.return_value = "/sources/child"
        processed = source_processing.Processed(text="text", assets=[
            source_processing.Asset("formula.txt", b"e=mc^2", "text/plain", "image", text="e=mc^2"),
        ])
        with patch.object(content.processing, "extract", return_value=processed), \
                patch.object(store, "_connect", AsyncMock(return_value=connection)), \
                patch.object(content, "SourceFiles", return_value=files):
            with self.assertRaises(psycopg.OperationalError):
                await store.extract(7, 11, 1)
        child_params = connection.execute.await_args_list[-1].args[1]
        self.assertEqual(child_params[2], 1)
        self.assertEqual([call.args[0] for call in files.delete.call_args_list], ["/sources/child"])

    async def test_extraction_updates_saved_original_and_can_be_retried_without_reprocessing(self) -> None:
        for already_extracted in (False, True):
            with self.subTest(already_extracted=already_extracted):
                store = content.SourceStore()
                connection = AsyncMock()
                poster, original, updated = AsyncMock(), AsyncMock(), AsyncMock()
                poster.fetchone.return_value = (11,)
                original.fetchone.return_value = ("file.md", "/sources/document", "text", already_extracted)
                connection.execute.side_effect = [poster, original, updated]
                files = Mock()
                files.read.return_value = b"text"
                content.processing.extract.reset_mock()
                content.processing.summarize.reset_mock()
                with patch.object(store, "_connect", AsyncMock(return_value=connection)), \
                        patch.object(content, "SourceFiles", return_value=files):
                    await store.extract(7, 11, 1)
                files.put.assert_not_called()
                if already_extracted:
                    files.read.assert_not_called()
                    content.processing.extract.assert_not_called()
                else:
                    files.read.assert_called_once_with("/sources/document")
                    content.processing.extract.assert_called_once_with("file.md", b"text")
                    content.processing.summarize.assert_not_awaited()
                    statement, params = connection.execute.await_args_list[-1].args
                    self.assertIn("extracted = TRUE", statement)
                    self.assertEqual(params, ("text", None, None, None, "text", None, None, None, 1))

    async def test_image_extraction_replaces_cropped_data_and_rolls_back_on_failure(self) -> None:
        image = Image.new("RGB", (10, 10), "white")
        image.paste("black", (2, 3, 8, 7))
        data = io.BytesIO()
        image.save(data, format="PNG", dpi=(300, 300))
        for fail in (False, True):
            with self.subTest(fail=fail):
                store = content.SourceStore()
                connection = AsyncMock()
                poster, original = AsyncMock(), AsyncMock()
                poster.fetchone.return_value = (11,)
                original.fetchone.return_value = ("image.png", "/sources/old", "image", False)
                connection.execute.side_effect = [poster, original, AsyncMock(), AsyncMock()]
                files = Mock()
                files.read.return_value = data.getvalue()
                files.put.return_value = "/sources/new"
                describe = AsyncMock(side_effect=ValueError("description failed") if fail else None,
                                     return_value="A figure")
                with patch.object(store, "_connect", AsyncMock(return_value=connection)), \
                        patch.object(store, "_asset_kind", AsyncMock(return_value="image")), \
                        patch.object(content, "SourceFiles", return_value=files), \
                        patch.object(content.processing, "describe_image", describe), \
                        patch.object(content.processing, "image_complexity_score", return_value=0.1), \
                        patch.object(content.processing, "image_legibility_score", return_value=0.9):
                    if fail:
                        with self.assertRaisesRegex(ValueError, "description failed"):
                            await store.extract(7, 11, 1)
                    else:
                        await store.extract(7, 11, 1)
                cropped = files.put.call_args.args[1]
                self.assertEqual(source_processing.image_dimensions(cropped), (6, 4))
                self.assertAlmostEqual(source_processing.image_dpi(cropped), 300, delta=0.1)
                describe.assert_awaited_once_with(cropped)
                files.delete.assert_called_once_with("/sources/new" if fail else "/sources/old")
                update = connection.execute.await_args_list[2].args
                self.assertEqual(update[1][0], len(cropped))
                self.assertEqual(update[1][3], content.source_hash(cropped))
                if not fail:
                    self.assertEqual(connection.execute.await_args_list[3].args[1][2:4], (6, 4))

    async def test_failed_conversion_keeps_original_for_retry(self) -> None:
        store = content.SourceStore()
        connection = AsyncMock()
        poster, original = AsyncMock(), AsyncMock()
        poster.fetchone.return_value = (11,)
        original.fetchone.return_value = ("file.md", "/sources/document", "text", False)
        connection.execute.side_effect = [poster, original]
        files = Mock()
        files.read.return_value = b"text"
        processing_error = source_processing.ProcessingError("down")
        with patch.object(store, "_connect", AsyncMock(return_value=connection)), \
                patch.object(content, "SourceFiles", return_value=files), \
                patch.object(content.processing, "extract", side_effect=processing_error):
            with self.assertRaises(source_processing.ProcessingError) as raised:
                await store.extract(7, 11, 1)
        self.assertIs(raised.exception, processing_error)
        self.assertEqual(connection.execute.await_count, 2)
        files.delete.assert_not_called()

    async def test_missing_or_uneditable_source_never_reads_storage(self) -> None:
        for poster_row, source_row in ((None, None), ((11,), None)):
            store = content.SourceStore()
            connection = AsyncMock()
            poster, original = AsyncMock(), AsyncMock()
            poster.fetchone.return_value = poster_row
            original.fetchone.return_value = source_row
            connection.execute.side_effect = [poster, original]
            files = Mock()
            with patch.object(store, "_connect", AsyncMock(return_value=connection)), \
                    patch.object(content, "SourceFiles", return_value=files):
                with self.assertRaises(content.SourceConflictError):
                    await store.extract(7, 11, 1)
            files.read.assert_not_called()

    async def test_spreadsheet_markup_does_not_count_toward_text_threshold(self) -> None:
        connection = AsyncMock()
        connection.execute.return_value.fetchall.return_value = [
            ("<table><tr><td>A &amp; B</td></tr></table>", content.FORMATS[".xlsx"][0]),
            ("research", "text/markdown"), (None, "image/png"),
        ]
        store = content.SourceStore()
        with patch.object(store, "_connect", AsyncMock(return_value=connection)):
            self.assertEqual(await store.completion(7, 11), (3, 13))

    async def test_hierarchy_places_children_under_parents_in_chronological_order(self) -> None:
        connection = AsyncMock()
        connection.execute.return_value.fetchall.return_value = [
            (1, "first.pdf", "application/pdf", 1, "1", None, None, None, None, "mixed"),
            (2, "second.pdf", "application/pdf", 1, "2", None, None, None, None, "mixed"),
            (3, "child.png", "image/png", 1, "3", 1, None, 300, 300, "image"),
        ]
        store = content.SourceStore()
        with patch.object(store, "_connect", AsyncMock(return_value=connection)):
            items = await store.list_sources(7, 11)
        self.assertEqual([(item.sid, item.depth) for item in items], [(1, 0), (3, 1), (2, 0)])


class ProcessingTests(unittest.IsolatedAsyncioTestCase):
    async def test_image_description_rejects_invalid_images_and_output(self) -> None:
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test"}):
            with self.assertRaisesRegex(ValueError, "decoded safely"):
                await source_processing.describe_image(b"not an image")

            client = AsyncMock()
            client.responses.create.return_value = Mock(output_text=None)
            context = AsyncMock()
            context.__aenter__.return_value = client
            image = io.BytesIO()
            Image.new("RGB", (20, 20), "blue").save(image, format="PNG")
            with patch.object(source_processing.openai, "AsyncOpenAI", return_value=context):
                with self.assertRaisesRegex(source_processing.ProcessingError, "no description"):
                    await source_processing.describe_image(image.getvalue())
            image_input = client.responses.create.await_args.kwargs["input"][0]["content"][0]
            self.assertEqual(image_input["type"], "input_image")
            self.assertEqual(image_input["detail"], "auto")
            self.assertTrue(image_input["image_url"].startswith("data:image/png;base64,"))

    async def test_crop_background_rejects_invalid_tolerance(self) -> None:
        for tolerance in (-1, 256, 20.5, True):
            with self.subTest(tolerance=tolerance), self.assertRaisesRegex(
                ValueError, "crop tolerance",
            ):
                source_processing.crop_image_background(b"not an image", tolerance)

    async def test_document_asset_rejects_invalid_source_width(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            image = Image.new("RGB", (100, 50), "white")
            image.save(Path(directory) / "figure.png")
            for width_pt in (0, "bad", float("inf"), float("nan"), -1):
                manifest = {
                    "output_directory": directory, "warnings": [], "source_texts": [],
                    "elements": [{"kind": "picture", "caption_refs": [], "annotations": [],
                                  "text": None, "assets": ["figure.png"],
                                  "asset_widths_pt": [width_pt], "asset_dpis": [144]}],
                }
                with self.subTest(width_pt=width_pt), \
                        patch.dict(os.environ, {"DOCLING_SERVICE_URL": "https://converter.invalid"}), \
                        patch.object(source_processing.docxtractor, "extract_document", return_value=manifest):
                    with self.assertRaisesRegex(source_processing.ProcessingError, "invalid asset width"):
                        source_processing.extract("research.pdf", b"%PDF-1.7")

    async def test_document_asset_rejects_invalid_dpi(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            image = Image.new("RGB", (100, 50), "white")
            image.save(Path(directory) / "figure.png")
            manifest = {
                "output_directory": directory, "warnings": [], "source_texts": [],
                "elements": [{"kind": "picture", "caption_refs": [], "annotations": [],
                              "text": None, "assets": ["figure.png"],
                              "asset_widths_pt": [50], "asset_dpis": [0]}],
            }
            with patch.dict(os.environ, {"DOCLING_SERVICE_URL": "https://converter.invalid"}), \
                    patch.object(source_processing.docxtractor, "extract_document", return_value=manifest):
                with self.assertRaisesRegex(source_processing.ProcessingError, "invalid asset DPI"):
                    source_processing.extract("research.pdf", b"%PDF-1.7")

    async def test_crop_background_and_transparency_without_losing_image_data(self) -> None:
        def encoded(image, format="PNG", **options):
            output = io.BytesIO()
            image.save(output, format=format, **options)
            return output.getvalue()

        image = Image.new("RGB", (12, 10), (40, 80, 120))
        image.paste((50, 90, 130), (1, 1, 11, 9))
        image.paste((200, 30, 40), (3, 2, 9, 8))
        png = encoded(image, dpi=(300, 300))
        cropped = source_processing.crop_image_background(png)
        with Image.open(io.BytesIO(cropped)) as result:
            self.assertEqual(result.size, (6, 6))
            self.assertEqual(result.getpixel((0, 0)), (200, 30, 40))
            self.assertAlmostEqual(result.info["dpi"][0], 300, delta=0.1)

        image.putpixel((11, 9), (200, 30, 40))
        with Image.open(io.BytesIO(source_processing.crop_image_background(encoded(image)))) as result:
            self.assertEqual(result.size, (9, 8))
        image.putpixel((0, 9), (0, 0, 0))
        two_corners = encoded(image)
        self.assertEqual(source_processing.crop_image_background(two_corners), two_corners)

        transparent = Image.new("RGBA", (12, 10), (255, 0, 0, 0))
        transparent.paste((0, 0, 255, 128), (2, 3, 9, 8))
        with Image.open(io.BytesIO(source_processing.crop_image_background(encoded(transparent)))) as result:
            self.assertEqual(result.size, (7, 5))
            self.assertEqual(result.getpixel((0, 0)), (0, 0, 255, 128))
        palette = Image.new("P", (10, 10), 0)
        palette.putpalette([255, 0, 0, 0, 0, 255] + [0] * 762)
        palette.paste(1, (2, 2, 8, 8))
        with Image.open(io.BytesIO(source_processing.crop_image_background(
            encoded(palette, transparency=0),
        ))) as result:
            self.assertEqual(result.size, (6, 6))
            self.assertEqual(result.convert("RGBA").getpixel((0, 0)), (0, 0, 255, 255))
        blank = encoded(Image.new("RGBA", (10, 10), (255, 0, 0, 0)))
        self.assertEqual(source_processing.crop_image_background(blank), blank)
        solid = encoded(Image.new("RGB", (10, 10), "white"))
        self.assertEqual(source_processing.crop_image_background(solid), solid)

        jpeg = Image.new("RGB", (20, 20), "white")
        jpeg.paste("black", (5, 5, 15, 15))
        with Image.open(io.BytesIO(source_processing.crop_image_background(
            encoded(jpeg, "JPEG", quality=100, subsampling=0),
        ))) as result:
            self.assertEqual(result.format, "JPEG")
            self.assertEqual(result.size, (10, 10))
        frame = Image.new("RGB", (10, 10), "white")
        frame.paste("black", (2, 2, 8, 8))
        multipage = encoded(frame, "TIFF", save_all=True, append_images=[frame])
        with Image.open(io.BytesIO(source_processing.crop_image_background(multipage))) as result:
            self.assertEqual(result.n_frames, 2)
            self.assertEqual(result.size, (6, 6))
            result.seek(1)
            self.assertEqual(result.size, (6, 6))

    async def test_document_raster_crops_update_physical_width(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            image = Image.new("RGB", (100, 50), "white")
            image.paste("black", (20, 10, 80, 40))
            image.save(Path(directory) / "figure.png", dpi=(144, 144))
            manifest = {
                "output_directory": directory, "warnings": [], "source_texts": [],
                "elements": [{"kind": "picture", "caption_refs": [], "annotations": [],
                              "text": None, "assets": ["figure.png"],
                              "asset_widths_pt": [50], "asset_dpis": [144]}],
            }
            with patch.dict(os.environ, {"DOCLING_SERVICE_URL": "https://converter.invalid"}), \
                    patch.object(source_processing.docxtractor, "extract_document", return_value=manifest):
                asset = source_processing.extract("research.pdf", b"%PDF-1.7").assets[0]
            self.assertEqual((asset.width, asset.height), (60, 30))
            self.assertEqual(source_processing.image_dimensions(asset.data), (60, 30))
            self.assertAlmostEqual(asset.physical_width_mm, 30 * 25.4 / 72)
            self.assertEqual(asset.dpi, 144)

    async def test_chart_images_can_be_normalized_to_png(self) -> None:
        from PIL import Image

        source = io.BytesIO()
        Image.new("RGB", (37, 23), "blue").save(source, format="JPEG")
        png = source_processing.image_as_png(source.getvalue())
        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertEqual(source_processing.image_dimensions(png), (37, 23))

    async def test_spreadsheet_cells_and_sheet_names_are_html_escaped(self) -> None:
        from openpyxl import Workbook
        workbook = Workbook()
        workbook.active.title = "<Research>"
        workbook.active.append(["<script>bad</script>", "Data & results", 42])
        buffer = io.BytesIO()
        workbook.save(buffer)
        for extension in (".xlsx", ".xlsm"):
            result = source_processing.extract("sheet" + extension, buffer.getvalue())
            self.assertIn("&lt;Research&gt;", result.text)
            self.assertIn("&lt;script&gt;bad&lt;/script&gt;", result.text)
            self.assertIn("Data &amp; results", result.text)
            self.assertNotIn("<script>", result.text)

    async def test_docling_extracts_text_assets_and_enables_descriptions_and_math(self) -> None:
        from PIL import Image
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "figure.png"
            Image.new("RGB", (299, 600)).save(path, dpi=(300, 300))
            manifest = {
                "output_directory": directory, "warnings": [],
                "source_texts": [{"id": "caption", "text": "Figure 1"}],
                "elements": [{
                    "kind": "picture", "caption_refs": ["caption"], "annotations": [{"text": "A graph"}],
                    "text": None, "assets": ["figure.png"],
                }, {
                    "kind": "formula", "caption_refs": [], "annotations": [],
                    "text": r"E=mc^2", "assets": [],
                }, {
                    "kind": "formula", "caption_refs": [], "annotations": [],
                    "text": r"x=\frac{1}{2}", "assets": [],
                }],
            }
            with patch.dict(os.environ, {
                    "DOCLING_SERVICE_URL": "https://converter.invalid",
                    "DOCLING_ENABLE_ENRICHMENT": "true",
            }), \
                    patch.object(source_processing.docxtractor, "extract_document", return_value=manifest) as convert:
                result = source_processing.extract("research.pdf", b"%PDF-1.7")
            self.assertEqual(result.text, "Figure 1\n\n\\[E=mc^2\\]\n\n\\[x=\\frac{1}{2}\\]")
            self.assertEqual(result.assets[0].width, 299)
            self.assertAlmostEqual(result.assets[0].dpi, 300, delta=0.1)
            self.assertAlmostEqual(result.assets[0].physical_width_mm, 299 * 25.4 / 300, delta=0.01)
            self.assertEqual(result.assets[0].description, "Figure 1\nA graph")
            self.assertEqual(result.assets[1].text, "E=mc^2")
            self.assertEqual(result.assets[1].kind, "math expression")
            self.assertTrue(result.assets[1].filename.endswith(".tex"))
            self.assertEqual(result.assets[2].text, r"x=\frac{1}{2}")
            self.assertEqual(result.assets[2].kind, "math expression")
            self.assertTrue(convert.call_args.kwargs["describe_pictures"])
            self.assertTrue(convert.call_args.kwargs["extract_chart_data"])
            self.assertTrue(convert.call_args.kwargs["enrich_formulas"])

    def test_arxiv_latex_replaces_formulas_where_they_sit(self) -> None:
        from PIL import Image
        with tempfile.TemporaryDirectory() as directory:
            Image.new("RGB", (120, 30), "white").save(Path(directory) / "formula.png")
            manifest = {
                "output_directory": directory, "warnings": [],
                "source_texts": [
                    {"id": "#/texts/0", "text": "We compute:"},
                    {"id": "#/texts/1", "text": ""},
                    {"id": "#/texts/2", "text": "Then:"},
                    {"id": "#/texts/3", "text": ""},
                ],
                "elements": [
                    {"id": "#/texts/1", "kind": "formula", "caption_refs": [], "annotations": [],
                     "text": "", "assets": ["formula.png"]},
                    {"id": "#/texts/3", "kind": "formula", "caption_refs": [], "annotations": [],
                     "text": "", "assets": ["formula.png"]},
                ],
            }
            with patch.dict(os.environ, {"DOCLING_SERVICE_URL": "https://converter.invalid"}), \
                    patch.object(source_processing.docxtractor, "extract_document", return_value=manifest), \
                    patch.object(source_processing.arxiv_latex, "formula_latex",
                                 return_value={"#/texts/1": r"a = \frac{b}{c}"}) as exact:
                result = source_processing.extract("1706.03762v7.pdf", b"%PDF-1.7")
            exact.assert_called_once_with("1706.03762v7.pdf", b"%PDF-1.7", manifest["elements"])
            self.assertEqual(result.text, "We compute:\n\n\\[a = \\frac{b}{c}\\]\n\nThen:\n\n")
            self.assertEqual([(asset.text, asset.exact_latex) for asset in result.assets],
                             [(r"a = \frac{b}{c}", True), ("", False)])
            with patch.dict(os.environ, {"DOCLING_SERVICE_URL": "https://converter.invalid"}), \
                    patch.object(source_processing.docxtractor, "extract_document", return_value=manifest), \
                    patch.object(source_processing.arxiv_latex, "formula_latex") as exact:
                source_processing.extract("notes.docx", b"PK")
            exact.assert_not_called()

    def test_docling_svg_is_stored_as_vector_source(self) -> None:
        from PIL import Image
        with tempfile.TemporaryDirectory() as directory:
            svg = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 72 36"/>'
            (Path(directory) / "figure.svg").write_bytes(svg)
            image = io.BytesIO()
            Image.new("RGB", (144, 72)).save(image, format="PNG")
            (Path(directory) / "figure.png").write_bytes(image.getvalue())
            manifest = {
                "output_directory": directory, "warnings": [], "source_texts": [],
                "elements": [{"kind": "picture", "caption_refs": [], "annotations": [],
                              "text": None, "assets": ["figure.svg"],
                              "raster_assets": ["figure.png"]}],
            }
            with patch.dict(os.environ, {"DOCLING_SERVICE_URL": "https://converter.invalid"}), \
                    patch.object(source_processing.docxtractor, "extract_document", return_value=manifest):
                result = source_processing.extract("research.pdf", b"%PDF-1.7")
            asset = result.assets[0]
            self.assertEqual((asset.mimetype, asset.kind, asset.width, asset.height),
                             ("image/svg+xml", "svg", 96, 48))
            self.assertTrue(asset.filename.endswith(".svg"))
            self.assertEqual(asset.data, svg)
            self.assertEqual(asset.description_image, image.getvalue())

    async def test_svg_description_uses_raster_crop_and_stores_svg(self) -> None:
        svg = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 72 36"/>'
        asset = source_processing.Asset("figure.svg", svg, "image/svg+xml", "svg",
                                        width=96, height=48, description_image=b"raster")
        connection = AsyncMock()
        connection.execute.return_value.fetchone.side_effect = [(11,), ("paper.pdf", "uri", "mixed", False)]
        store = content.SourceStore()
        with patch.object(store, "_connect", AsyncMock(return_value=connection)), \
                patch.object(content, "SourceFiles") as files, \
                patch.object(content.processing, "extract", return_value=source_processing.Processed(assets=[asset])), \
                patch.object(content.processing, "describe_image", AsyncMock(return_value="A figure")) as describe, \
                patch.object(store, "_asset_kind", AsyncMock(return_value="mixed")), \
                patch.object(store, "_insert_source", AsyncMock()) as insert:
            files.return_value.read.return_value = b"pdf"
            await store.extract(7, 11, 1)
        describe.assert_awaited_once_with(b"raster")
        self.assertEqual(asset.description, "A figure")
        self.assertEqual(insert.call_args.args[4].data, svg)

    async def test_formula_with_arxiv_latex_gets_an_exact_latex_child(self) -> None:
        crop = source_processing.Asset("paper-formula-1-1.png", b"png", "image/png", "math expression",
                                       r"E=mc^2", "Equation", width=40, height=10, exact_latex=True)
        plain = source_processing.Asset("paper-formula-2-1.png", b"png2", "image/png", "math expression",
                                        "", "Equation", width=40, height=10)
        connection = AsyncMock()
        connection.execute.return_value.fetchone.side_effect = [(11,), ("paper.pdf", "uri", "mixed", False)]
        store = content.SourceStore()
        with patch.object(store, "_connect", AsyncMock(return_value=connection)), \
                patch.object(content, "SourceFiles") as files, \
                patch.object(content.processing, "extract",
                             return_value=source_processing.Processed(assets=[crop, plain])), \
                patch.object(store, "_asset_kind", AsyncMock(return_value="mixed")), \
                patch.object(store, "_insert_source", AsyncMock(side_effect=[Mock(sid=21), Mock(sid=22)])), \
                patch.object(store, "_insert_exact_latex", AsyncMock()) as exact:
            files.return_value.read.return_value = b"pdf"
            await store.extract(7, 11, 1)
        exact.assert_awaited_once()
        self.assertEqual(exact.await_args.args[3:], (11, 21, r"E=mc^2"))

    async def test_exact_latex_child_is_added_once(self) -> None:
        store = content.SourceStore()
        connection = AsyncMock()
        files = Mock()
        connection.execute.return_value.fetchone.return_value = None
        with patch.object(store, "_insert_source", AsyncMock()) as insert:
            await store._insert_exact_latex(connection, files, [], 11, 21, r"E=mc^2")
            asset = insert.await_args.args[4]
            self.assertEqual((asset.filename, asset.kind, asset.text, asset.data),
                             ("arxiv-math-expression-1.tex", "math expression", r"E=mc^2", b"E=mc^2"))
            self.assertEqual(insert.await_args.args[5], 21)
            self.assertFalse(insert.await_args.kwargs["deduplicate"])
            connection.execute.return_value.fetchone.return_value = (1,)
            await store._insert_exact_latex(connection, files, [], 11, 21, r"E=mc^2")
            insert.assert_awaited_once()

    async def test_formulas_with_arxiv_latex_are_described_without_a_vision_call(self) -> None:
        exact = source_processing.Asset("paper-formula-1-1.png", b"png", "image/png", "math expression",
                                        r"E=mc^2", width=40, height=10, exact_latex=True)
        figure = source_processing.Asset("paper-picture-2-1.png", b"png2", "image/png", "image",
                                         width=40, height=10)
        text = source_processing.Asset("paper.txt", b"text", "text/plain", "text", "Words")
        with patch.object(content.processing, "describe_image", AsyncMock(return_value="A figure")) as describe:
            await content._describe_assets([exact, figure, text])
        describe.assert_awaited_once_with(b"png2")
        self.assertEqual(exact.description, r"A mathematical formula, in LaTeX from the paper's source: E=mc^2")
        self.assertEqual(figure.description, "A figure")
        self.assertEqual(text.description, "")

    async def test_images_are_described_a_few_at_a_time(self) -> None:
        assets = [source_processing.Asset(f"paper-picture-{number}-1.png", bytes([number]), "image/png",
                                          "image", width=40, height=10) for number in range(6)]
        running = peak = 0

        async def describe(data: bytes) -> str:
            nonlocal running, peak
            running += 1
            peak = max(peak, running)
            await asyncio.sleep(0.01)
            running -= 1
            return f"Figure {data[0]}"

        with patch.dict(os.environ, {"OPENAI_DESCRIBE_CONCURRENCY": "2"}), \
                patch.object(content.processing, "describe_image", side_effect=describe):
            await content._describe_assets(assets)
        self.assertEqual(peak, 2)
        self.assertEqual([asset.description for asset in assets], [f"Figure {number}" for number in range(6)])

    async def test_a_failed_description_fails_extraction_with_its_own_error(self) -> None:
        assets = [source_processing.Asset(f"paper-picture-{number}-1.png", bytes([number]), "image/png",
                                          "image", width=40, height=10) for number in range(3)]

        async def describe(data: bytes) -> str:
            if data == b"\x01":
                raise source_processing.ProcessingError("The image could not be described.")
            await asyncio.sleep(0.05)
            return "A figure"

        with patch.object(content.processing, "describe_image", side_effect=describe):
            with self.assertRaisesRegex(source_processing.ProcessingError, "could not be described"):
                await content._describe_assets(assets)

    async def test_svg_without_description_or_raster_fails_explicitly(self) -> None:
        asset = source_processing.Asset("figure.svg", b"<svg/>", "image/svg+xml", "svg",
                                        width=96, height=48)
        connection = AsyncMock()
        connection.execute.return_value.fetchone.side_effect = [(11,), ("paper.pdf", "uri", "mixed", False)]
        store = content.SourceStore()
        with patch.object(store, "_connect", AsyncMock(return_value=connection)), \
                patch.object(content, "SourceFiles") as files, \
                patch.object(content.processing, "extract", return_value=source_processing.Processed(assets=[asset])), \
                patch.object(content.processing, "describe_image", AsyncMock()) as describe:
            files.return_value.read.return_value = b"pdf"
            with self.assertRaisesRegex(source_processing.ProcessingError, "raster crop is unavailable"):
                await store.extract(7, 11, 1)
        describe.assert_not_awaited()

    async def test_apple_documents_always_use_docling_native_conversion(self) -> None:
        manifest = {"output_directory": "/tmp", "warnings": [], "source_texts": [], "elements": []}
        with patch.dict(os.environ, {"DOCLING_SERVICE_URL": "https://converter.invalid"}), \
                patch.object(source_processing.docxtractor, "extract_document", return_value=manifest) as convert:
            for suffix in (".pages", ".key"):
                source_processing.extract("research" + suffix, b"archive")
                self.assertTrue(convert.call_args.kwargs["native_iwork"])
                self.assertEqual(convert.call_args.kwargs["filename"], "research" + suffix)

    def test_reduced_conversion_is_explicit_and_retains_source_text(self) -> None:
        manifest = {
            "output_directory": "/tmp", "warnings": [],
            "source_texts": [{"id": "paragraph", "text": "Research evidence"}], "elements": [],
        }
        with patch.dict(os.environ, {
            "DOCLING_SERVICE_URL": "https://converter.invalid", "DOCLING_ENABLE_ENRICHMENT": "false",
            "REDUCED_FEATURE_NOTIFICATION": "yes",
        }), patch.object(source_processing.docxtractor, "extract_document", return_value=manifest) as convert:
            result = source_processing.extract("research.pdf", b"%PDF-1.7")
        for option in ("describe_pictures", "extract_chart_data", "enrich_formulas"):
            self.assertIs(convert.call_args.kwargs[option], False)
        self.assertEqual(result.text, "Research evidence")
        self.assertIn(source_processing.REDUCED_FEATURE_NOTICE, result.warnings)
        with patch.dict(os.environ, {
            "DOCLING_SERVICE_URL": "https://converter.invalid", "DOCLING_ENABLE_ENRICHMENT": "false",
            "REDUCED_FEATURE_NOTIFICATION": "false",
        }), patch.object(source_processing.docxtractor, "extract_document", return_value=manifest):
            result = source_processing.extract("research.pdf", b"%PDF-1.7")
        self.assertNotIn(source_processing.REDUCED_FEATURE_NOTICE, result.warnings)

    def test_enrichment_defaults_to_enabled_and_rejects_invalid_settings(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            self.assertTrue(source_processing.enrichment_enabled())
        with patch.dict(os.environ, {"DOCLING_ENABLE_ENRICHMENT": "off"}):
            with self.assertRaisesRegex(source_processing.ProcessingError, "must be true or false"):
                source_processing.enrichment_enabled()

    async def test_rtf_is_rejected_by_validation_and_processing(self) -> None:
        self.assertNotIn(".rtf", content.FORMATS)
        with self.assertRaises(ValueError):
            content.validate_file("file.rtf", b"{\\rtf1 text}")
        with self.assertRaises(ValueError):
            source_processing.extract("file.rtf", b"{\\rtf1 text}")

    async def test_numbers_requires_actual_table_data_and_produces_html(self) -> None:
        manifest = {"output_directory": "/tmp", "warnings": [], "source_texts": [], "elements": []}
        with patch.dict(os.environ, {"DOCLING_SERVICE_URL": "https://converter.invalid"}), \
                patch.object(source_processing.docxtractor, "extract_document", return_value=manifest):
            with self.assertRaises(source_processing.ProcessingError):
                source_processing.extract("sheet.numbers", b"archive")
            manifest["elements"] = [{
                "kind": "table", "caption_refs": [], "annotations": [], "assets": [], "text": "",
                "data": {"table_cells": [
                    {"start_row_offset_idx": 0, "start_col_offset_idx": 0, "text": "<Research>"},
                ]},
            }]
            result = source_processing.extract("sheet.numbers", b"archive")
            self.assertEqual(result.text, "<table><tr><td>&lt;Research&gt;</td></tr></table>")

    def test_refused_docling_requests_explain_instance_and_key_checks(self) -> None:
        from docling.service_client.exceptions import ServiceError
        refused = ServiceError("Task submission failed.", status_code=403)
        with patch.dict(os.environ, {"DOCLING_SERVICE_URL": "https://docling.example"}), \
                patch.object(source_processing.docxtractor, "extract_document", side_effect=refused):
            with self.assertRaises(source_processing.ProcessingError) as raised:
                source_processing.extract("file.md", b"# Research")
        self.assertIn("refused the request (HTTP 403)", str(raised.exception))
        self.assertIn("instance is enabled", str(raised.exception))
        self.assertIs(raised.exception.__cause__, refused)

    async def test_missing_services_fail_explicitly(self) -> None:
        with patch.dict(os.environ, {"DOCLING_SERVICE_URL": "", "OPENAI_API_KEY": ""}):
            with self.assertRaises(source_processing.ProcessingError):
                source_processing.extract("file.md", b"# Research")
            with self.assertRaises(source_processing.ProcessingError):
                connection = AsyncMock()
                connection.execute.return_value.fetchone.side_effect = [("research",), None]
                with patch.object(posters.store(), "_connect", AsyncMock(return_value=connection)):
                    await source_processing.summarize(11, "results", 1)

    async def test_upload_chat_finished_replies_invoke_the_same_validated_finish_command(self) -> None:
        from routers.wikkit import finished_uploading, upload_workflow
        for reply in ("Finished", "I'm finished", "I’m finished", "Done", "I'm done", "All done!"):
            with self.subTest(reply=reply):
                self.assertTrue(finished_uploading(reply))
        for reply in ("No", "yes", "What formats can you read?"):
            with self.subTest(reply=reply):
                self.assertFalse(finished_uploading(reply))
        replies = asyncio.Queue()
        for reply in ("I'm all done", "What formats can you read?"):
            replies.put_nowait(reply)
        async def next_reply(**_: object) -> str:
            return await replies.get()

        bot = AsyncMock()
        bot.request_response.side_effect = next_reply
        task = asyncio.create_task(upload_workflow(bot))
        try:
            for _ in range(20):
                if bot.handle_message.await_count:
                    break
                await asyncio.sleep(0)
            bot.request_response.assert_awaited_with(remind=False)
            bot.send.assert_awaited_once_with({"command": {"does": "finished-uploading"}})
            bot.handle_message.assert_awaited_once_with("What formats can you read?")
        finally:
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

    async def test_summary_uses_model_without_browsing_tools(self) -> None:
        client = AsyncMock()
        client.responses.create.return_value.output_text = "Summary of research"
        context = AsyncMock()
        context.__aenter__.return_value = client
        connection = AsyncMock()
        connection.execute.return_value.fetchone.side_effect = [("Research facts",), None, (1,)]
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test"}), \
                patch.object(source_processing.openai, "AsyncOpenAI", return_value=context), \
                patch.object(posters.store(), "_connect", AsyncMock(return_value=connection)):
            self.assertEqual(await source_processing.summarize(11, "results", 3), "Summary of research")
        self.assertNotIn("tools", client.responses.create.call_args.kwargs)

    async def test_real_docling_manifest_with_injected_client_never_calls_network(self) -> None:
        from types import SimpleNamespace
        from docling_core.types.doc import DoclingDocument, DocItemLabel
        import docxtractor
        document = DoclingDocument(name="research")
        document.add_text(label=DocItemLabel.PARAGRAPH, text="Research results")
        client = Mock()
        client.convert.return_value = SimpleNamespace(status="success", document=document, errors=[])
        with tempfile.TemporaryDirectory() as directory:
            result = docxtractor.extract_document(
                b"# Research results", filename="paper.md", output_dir=directory,
                client=client,
            )
        self.assertEqual(result["source_texts"][0]["text"], "Research results")
        options = client.convert.call_args.kwargs["options"]
        self.assertTrue(options.do_picture_description)
        self.assertTrue(options.do_formula_enrichment)
        self.assertTrue(options.do_chart_extraction)
        self.assertEqual(options.image_export_mode, "referenced")
        self.assertTrue(options.include_images)
        self.assertTrue(options.include_page_images)

    def test_referenced_docling_bundle_preserves_extracted_pngs(self) -> None:
        from types import SimpleNamespace
        from PIL import Image
        from docling.service_client import DoclingServiceClient
        from docling_core.types.doc import DoclingDocument, ImageRef
        import docxtractor

        document = DoclingDocument(name="research")
        picture = document.add_picture(
            image=ImageRef.from_pil(Image.new("RGB", (320, 400), "red"), dpi=150),
        )
        picture.image.uri = Path("artifacts/picture.png")
        png = io.BytesIO()
        Image.new("RGB", (320, 400), "red").save(png, format="PNG")
        bundle = io.BytesIO()
        with zipfile.ZipFile(bundle, "w") as archive:
            archive.writestr("document.json", document.model_dump_json())
            archive.writestr("artifacts/picture.png", png.getvalue())

        with DoclingServiceClient(url="https://docling.example") as sdk:
            restored = sdk._document_from_artifact("resource_bundle", bundle.getvalue())
        client = Mock()
        client.convert.return_value = SimpleNamespace(status="success", document=restored, errors=[])
        with tempfile.TemporaryDirectory() as directory:
            result = docxtractor.extract_document(
                b"# Research", filename="paper.md", output_dir=directory, client=client,
            )
            asset = Path(result["output_directory"]) / result["elements"][0]["asset"]
            with Image.open(asset) as image:
                self.assertEqual(image.size, (320, 400))
                self.assertEqual(image.format, "PNG")
        self.assertEqual(result["warnings"], [])


@unittest.skipUnless(os.environ.get("POSTERS_TEST_DATABASE_URL"), "Set POSTERS_TEST_DATABASE_URL for PostgreSQL tests")
class ContentDatabaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        test_posters.PosterDatabaseTests.setUpClass.__func__(cls)
        cls.store = content.SourceStore("POSTERS_TEST_DATABASE_URL", cls.schema)

    @classmethod
    def cleanup_schema(cls) -> None:
        test_posters.PosterDatabaseTests.cleanup_schema.__func__(cls)

    def setUp(self) -> None:
        test_posters.PosterDatabaseTests.setUp(self)

    def test_mark_graphic_unusable_checks_access_and_digest(self) -> None:
        pid = test_posters.PosterDatabaseTests.create(self, "Evaluation")
        sid, updated = self.connection.execute(
            "INSERT INTO source (pid, kind, size, mimetype, hash) "
            "VALUES (%s, 'image', 1, 'image/png', 'original') RETURNING sid, updated", (pid,),
        ).fetchone()
        self.assertFalse(asyncio.run(self.store.mark_graphic_unusable(8, pid, sid, "original")))
        self.assertFalse(asyncio.run(self.store.mark_graphic_unusable(7, pid, sid, "stale")))
        self.assertEqual(
            self.connection.execute("SELECT usable FROM source WHERE sid = %s", (sid,)).fetchone(),
            (True,),
        )
        self.assertTrue(asyncio.run(self.store.mark_graphic_unusable(7, pid, sid, "original")))
        self.assertEqual(
            self.connection.execute("SELECT usable, updated FROM source WHERE sid = %s", (sid,)).fetchone(),
            (False, updated),
        )
        self.connection.execute("UPDATE source SET usable = TRUE WHERE sid = %s", (sid,))
        test_posters.PosterDatabaseTests.purchase(self, pid)
        self.assertFalse(asyncio.run(self.store.mark_graphic_unusable(7, pid, sid, "original")))
        self.assertEqual(
            self.connection.execute("SELECT usable FROM source WHERE sid = %s", (sid,)).fetchone(),
            (True,),
        )

    def test_graphic_evaluation_persists_unusable_verdicts(self) -> None:
        pid = test_posters.PosterDatabaseTests.create(self, "Evaluation")
        criteria = {
            key: "Assessment." for key in (
                "relevance", "technical_accuracy", "specificity", "completeness",
                "evidentiary_support", "potential_for_misinterpretation",
            )
        }
        section = {
            "rating": "weakly", "explanation": "Limited support.", "criteria": criteria,
            "supported_elements": [], "limitations": [], "suggested_improvements": [],
        }
        result = {
            "image_analysis": {"classification": "image", "math_expressions": []},
            "evaluations": {"materials_and_methods": section, "results": section},
        }
        application = FastAPI()
        application.include_router(routes.router)
        poster_store = AsyncMock(spec=posters.PosterStore)
        poster_store.content.return_value = ([], [])
        with tempfile.TemporaryDirectory() as directory:
            ids = []
            for name in ("complex", "irrelevant"):
                data = name.encode()
                path = Path(directory) / f"{name}.png"
                path.write_bytes(data)
                ids.append(self.connection.execute(
                    "INSERT INTO source (pid, kind, filename, size, mimetype, width, height, storage_uri, hash) "
                    "VALUES (%s, 'image', %s, %s, 'image/png', 10, 10, %s, %s) RETURNING sid",
                    (pid, path.name, len(data), str(path), content.source_hash(data)),
                ).fetchone()[0])
            with patch.object(routes, "selected_draft", AsyncMock(return_value=(7, pid))), \
                    patch.object(content, "store", return_value=self.store), \
                    patch.object(posters, "store", return_value=poster_store), \
                    patch.object(routes.poster_graphics, "image_complexity", side_effect=lambda data, **kwargs: {
                        "score": 0.6 if data == b"complex" else 0.1, "threshold": 0.5,
                        "too_complex": data == b"complex",
                    }), patch.object(routes.poster_graphics, "image_legibility", return_value={
                        "score": 1.0, "threshold": 0.95, "below_threshold": False,
                    }), patch.object(routes.openai, "OpenAI"), patch.object(
                        routes.graphic_evaluation, "evaluate_image",
                        return_value=Mock(model_dump=Mock(return_value=result)),
                    ):
                response = TestClient(application).post(f"/content/evaluate/{pid}", json={})
            events = [json.loads(line) for line in response.text.splitlines()]
            self.assertEqual(events[-1]["type"], "complete")
            self.assertEqual(
                self.connection.execute(
                    "SELECT sid, usable FROM source WHERE sid = ANY(%s) ORDER BY sid", (ids,),
                ).fetchall(),
                [(sid, False) for sid in ids],
            )

    def test_cached_unsuitable_verdict_requires_current_assessment_inputs(self) -> None:
        pid = test_posters.PosterDatabaseTests.create(self, "Evaluation")
        sid = self.connection.execute(
            "INSERT INTO source (pid, kind, filename, size, mimetype, hash, extracted) "
            "VALUES (%s, 'image', 'image.png', 1, 'image/png', 'digest', TRUE) RETURNING sid",
            (pid,),
        ).fetchone()[0]
        self.connection.execute(
            "INSERT INTO section (pid, which, content, updated) "
            "VALUES (%s, 'results', 'Original', now())", (pid,),
        )
        snapshot = asyncio.run(self.store.source_text(7, pid))
        expected = content.graphic_evaluation_hash(
            snapshot.fingerprint, "No Materials and Methods text was provided.", "Original", "digest",
        )
        self.connection.execute(
            "INSERT INTO assessment (pid, cid, sid, section, rating, explanation) "
            "SELECT %s, cid, %s, section::section_which, 'weakly', 'Limited' "
            "FROM poster CROSS JOIN unnest(ARRAY['materials and methods', 'results']) section "
            "WHERE pid = %s", (pid, sid, pid),
        )
        self.assertTrue(asyncio.run(self.store.mark_graphic_unusable(7, pid, sid, "digest", expected)))
        self.connection.execute("UPDATE source SET usable = TRUE WHERE sid = %s", (sid,))
        self.connection.execute(
            "UPDATE section SET content = 'Changed', updated = now() "
            "WHERE pid = %s AND which = 'results'", (pid,),
        )
        self.assertFalse(asyncio.run(self.store.mark_graphic_unusable(7, pid, sid, "digest", expected)))
        changed = content.graphic_evaluation_hash(
            snapshot.fingerprint, "No Materials and Methods text was provided.", "Changed", "digest",
        )
        self.assertFalse(asyncio.run(self.store.mark_graphic_unusable(7, pid, sid, "digest", changed)))
        self.connection.execute(
            "UPDATE assessment SET created = now(), "
            "rating = CASE WHEN section = 'results' THEN 'significantly' ELSE 'weakly' END "
            "WHERE sid = %s", (sid,),
        )
        self.assertFalse(asyncio.run(self.store.mark_graphic_unusable(7, pid, sid, "digest", changed)))
        self.assertEqual(
            self.connection.execute("SELECT usable FROM source WHERE sid = %s", (sid,)).fetchone(),
            (True,),
        )

    def test_stale_new_assessment_does_not_mark_graphic_unusable(self) -> None:
        pid = test_posters.PosterDatabaseTests.create(self, "Evaluation")
        sid = self.connection.execute(
            "INSERT INTO source (pid, kind, filename, size, mimetype, width, height, hash) "
            "VALUES (%s, 'image', 'image.png', 1, 'image/png', 1, 1, 'digest') RETURNING sid",
            (pid,),
        ).fetchone()[0]
        snapshot = asyncio.run(self.store.source_text(7, pid))
        expected = content.graphic_evaluation_hash(
            snapshot.fingerprint, "No Materials and Methods text was provided.",
            "No Results text was provided.", "digest",
        )
        self.connection.execute(
            "INSERT INTO section (pid, which, content, updated) "
            "VALUES (%s, 'materials and methods', 'Changed', now())", (pid,),
        )
        self.assertFalse(asyncio.run(self.store.save_graphic_evaluation(7, pid, sid, {}, expected)))
        self.assertEqual(
            self.connection.execute("SELECT usable FROM source WHERE sid = %s", (sid,)).fetchone(),
            (True,),
        )

    def test_graphic_verdict_is_saved_only_with_matching_section_text(self) -> None:
        pid = test_posters.PosterDatabaseTests.create(self, "Evaluation")
        digest = content.source_hash(b"image")
        sid = self.connection.execute(
            "INSERT INTO source (pid, kind, size, mimetype, width, height, storage_uri, hash) "
            "VALUES (%s, 'image', 5, 'image/png', 10, 10, '/unused', %s) RETURNING sid",
            (pid, digest),
        ).fetchone()[0]
        self.connection.execute(
            "INSERT INTO section (pid, which, content, updated) "
            "VALUES (%s, 'materials and methods', 'Methods', now()), "
            "(%s, 'results', 'Results', now())", (pid, pid),
        )
        snapshot = asyncio.run(self.store.source_text(7, pid))
        old_hash = content.graphic_evaluation_hash(snapshot.fingerprint, "Methods", "Results", digest)
        criteria = {
            key: "Assessment." for key in (
                "relevance", "technical_accuracy", "specificity", "completeness",
                "evidentiary_support", "potential_for_misinterpretation",
            )
        }
        section = {
            "rating": "weakly", "explanation": "Limited support.", "criteria": criteria,
            "supported_elements": [], "limitations": [], "suggested_improvements": [],
        }
        result = {
            "image_analysis": {"classification": "image", "math_expressions": []},
            "evaluations": {"materials_and_methods": section, "results": section},
        }
        for which, original in (("materials and methods", "Methods"), ("results", "Results")):
            with self.subTest(section=which):
                self.connection.execute(
                    "UPDATE section SET content = 'Changed', updated = now() "
                    "WHERE pid = %s AND which = %s::section_which", (pid, which),
                )
                self.assertFalse(asyncio.run(self.store.save_graphic_evaluation(
                    7, pid, sid, result, old_hash,
                )))
                self.assertEqual(self.connection.execute(
                    "SELECT usable FROM source WHERE sid = %s", (sid,),
                ).fetchone(), (True,))
                self.assertEqual(self.connection.execute(
                    "SELECT count(*) FROM assessment WHERE sid = %s", (sid,),
                ).fetchone(), (0,))
                if which == "materials and methods":
                    self.connection.execute(
                        "UPDATE section SET content = %s WHERE pid = %s AND which = %s::section_which",
                        (original, pid, which),
                    )
        new_hash = content.graphic_evaluation_hash(snapshot.fingerprint, "Methods", "Changed", digest)
        self.assertTrue(asyncio.run(self.store.save_graphic_evaluation(7, pid, sid, result, new_hash)))
        self.assertEqual(self.connection.execute(
            "SELECT usable FROM source WHERE sid = %s", (sid,),
        ).fetchone(), (False,))
        self.assertEqual(self.connection.execute(
            "SELECT count(*) FROM assessment WHERE sid = %s", (sid,),
        ).fetchone(), (2,))

    def test_upscaling_advances_optimization_snapshot_and_allows_save(self) -> None:
        pid = test_posters.PosterDatabaseTests.create(self, "Optimization")
        sid = self.connection.execute(
            "INSERT INTO source (pid, kind, filename, mimetype, size, hash) "
            "VALUES (%s, 'image', 'figure.png', 'image/png', 8, %s) RETURNING sid",
            (pid, content.source_hash(b"original")),
        ).fetchone()[0]
        initial = asyncio.run(self.store.optimization_snapshot(7, pid))
        snapshot = content.OptimizationSnapshot(pid, initial)
        with tempfile.TemporaryDirectory() as directory, \
                patch.dict(os.environ, {"SOURCES_DIR": directory, "GCS_BUCKET": ""}), \
                patch.object(content.processing, "image_complexity_score", return_value=0.25), \
                patch.object(content.processing, "image_legibility_score", return_value=0.8):
            for _ in range(2):
                asyncio.run(self.store.add_upscaled(
                    7, sid, b"original", sample_png(), (32, 32), 2, optimization=snapshot,
                ))
            self.assertNotEqual(snapshot.fingerprint, initial)
            self.assertEqual(snapshot.fingerprint, asyncio.run(self.store.optimization_snapshot(7, pid)))
            self.assertTrue(asyncio.run(self.store.save_optimization(
                7, pid, "arena", snapshot.fingerprint,
                **test_posters.PosterDatabaseTests.optimization_values(self),
            )))

    def test_upscaling_rejects_changes_before_or_during_its_transaction(self) -> None:
        for timing in ("before", "during", "generated source"):
            with self.subTest(timing=timing), tempfile.TemporaryDirectory() as directory, \
                    patch.dict(os.environ, {"SOURCES_DIR": directory, "GCS_BUCKET": ""}), \
                    patch.object(content.processing, "image_complexity_score", return_value=0.25), \
                    patch.object(content.processing, "image_legibility_score", return_value=0.8):
                pid = test_posters.PosterDatabaseTests.create(self, "Optimization conflict")
                sid = self.connection.execute(
                    "INSERT INTO source (pid, kind, filename, mimetype, size, hash) "
                    "VALUES (%s, 'image', 'figure.png', 'image/png', 8, %s) RETURNING sid",
                    (pid, content.source_hash(b"original")),
                ).fetchone()[0]
                other_sid = self.connection.execute(
                    "INSERT INTO source (pid, kind, mimetype, size) "
                    "VALUES (%s, 'image', 'image/png', 1) RETURNING sid", (pid,),
                ).fetchone()[0]
                self.connection.execute(
                    "INSERT INTO section (pid, which, content, updated) VALUES (%s, 'results', 'Original', now())",
                    (pid,),
                )
                snapshot = content.OptimizationSnapshot(
                    pid, asyncio.run(self.store.optimization_snapshot(7, pid)),
                )
                if timing == "generated source":
                    generated = asyncio.run(self.store.add_upscaled(
                        7, sid, b"original", sample_png(), (32, 32), 2, optimization=snapshot,
                    ))
                    self.connection.execute(
                        "UPDATE source SET description = 'Changed' WHERE sid = %s", (generated.sid,),
                    )
                elif timing == "before":
                    self.connection.execute(
                        "UPDATE section SET content = 'Changed' WHERE pid = %s", (pid,),
                    )

                async def insert_with_concurrent_change(*args, **kwargs):
                    result = await insert_source(*args, **kwargs)
                    self.connection.execute(
                        "UPDATE source SET description = 'Changed' WHERE sid = %s", (other_sid,),
                    )
                    return result

                insert_source = self.store._insert_source
                old_snapshot = snapshot.fingerprint
                if timing == "during":
                    with patch.object(self.store, "_insert_source", side_effect=insert_with_concurrent_change):
                        asyncio.run(self.store.add_upscaled(
                            7, sid, b"original", sample_png(), (32, 32), 2, optimization=snapshot,
                        ))
                    self.assertNotEqual(snapshot.fingerprint, asyncio.run(self.store.optimization_snapshot(7, pid)))
                    self.assertFalse(asyncio.run(self.store.save_optimization(
                        7, pid, "arena", snapshot.fingerprint,
                        **test_posters.PosterDatabaseTests.optimization_values(self),
                    )))
                else:
                    with self.assertRaises(content.OptimizationConflictError):
                        asyncio.run(self.store.add_upscaled(
                            7, sid, b"original", sample_png(), (32, 32), 2, optimization=snapshot,
                        ))
                    self.assertEqual(snapshot.fingerprint, old_snapshot)

    def test_upscaled_source_persists_file_and_search_metadata(self) -> None:
        pid = test_posters.PosterDatabaseTests.create(self, "Upscaled source")
        vector = "[" + ",".join(["0.1"] * 1536) + "]"
        sid = self.connection.execute(
            "INSERT INTO source (pid, kind, filename, mimetype, size, hash, text, description, "
            "embedding, dpi) VALUES (%s, 'chart', 'figure.jpg', 'image/jpeg', 8, %s, "
            "'original text', 'chart description', %s::vector, 100) RETURNING sid",
            (pid, content.source_hash(b"original"), vector),
        ).fetchone()[0]
        data = sample_png()
        with tempfile.TemporaryDirectory() as directory, \
                patch.dict(os.environ, {"SOURCES_DIR": directory, "GCS_BUCKET": ""}), \
                patch.object(content.processing, "image_complexity_score", return_value=0.25), \
                patch.object(content.processing, "image_legibility_score", return_value=0.8):
            result = asyncio.run(self.store.add_upscaled(7, sid, b"original", data, (32, 32), 2))
            row = self.connection.execute(
                "SELECT s.parent, s.fileid, s.storage_uri, s.hash, s.size, s.width, s.height, "
                "s.mimetype, s.dpi, s.search_vector = p.search_vector, s.embedding = p.embedding "
                "FROM source s JOIN source p ON p.sid = s.parent WHERE s.sid = %s",
                (result.sid,),
            ).fetchone()
            self.assertEqual(Path(row[2]).read_bytes(), data)
        self.assertEqual(row[0], sid)
        self.assertIsInstance(row[1], uuid.UUID)
        self.assertEqual(row[3:], (content.source_hash(data), len(data), 32, 32, "image/png", 200, True, True))

    def test_delete_cascades_auto_fit_history_for_both_poster_stores(self) -> None:
        # Upgraded databases can have the sizings cascade before the fitting_runs cascade.
        self.connection.execute("""
            ALTER TABLE fitting_runs DROP CONSTRAINT fitting_runs_pid_fkey,
                ADD CONSTRAINT fitting_runs_pid_fkey
                    FOREIGN KEY (pid) REFERENCES poster(pid) ON DELETE CASCADE
        """)
        for store_type in (posters.PosterStore, content.SourceStore):
            with self.subTest(store=store_type.__name__):
                pid = test_posters.PosterDatabaseTests.create(self, "Delete fitted poster")
                run_id = uuid.uuid4()
                self.connection.execute(
                    "INSERT INTO fitting_runs (run_id, pid, uid) VALUES (%s, %s, 7)",
                    (run_id, pid),
                )
                sizing_id = self.connection.execute(
                    "INSERT INTO sizings "
                    "(pid, section, length, text, source_text, source_hash, run_id) "
                    "VALUES (%s, 'results', 1, 'Revision', 'Original text', 'hash', %s) "
                    "RETURNING sizing_id", (pid, run_id),
                ).fetchone()[0]
                self.connection.execute(
                    "INSERT INTO fitting_applications "
                    "(run_id, sizing_id, section, prior_text, applied_text) "
                    "VALUES (%s, %s, 'results', 'Original text', 'Revision')",
                    (run_id, sizing_id),
                )
                store = store_type("POSTERS_TEST_DATABASE_URL", self.schema)
                self.assertFalse(asyncio.run(store.delete(8, pid)))
                self.assertEqual(self.connection.execute(
                    "SELECT count(*) FROM fitting_applications WHERE sizing_id = %s",
                    (sizing_id,),
                ).fetchone(), (1,))
                self.assertTrue(asyncio.run(store.delete(7, pid)))
                for table in ("fitting_runs", "sizings"):
                    self.assertEqual(self.connection.execute(
                        f"SELECT count(*) FROM {table} WHERE pid = %s", (pid,),
                    ).fetchone(), (0,))
                self.assertEqual(self.connection.execute(
                    "SELECT count(*) FROM fitting_applications WHERE sizing_id = %s",
                    (sizing_id,),
                ).fetchone(), (0,))

    def test_auto_fit_migration_repairs_existing_application_foreign_key(self) -> None:
        self.connection.execute("""
            ALTER TABLE fitting_applications
                DROP CONSTRAINT fitting_applications_sizing_id_fkey,
                ADD CONSTRAINT fitting_applications_sizing_id_fkey
                    FOREIGN KEY (sizing_id) REFERENCES sizings(sizing_id)
        """)
        pid = test_posters.PosterDatabaseTests.create(self, "Keep fitted poster")
        run_id = uuid.uuid4()
        self.connection.execute(
            "INSERT INTO fitting_runs (run_id, pid, uid) VALUES (%s, %s, 7)",
            (run_id, pid),
        )
        sizing_id = self.connection.execute(
            "INSERT INTO sizings "
            "(pid, section, length, text, source_text, source_hash, run_id) "
            "VALUES (%s, 'results', 1, 'Revision', 'Original text', 'hash', %s) "
            "RETURNING sizing_id", (pid, run_id),
        ).fetchone()[0]
        self.connection.execute(
            "INSERT INTO fitting_applications "
            "(run_id, sizing_id, section, prior_text, applied_text) "
            "VALUES (%s, %s, 'results', 'Original text', 'Revision')",
            (run_id, sizing_id),
        )
        migration = (ROOT / "schema/auto-fit.sql").read_text()
        self.connection.execute(migration)
        self.connection.execute(migration)
        self.assertEqual(self.connection.execute(
            "SELECT count(*) FROM fitting_applications WHERE sizing_id = %s", (sizing_id,),
        ).fetchone(), (1,))
        self.connection.execute("DELETE FROM sizings WHERE sizing_id = %s", (sizing_id,))
        self.assertEqual(self.connection.execute(
            "SELECT count(*) FROM fitting_applications WHERE sizing_id = %s", (sizing_id,),
        ).fetchone(), (0,))
        self.assertIsNotNone(self.connection.execute(
            "SELECT pid FROM poster WHERE pid = %s", (pid,),
        ).fetchone())
        self.assertIsNotNone(self.connection.execute(
            "SELECT run_id FROM fitting_runs WHERE run_id = %s", (run_id,),
        ).fetchone())

    def test_source_analysis_cleanup_migration_is_repeatable(self) -> None:
        self.connection.execute(
            "ALTER TABLE source ADD COLUMN summary TEXT, ADD COLUMN evaluation JSONB, "
            "ADD COLUMN evaluation_hash TEXT"
        )
        migration = (ROOT / "schema/source-analysis-cleanup.sql").read_text()
        self.connection.execute(migration)
        self.connection.execute(migration)
        columns = {
            row[0] for row in self.connection.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = current_schema() AND table_name = 'source'",
            ).fetchall()
        }
        self.assertNotIn("summary", columns)
        self.assertNotIn("evaluation", columns)
        self.assertNotIn("evaluation_hash", columns)

    def test_image_assessment_migration_is_repeatable(self) -> None:
        self.connection.execute("ALTER TABLE assessment ALTER COLUMN cid SET NOT NULL")
        self.connection.execute(
            "ALTER TABLE assessment DROP COLUMN criteria, DROP COLUMN supported_elements, "
            "DROP COLUMN limitations, DROP COLUMN suggested_improvements"
        )
        migration = (ROOT / "schema/image-assessment.sql").read_text()
        self.connection.execute(migration)
        self.connection.execute(migration)
        columns = dict(self.connection.execute(
            "SELECT column_name, is_nullable FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = 'assessment' "
        ).fetchall())
        self.assertEqual(columns["cid"], "YES")
        self.assertEqual(columns["sid"], "YES")
        for column in (
            "criteria", "supported_elements", "limitations", "suggested_improvements",
        ):
            self.assertIn(column, columns)
        self.assertIsNotNone(self.connection.execute(
            "SELECT 1 FROM pg_indexes WHERE schemaname = current_schema() "
            "AND indexname = 'idx_assessment_sid_section'",
        ).fetchone())

    def test_source_thumbnail_migration_is_repeatable(self) -> None:
        self.connection.execute("ALTER TABLE source DROP COLUMN updated")
        self.connection.execute("ALTER TABLE source DROP CONSTRAINT source_kind_check")
        self.connection.execute(
            "ALTER TABLE source ADD CONSTRAINT source_kind_check CHECK "
            "(kind IN ('text', 'svg', 'mixed', 'image', 'math', 'chart', 'table', "
            "'logo', 'moreinfo', 'qrcode'))"
        )
        self.connection.execute("DROP INDEX idx_source_pid_kind_unique")
        self.connection.execute(
            "CREATE UNIQUE INDEX idx_source_pid_kind_unique ON source (pid, kind) "
            "WHERE kind IN ('logo', 'moreinfo', 'qrcode')"
        )
        migration = (ROOT / "schema/source-thumbnail.sql").read_text()
        self.connection.execute(migration)
        self.connection.execute(migration)
        columns = {
            row[0] for row in self.connection.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = current_schema() AND table_name = 'source'",
            ).fetchall()
        }
        self.assertIn("updated", columns)
        pid, _ = asyncio.run(self.store.new_or_existing(7))
        self.connection.execute(
            "INSERT INTO source (pid, kind, size, mimetype) "
            "VALUES (%s, 'thumbnail', 0, 'image/png')", (pid,),
        )

    def test_source_image_classification_migration_is_repeatable(self) -> None:
        self.connection.execute("ALTER TABLE source DROP CONSTRAINT source_kind_check")
        self.connection.execute(
            "ALTER TABLE source ADD CONSTRAINT source_kind_check CHECK "
            "(kind IN ('text', 'svg', 'mixed', 'image', 'math', 'chart', 'table', "
            "'logo', 'moreinfo', 'qrcode', 'thumbnail'))"
        )
        migration = (ROOT / "schema/source-image-classification.sql").read_text()
        self.connection.execute(migration)
        self.connection.execute(migration)
        pid, _ = asyncio.run(self.store.new_or_existing(7))
        for kind in ("diagram", "math expression"):
            self.connection.execute(
                "INSERT INTO source (pid, kind, size, mimetype) "
                "VALUES (%s, %s, 1, 'image/png')", (pid, kind),
            )

    def test_source_complexity_migration_is_repeatable(self) -> None:
        self.connection.execute("ALTER TABLE source DROP COLUMN complexity")
        pid, _ = asyncio.run(self.store.new_or_existing(7))
        sid = self.connection.execute(
            "INSERT INTO source (pid, kind, size, mimetype) "
            "VALUES (%s, 'image', 1, 'image/png') RETURNING sid",
            (pid,),
        ).fetchone()[0]
        migration = (ROOT / "schema/source-complexity.sql").read_text()
        self.connection.execute(migration)
        self.connection.execute(migration)
        column = self.connection.execute(
            "SELECT data_type FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = 'source' "
            "AND column_name = 'complexity'",
        ).fetchone()
        self.assertEqual(column, ("real",))
        self.assertEqual(self.connection.execute(
            "SELECT complexity FROM source WHERE sid = %s", (sid,),
        ).fetchone(), (None,))

    def test_source_complexity_migration_is_repeatable(self) -> None:
        self.connection.execute("ALTER TABLE source DROP COLUMN complexity")
        pid, _ = asyncio.run(self.store.new_or_existing(7))
        sid = self.connection.execute(
            "INSERT INTO source (pid, kind, size, mimetype) "
            "VALUES (%s, 'image', 1, 'image/png') RETURNING sid",
            (pid,),
        ).fetchone()[0]
        migration = (ROOT / "schema/source-complexity.sql").read_text()
        self.connection.execute(migration)
        self.connection.execute(migration)
        column = self.connection.execute(
            "SELECT data_type FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = 'source' "
            "AND column_name = 'complexity'",
        ).fetchone()
        self.assertEqual(column, ("real",))
        self.assertEqual(self.connection.execute(
            "SELECT complexity FROM source WHERE sid = %s", (sid,),
        ).fetchone(), (None,))

    def test_poster_thumbnail_refreshes_for_poster_and_source_updates(self) -> None:
        from PIL import Image

        pid, _ = asyncio.run(self.store.new_or_existing(7))
        first = io.BytesIO()
        Image.new("RGB", (32, 24), "red").save(first, format="PNG")
        second = io.BytesIO()
        Image.new("RGB", (32, 24), "blue").save(second, format="PNG")

        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ, {"SOURCES_DIR": directory, "GCS_BUCKET": ""},
        ):
            state = asyncio.run(self.store.thumbnail_state(7, pid))
            self.assertIsNotNone(state)
            self.assertTrue(state.stale)
            self.assertTrue(asyncio.run(self.store.save_thumbnail(
                7, pid, first.getvalue(), state.revision,
            )))
            fresh = asyncio.run(self.store.thumbnail_state(7, pid))
            self.assertFalse(fresh.stale)
            self.assertEqual(asyncio.run(self.store.list_sources(7, pid)), [])
            self.assertEqual(asyncio.run(self.store.completion(7, pid)), (0, 0))
            self.assertEqual(asyncio.run(self.store.source_text(7, pid)).count, 0)
            self.assertEqual(asyncio.run(self.store.evaluation_sources(7, pid)), [])
            sid = self.connection.execute(
                "SELECT sid FROM source WHERE pid = %s AND kind = 'thumbnail'", (pid,),
            ).fetchone()[0]
            self.assertEqual(asyncio.run(self.store.poster_thumbnail(7, pid)), first.getvalue())

            self.connection.execute(
                "UPDATE source SET filename = 'thumbnail.png' WHERE sid = %s", (sid,),
            )
            legacy = asyncio.run(self.store.thumbnail_state(7, pid))
            self.assertTrue(legacy.stale)
            self.assertTrue(asyncio.run(self.store.save_thumbnail(
                7, pid, first.getvalue(), legacy.revision,
            )))
            self.assertFalse(asyncio.run(self.store.thumbnail_state(7, pid)).stale)

            self.connection.execute(
                "INSERT INTO source (pid, kind, size, mimetype, updated) "
                "VALUES (%s, 'text', 1, 'text/plain', now() + interval '1 second')", (pid,),
            )
            stale = asyncio.run(self.store.thumbnail_state(7, pid))
            self.assertTrue(stale.stale)
            self.assertTrue(asyncio.run(self.store.save_thumbnail(
                7, pid, second.getvalue(), stale.revision,
            )))
            self.assertEqual(
                self.connection.execute(
                    "SELECT sid FROM source WHERE pid = %s AND kind = 'thumbnail'", (pid,),
                ).fetchone()[0],
                sid,
            )
            self.assertEqual(asyncio.run(self.store.poster_thumbnail(7, pid)), second.getvalue())
            self.assertIsNone(asyncio.run(self.store.thumbnail_state(8, pid)))

            test_posters.PosterDatabaseTests.purchase(self, pid)
            self.connection.execute(
                "UPDATE source SET filename = 'thumbnail.png' WHERE sid = %s", (sid,),
            )
            purchased = asyncio.run(self.store.thumbnail_state(7, pid))
            self.assertTrue(purchased.stale)
            self.assertTrue(asyncio.run(self.store.save_thumbnail(
                7, pid, first.getvalue(), purchased.revision,
            )))
            self.assertEqual(asyncio.run(self.store.poster_thumbnail(7, pid)), first.getvalue())

    def test_chart_evaluation_normalizes_jpeg_to_png(self) -> None:
        from PIL import Image

        pid, _ = asyncio.run(self.store.new_or_existing(7))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "chart.jpg"
            image = io.BytesIO()
            Image.new("RGB", (37, 23), "blue").save(image, format="JPEG")
            data = image.getvalue()
            path.write_bytes(data)
            sid = self.connection.execute(
                "INSERT INTO source (pid, kind, filename, size, mimetype, width, height, "
                "storage_uri, hash) VALUES (%s, 'image', 'chart.jpg', %s, 'image/jpeg', "
                "37, 23, %s, %s) RETURNING sid",
                (pid, len(data), str(path), content.source_hash(data)),
            ).fetchone()[0]
            snapshot = asyncio.run(self.store.source_text(7, pid))
            expected_hash = content.graphic_evaluation_hash(
                snapshot.fingerprint, "No Materials and Methods text was provided.",
                "No Results text was provided.", content.source_hash(data),
            )
            criteria = {
                key: "Assessment." for key in (
                    "relevance", "technical_accuracy", "specificity", "completeness",
                    "evidentiary_support", "potential_for_misinterpretation",
                )
            }
            section = {
                "rating": "significantly", "explanation": "Chart support.",
                "criteria": criteria, "supported_elements": [], "limitations": [],
                "suggested_improvements": [],
            }
            result = {
                "image_analysis": {
                    "classification": "chart", "math_expressions": [],
                },
                "evaluations": {
                    "materials_and_methods": section, "results": section,
                },
            }
            with patch.dict(os.environ, {
                "SOURCES_DIR": str(Path(directory) / "stored"), "GCS_BUCKET": "",
            }):
                self.assertTrue(asyncio.run(self.store.save_graphic_evaluation(
                    7, pid, sid, result, expected_hash,
                )))
                row = self.connection.execute(
                    "SELECT kind, filename, mimetype, storage_uri, hash "
                    "FROM source WHERE sid = %s", (sid,),
                ).fetchone()
                png = Path(row[3]).read_bytes()
            self.assertEqual(row[:3], ("chart", "chart.png", "image/png"))
            self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
            self.assertFalse(path.exists())
            self.assertEqual(row[4], content.source_hash(png))
            cached = asyncio.run(self.store.evaluation_sources(7, pid))[0].evaluation
            self.assertEqual(cached["image_analysis"]["classification"], "chart")

    def test_arxiv_latex_wins_over_evaluated_latex_and_survives_evaluation(self) -> None:
        pid, _ = asyncio.run(self.store.new_or_existing(7))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "formula.png"
            path.write_bytes(b"formula image")
            sid = self.connection.execute(
                "INSERT INTO source (pid, kind, filename, size, mimetype, width, height, storage_uri, hash) "
                "VALUES (%s, 'math expression', 'paper-formula-1-1.png', 13, 'image/png', 120, 30, %s, %s) "
                "RETURNING sid",
                (pid, str(path), content.source_hash(b"formula image")),
            ).fetchone()[0]
            self.connection.execute(
                "INSERT INTO source (pid, kind, parent, filename, mimetype, size, text) VALUES "
                "(%s, 'math expression', %s, 'evaluation-math-expression-1.tex', 'text/plain', 8, 'E=mc^{3}')",
                (pid, sid),
            )
            graphics = asyncio.run(self.store.graphic_sources(7, pid))
            self.assertEqual(graphics[0].math_expressions, ["E=mc^{3}"])
            with patch.dict(os.environ, {"SOURCES_DIR": str(Path(directory) / "stored"), "GCS_BUCKET": ""}):
                async def attach() -> None:
                    connection = await self.store._connect()
                    async with connection:
                        for _ in range(2):
                            await self.store._insert_exact_latex(
                                connection, content.SourceFiles(), [], pid, sid, "E=mc^2",
                            )
                asyncio.run(attach())
                graphics = asyncio.run(self.store.graphic_sources(7, pid))
                self.assertEqual(graphics[0].math_expressions, ["E=mc^2"])

                snapshot = asyncio.run(self.store.source_text(7, pid))
                expected_hash = content.graphic_evaluation_hash(
                    snapshot.fingerprint, "No Materials and Methods text was provided.",
                    "No Results text was provided.", content.source_hash(b"formula image"),
                )
                criteria = {key: "Assessment." for key in (
                    "relevance", "technical_accuracy", "specificity", "completeness",
                    "evidentiary_support", "potential_for_misinterpretation",
                )}
                section = {
                    "rating": "somewhat", "explanation": "An equation.", "criteria": criteria,
                    "supported_elements": [], "limitations": [], "suggested_improvements": [],
                }
                # The model misreads the image as a picture: the paper's LaTeX still stands.
                result = {
                    "image_analysis": {"classification": "image", "math_expressions": []},
                    "evaluations": {"materials_and_methods": section, "results": section},
                }
                self.assertTrue(asyncio.run(self.store.save_graphic_evaluation(
                    7, pid, sid, result, expected_hash,
                )))
            children = self.connection.execute(
                "SELECT filename, text FROM source WHERE parent = %s ORDER BY sid", (sid,),
            ).fetchall()
            self.assertEqual(children, [("arxiv-math-expression-1.tex", "E=mc^2")])
            kind = self.connection.execute("SELECT kind FROM source WHERE sid = %s", (sid,)).fetchone()[0]
            self.assertEqual(kind, "math expression")
            graphics = asyncio.run(self.store.graphic_sources(7, pid))
            self.assertEqual((graphics[0].type, graphics[0].math_expressions), ("math", ["E=mc^2"]))
            evaluated = asyncio.run(self.store.evaluation_sources(7, pid))[0].evaluation
            self.assertEqual(evaluated["image_analysis"]["math_expressions"], ["E=mc^2"])

    def test_graphic_evaluations_persist_and_are_owner_scoped(self) -> None:
        pid, _ = asyncio.run(self.store.new_or_existing(7))
        criteria = {
            "relevance": "Relevant.",
            "technical_accuracy": "Accurate.",
            "specificity": "Specific.",
            "completeness": "Complete.",
            "evidentiary_support": "Supported.",
            "potential_for_misinterpretation": "Clear.",
        }

        def section_evaluation(rating: str, explanation: str) -> dict[str, object]:
            return {
                "rating": rating,
                "explanation": explanation,
                "criteria": criteria.copy(),
                "supported_elements": ["A labeled element."],
                "limitations": ["One limitation."],
                "suggested_improvements": ["Add a legend."],
            }

        evaluation_result = {
            "image_analysis": {"classification": "image", "math_expressions": []},
            "evaluations": {
                "materials_and_methods": section_evaluation(
                    "significantly", "The image shows the procedure.",
                ),
                "results": section_evaluation("highly", "The image shows the findings."),
            },
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "graphic.png"
            path.write_bytes(b"image")
            sid = self.connection.execute(
                "INSERT INTO source (pid, kind, filename, size, mimetype, width, height, storage_uri) "
                "VALUES (%s, 'image', 'graphic.png', 5, 'image/png', 400, 300, %s) RETURNING sid",
                (pid, str(path)),
            ).fetchone()[0]
            self.connection.execute(
                "INSERT INTO section (pid, which, content, updated) VALUES "
                "(%s, 'materials and methods', 'Methods', now()), (%s, 'results', 'Results', now())",
                (pid, pid),
            )
            graphics = asyncio.run(self.store.evaluation_sources(7, pid))
            self.assertEqual(graphics, [
                content.GraphicEvaluationSource(sid, "graphic.png", "image/png", None, None, None),
            ])
            self.assertEqual(
                asyncio.run(self.store.graphic_source(7, pid, sid)),
                (b"image", "image/png"),
            )
            snapshot = asyncio.run(self.store.source_text(7, pid))
            expected_hash = content.graphic_evaluation_hash(
                snapshot.fingerprint, "Methods", "Results", None,
            )
            self.assertTrue(asyncio.run(self.store.save_graphic_evaluation(
                7, pid, sid, evaluation_result,
                expected_hash,
            )))
            self.assertEqual(
                self.connection.execute(
                    "SELECT kind FROM source WHERE sid = %s", (sid,),
                ).fetchone()[0],
                "image",
            )
            cached = asyncio.run(self.store.evaluation_sources(7, pid))[0].evaluation
            self.assertEqual(cached["image_analysis"], {
                "classification": "image", "description": "", "math_expressions": [],
            })
            self.assertEqual(cached["evaluations"]["materials_and_methods"], section_evaluation(
                "significantly", "The image shows the procedure.",
            ))
            self.assertEqual(cached["evaluations"]["results"], section_evaluation(
                "highly", "The image shows the findings.",
            ))
            self.assertEqual(
                self.connection.execute(
                    "SELECT cid, sid, section::text, rating, explanation, criteria, "
                    "supported_elements, limitations, suggested_improvements FROM assessment "
                    "WHERE pid = %s ORDER BY aid", (pid,),
                ).fetchall(),
                [
                    (
                        None, sid, "materials and methods", "significantly",
                        "The image shows the procedure.", criteria,
                        ["A labeled element."], ["One limitation."], ["Add a legend."],
                    ),
                    (
                        None, sid, "results", "highly", "The image shows the findings.",
                        criteria,
                        ["A labeled element."], ["One limitation."], ["Add a legend."],
                    ),
                ],
            )
            updated_methods = section_evaluation("highly", "Updated procedure assessment.")
            updated_criteria = {
                "relevance": "Updated relevance.",
                "technical_accuracy": "Updated accuracy.",
                "specificity": "Updated specificity.",
                "completeness": "Updated completeness.",
                "evidentiary_support": "Updated support.",
                "potential_for_misinterpretation": "Updated clarity.",
            }
            updated_methods["criteria"] = updated_criteria
            updated_methods["supported_elements"] = ["Updated element."]
            updated_methods["limitations"] = ["Updated limitation."]
            updated_methods["suggested_improvements"] = ["Add an updated legend."]
            updated_results = section_evaluation("somewhat", "Updated findings assessment.")
            updated_results["criteria"] = updated_criteria
            updated_result = {
                "image_analysis": {"classification": "diagram", "math_expressions": []},
                "evaluations": {
                    "materials_and_methods": updated_methods,
                    "results": updated_results,
                },
            }
            self.assertTrue(asyncio.run(self.store.save_graphic_evaluation(
                7, pid, sid, updated_result, expected_hash,
            )))
            self.assertEqual(
                self.connection.execute(
                    "SELECT kind FROM source WHERE sid = %s", (sid,),
                ).fetchone()[0],
                "diagram",
            )
            self.assertEqual(
                self.connection.execute(
                    "SELECT section::text, rating, explanation, criteria, "
                    "supported_elements, limitations, suggested_improvements FROM assessment "
                    "WHERE pid = %s ORDER BY section", (pid,),
                ).fetchall(),
                [
                    (
                        "materials and methods", "highly", "Updated procedure assessment.",
                        updated_criteria,
                        ["Updated element."],
                        ["Updated limitation."], ["Add an updated legend."],
                    ),
                    (
                        "results", "somewhat", "Updated findings assessment.",
                        updated_criteria,
                        ["A labeled element."], ["One limitation."], ["Add a legend."],
                    ),
                ],
            )
            math_result = {
                "image_analysis": {
                    "classification": "math expression",
                    "math_expressions": [r"E=mc^2", r"\frac{1}{2}"],
                },
                "evaluations": {
                    "materials_and_methods": updated_methods,
                    "results": updated_results,
                },
            }
            with patch.dict(os.environ, {
                "SOURCES_DIR": str(Path(directory) / "math-sources"), "GCS_BUCKET": "",
            }):
                self.assertTrue(asyncio.run(self.store.save_graphic_evaluation(
                    7, pid, sid, math_result, expected_hash,
                )))
                expressions = self.connection.execute(
                    "SELECT parent, kind, text, filename, storage_uri FROM source "
                    "WHERE parent = %s ORDER BY sid", (sid,),
                ).fetchall()
                self.assertEqual(
                    [(parent, kind, text, filename) for parent, kind, text, filename, _ in expressions],
                    [
                        (sid, "math expression", r"E=mc^2", "evaluation-math-expression-1.tex"),
                        (sid, "math expression", r"\frac{1}{2}", "evaluation-math-expression-2.tex"),
                    ],
                )
                self.assertTrue(all(Path(uri).is_file() for *_, uri in expressions))
                graphics = asyncio.run(self.store.graphic_sources(7, pid))
                self.assertEqual(graphics[0].math_expressions, [r"E=mc^2", r"\frac{1}{2}"])
            self.assertEqual(asyncio.run(self.store.evaluation_sources(8, pid)), [])
            self.assertTrue(asyncio.run(self.store.save_section(7, pid, "results", "Updated results")))
            self.assertIsNone(asyncio.run(self.store.evaluation_sources(7, pid))[0].evaluation)


    def test_multiple_top_level_sources_persist_in_order_and_are_owner_scoped(self) -> None:
        pid, _ = asyncio.run(self.store.new_or_existing(7))
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"SOURCES_DIR": directory, "GCS_BUCKET": ""}), \
                patch.object(content.processing, "extract", side_effect=lambda name, data: content.processing.Processed(text=data.decode())), \
                patch.object(content.processing, "summarize", AsyncMock(return_value="Summary")):
            first = asyncio.run(self.store.add(7, pid, "first.md", b"first"))
            second = asyncio.run(self.store.add(7, pid, "second.md", b"second"))
            self.assertEqual([item.sid for item in asyncio.run(self.store.list_sources(7, pid))], [first.sid, second.sid])
            self.assertEqual(asyncio.run(self.store.list_sources(8, pid)), [])
            rows = self.connection.execute("SELECT parent, storage_uri FROM source WHERE pid = %s", (pid,)).fetchall()
            self.assertTrue(all(parent is None and Path(uri).is_file() for parent, uri in rows))
            self.assertFalse(first.extracted)
            self.assertFalse(second.extracted)
            self.assertEqual(asyncio.run(self.store.completion(7, pid)), (2, 0))
            asyncio.run(self.store.extract(7, pid, first.sid))
            asyncio.run(self.store.extract(7, pid, second.sid))
            self.assertEqual(asyncio.run(self.store.completion(7, pid)), (2, 11))
            self.assertTrue(all(item.extracted for item in asyncio.run(self.store.list_sources(7, pid))))
            self.connection.execute((ROOT / "schema/source-extraction.sql").read_text())

    def test_concurrent_retries_extract_once_and_preserve_original_on_failure(self) -> None:
        pid, _ = asyncio.run(self.store.new_or_existing(7))
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"SOURCES_DIR": directory, "GCS_BUCKET": ""}):
            item = asyncio.run(self.store.add(7, pid, "research.md", b"research"))
            uri = self.connection.execute("SELECT storage_uri FROM source WHERE sid = %s", (item.sid,)).fetchone()[0]
            with patch.object(content.processing, "extract", side_effect=source_processing.ProcessingError("offline")):
                with self.assertRaises(source_processing.ProcessingError):
                    asyncio.run(self.store.extract(7, pid, item.sid))
            self.assertEqual(Path(uri).read_bytes(), b"research")
            self.assertFalse(asyncio.run(self.store.list_sources(7, pid))[0].extracted)
            with patch.object(content.processing, "extract", return_value=source_processing.Processed(text="research")) as extract, \
                    patch.object(content.processing, "summarize", AsyncMock(return_value="Summary")):
                async def retry_concurrently() -> None:
                    await asyncio.gather(
                        self.store.extract(7, pid, item.sid),
                        self.store.extract(7, pid, item.sid),
                    )

                asyncio.run(retry_concurrently())
            extract.assert_called_once()
            self.assertEqual(asyncio.run(self.store.completion(7, pid)), (1, 8))

    def test_migration_preserves_existing_extracted_sources(self) -> None:
        pid, _ = asyncio.run(self.store.new_or_existing(7))
        self.connection.execute("ALTER TABLE source DROP COLUMN extracted")
        try:
            self.connection.execute(
                "INSERT INTO source (pid, kind, text, size, mimetype) VALUES (%s, 'text', 'existing', 8, 'text/markdown')",
                (pid,),
            )
        finally:
            self.connection.execute((ROOT / "schema/source-extraction.sql").read_text())
        self.connection.execute((ROOT / "schema/source-extraction.sql").read_text())
        self.assertTrue(asyncio.run(self.store.list_sources(7, pid))[0].extracted)

    def test_image_description_and_logo_classification_are_deferred_until_extraction(self) -> None:
        from PIL import Image
        image = io.BytesIO()
        Image.new("RGB", (300, 400)).save(image, format="PNG", dpi=(300, 300))
        pid, _ = asyncio.run(self.store.new_or_existing(7))
        with tempfile.TemporaryDirectory() as directory, \
                patch.dict(os.environ, {"SOURCES_DIR": directory, "GCS_BUCKET": ""}), \
                patch.object(content.processing, "describe_image", AsyncMock(return_value="A research logo")) as describe:
            item = asyncio.run(self.store.add(7, pid, "graphic.png", image.getvalue()))
            describe.assert_not_awaited()
            self.assertFalse(item.extracted)
            self.assertEqual(item.kind, "image")
            score = self.connection.execute(
                "SELECT complexity FROM source WHERE sid = %s", (item.sid,),
            ).fetchone()[0]
            self.assertAlmostEqual(
                score, source_processing.image_complexity_score(image.getvalue()),
            )
            score = self.connection.execute(
                "SELECT complexity FROM source WHERE sid = %s", (item.sid,),
            ).fetchone()[0]
            self.assertAlmostEqual(
                score, source_processing.image_complexity_score(image.getvalue()),
            )
            asyncio.run(self.store.extract(7, pid, item.sid))
            describe.assert_awaited_once_with(image.getvalue())
            sources = asyncio.run(self.store.list_sources(7, pid))
            self.assertEqual(len(sources), 1)
            self.assertEqual(sources[0].sid, item.sid)
            self.assertEqual(sources[0].kind, "logo")
            self.assertEqual(sources[0].description, "A research logo")
            self.assertEqual((sources[0].width, sources[0].height), (300, 400))
            self.assertTrue(sources[0].extracted)
            dpi = self.connection.execute("SELECT dpi FROM source WHERE sid = %s", (item.sid,)).fetchone()[0]
            self.assertAlmostEqual(dpi, 300, delta=0.1)

    def test_extracted_density_persists_and_migration_is_repeatable(self) -> None:
        pid, _ = asyncio.run(self.store.new_or_existing(7))
        with tempfile.TemporaryDirectory() as directory, \
                patch.dict(os.environ, {"SOURCES_DIR": directory, "GCS_BUCKET": ""}):
            image = io.BytesIO()
            Image.new("RGB", (300, 150)).save(image, format="PNG", dpi=(300, 300))
            asset = source_processing.Asset(
                "figure.png", image.getvalue(), "image/png", "image",
                description="Figure", width=300, height=150, physical_width_mm=25.4, dpi=300,
            )
            parent = asyncio.run(self.store.add(7, pid, "paper.md", b"paper"))
            with patch.object(content.processing, "extract", return_value=source_processing.Processed(
                    text="paper", assets=[asset])):
                asyncio.run(self.store.extract(7, pid, parent.sid))
            self.assertEqual(self.connection.execute(
                "SELECT dpi FROM source WHERE parent = %s", (parent.sid,),
            ).fetchone()[0], 300)
            migration = (ROOT / "schema/source-dpi.sql").read_text()
            self.connection.execute(migration)
            self.connection.execute(migration)
            self.assertEqual(self.connection.execute(
                "SELECT dpi FROM source WHERE parent = %s", (parent.sid,),
            ).fetchone()[0], 300)


if __name__ == "__main__":
    unittest.main()
