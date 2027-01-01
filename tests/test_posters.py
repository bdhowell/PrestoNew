import asyncio
import os
import unittest
import uuid
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, patch

import openai
import psycopg
from fastapi import Depends, FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient
from lxml import html
from psycopg import sql
from starlette.requests import HTTPConnection

import content
import posters
from routers import posters as routes

ROOT = Path(__file__).resolve().parent.parent
DRAFT = posters.Poster(11, "<Research>", "Description", 36, 48, None, None, False, None, units="in")


class PosterRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.uid = 7
        self.session = {}
        self.store = AsyncMock()
        self.store.section_aliases.return_value = {}
        self.store.list.return_value = [DRAFT, replace(DRAFT, pid=12, purchased=True)]
        self.store.get.return_value = DRAFT
        self.store.unpurchased.return_value = None
        self.store.thumbnail_state.return_value = None
        self.store.content.return_value = (
            [("title", "<Research>"), ("results", "<script>alert(1)</script>")],
            [("Ada", "Institute")],
        )
        mocked = patch.object(posters, "store", return_value=self.store)
        mocked.start()
        self.addCleanup(mocked.stop)
        mocked = patch.object(content, "store", return_value=self.store)
        mocked.start()
        self.addCleanup(mocked.stop)

        async def identity(connection: HTTPConnection) -> None:
            self.request_state = connection.state
            connection.state.user_id = self.uid
            connection.state.user = {"user-name": "<Ada>"}
            connection.scope["session"] = self.session

        application = FastAPI(dependencies=[Depends(identity)])
        application.include_router(routes.router)
        application.mount("/static", StaticFiles(directory=ROOT / "static"))
        self.client = TestClient(application)

    def test_list_modes_highlight_draft_and_escape_content(self) -> None:
        self.store.list.return_value.append(replace(DRAFT, pid=13))
        for mode in ("list", "grid"):
            response = self.client.get("/posters/list", params={"view": mode})
            self.assertEqual(response.status_code, 200)
            self.assertIn('class="poster-card current"', response.text)
            self.assertIn('/posters/11/open', response.text)
            self.assertIn('/posters/13/open', response.text)
            self.assertEqual(response.text.count("Unpurchased poster</strong>"), 2)
            self.assertIn('/account/download?pid=12', response.text)
            self.assertIn('data-download-poster', response.text)
            self.assertIn('data-download-url="/account/download?pid=12"', response.text)
            self.assertNotIn('data-download-url="/account/download?pid=11"', response.text)
            self.assertIn('href="/posters/view?pid=12"', response.text)
            document = html.fromstring(response.text)
            print_buttons = document.xpath('//button[@data-download-poster]')
            self.assertEqual(len(print_buttons), 1)
            self.assertEqual(print_buttons[0].get("aria-label"), "Print <Research>")
            self.assertTrue(print_buttons[0].xpath('.//i[contains(concat(" ", normalize-space(@class), " "), " fa-print ")]'))
            for pid in (11, 12, 13):
                share = document.xpath(f'//*[@data-poster-id="{pid}"]//button[@data-share-poster="{pid}"]')
                self.assertEqual(len(share), 1)
                self.assertEqual(share[0].get("type"), "button")
                self.assertEqual(share[0].get("aria-label"), "Share <Research>")
                self.assertTrue(share[0].xpath('.//i[contains(concat(" ", normalize-space(@class), " "), " fa-share-from-square ")]'))
                buttons = document.xpath(f'//*[@data-poster-id="{pid}"]//button[@data-buy-poster]')
                self.assertEqual([button.get("data-buy-poster") for button in buttons],
                                 [str(pid)] if pid != 12 else [])
            self.assertFalse(document.xpath('//a[contains(@class, "poster-share")]'))
            purchased_link = document.xpath('//*[@data-poster-id="12"]/a')[0]
            self.assertIsNone(purchased_link.get("data-download-poster"))
            self.assertIn('&lt;Research&gt;', response.text)
            self.assertIn('data-new-poster', response.text)
            self.assertIn('src="/posters/11/thumbnail"', response.text)
            self.assertIn('src="/posters/12/thumbnail"', response.text)

    def test_purchased_viewer_renders_read_only_without_selecting_the_poster(self) -> None:
        self.session["poster_id"] = 99
        for template in posters.TEMPLATES:
            with self.subTest(template=template), patch.object(
                routes.layout, "balance_header_widths", AsyncMock(return_value={}),
            ):
                self.store.get.return_value = replace(DRAFT, purchased=True, template=template)
                response = self.client.get("/posters/view?pid=11")
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers["cache-control"], "private, no-store")
                document = html.fromstring(response.text)
                self.assertEqual(document.find("body").get("data-page"), "posters-view")
                brand, back = document.xpath('//nav/a')
                self.assertEqual(brand.get("class"), "menu-brand")
                self.assertEqual(brand.get("href"), "/")
                self.assertEqual(back.get("class"), "menu-back")
                self.assertEqual(back.get("href"), "/posters/list")
                self.assertIn("Back to posters", back.text_content())
                self.assertTrue(back.xpath("./strong/span"))
                self.assertTrue(document.xpath('//nav//a[@href="/account"]'))
                self.assertTrue(document.xpath('//*[@role="main" and @id="poster-container"]//*[@id="layout"]'))
                self.assertTrue(document.xpath('//*[@id="controls"]//*[@id="poster-zoom"]'))
                self.assertFalse(document.xpath(
                    '//dialog | //*[@id="editor-controls"] | '
                    '//*[@contenteditable="true" or @contenteditable="plaintext-only"]',
                ))
                self.assertNotIn('src="/static/javascript/layout-editor.js"', response.text)
                self.assertIn(f'href="/static/css/layouts/{template}.css"', response.text)
                self.assertEqual(self.session["poster_id"], 99)
        self.store.get.assert_awaited_with(7, 11)
        self.store.conference_details.assert_not_awaited()

    def test_shared_draft_has_no_buy_button(self) -> None:
        self.store.list.return_value = [replace(DRAFT, owner=False, editor=True)]
        response = self.client.get("/posters/list")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("data-buy-poster", response.text)

    def test_list_displays_assigned_conference_and_only_offers_set_on_editable_drafts(self) -> None:
        self.store.list.return_value = [
            replace(DRAFT, cid=5, conference_name="<Science Meeting>"),
            replace(DRAFT, pid=12, conference_date=datetime(2028, 1, 2)),
            replace(DRAFT, pid=13, purchased=True),
            replace(DRAFT, pid=14, owner=False, editor=False),
            replace(DRAFT, pid=15, owner=False, editor=True),
        ]
        document = html.fromstring(self.client.get("/posters/list").text)
        card = document.xpath('//*[@data-poster-id="11"]')[0]
        self.assertEqual(card.xpath('.//p[@class="poster-conference"]')[0].text_content().strip(), "<Science Meeting>")
        self.assertLess(card.text_content().index("<Science Meeting>"), card.text_content().index("Unpurchased poster"))
        self.assertEqual(
            document.xpath("//button[@data-set-conference]/@data-set-conference"), ["12", "15"],
        )
        self.assertIn("Not set", document.xpath('//*[@data-poster-id="13"]')[0].text_content())

    def test_viewer_checks_ownership_inputs_and_handles_drafts_and_errors(self) -> None:
        response = self.client.get("/posters/view?pid=11", follow_redirects=False)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(html.fromstring(response.text).find("body").get("data-read-only"), "true")
        for query in ("", "?pid=0", "?pid=-1", "?pid=abc"):
            self.assertEqual(self.client.get("/posters/view" + query).status_code, 422)
        self.store.get.return_value = None
        self.assertEqual(self.client.get("/posters/view?pid=12").status_code, 404)
        self.store.get.assert_awaited_with(7, 12)
        self.store.get.return_value = replace(DRAFT, purchased=True, width=None)
        self.assertEqual(self.client.get("/posters/view?pid=11").status_code, 409)
        self.store.get.return_value = replace(DRAFT, purchased=True)
        with patch.object(
            routes.layout, "layout", AsyncMock(side_effect=ValueError("Invalid layout")),
        ), self.assertLogs("routers.posters", "ERROR"):
            self.assertEqual(self.client.get("/posters/view?pid=11").status_code, 503)

    def test_list_does_not_render_stale_thumbnails(self) -> None:
        self.store.list.return_value = [DRAFT]
        self.store.thumbnail_state.return_value = SimpleNamespace(
            stale=True, revision=("poster revision", "source revision"),
        )
        with patch.object(
            routes.layout, "layout", AsyncMock(return_value="<html></html>"),
        ) as render_layout, patch.object(
            routes.poster_rendering, "poster_thumbnail", AsyncMock(return_value=b"png"),
        ):
            response = self.client.get("/posters/list")

        self.assertEqual(response.status_code, 200)
        self.assertIn('src="/posters/11/thumbnail"', response.text)
        render_layout.assert_not_awaited()
        self.store.thumbnail_state.assert_not_awaited()
        self.store.save_thumbnail.assert_not_awaited()

    def test_thumbnail_refreshes_stale_image_on_demand(self) -> None:
        state = SimpleNamespace(stale=True, revision=("poster revision", "source revision"))
        self.store.thumbnail_state.return_value = state
        self.store.save_thumbnail.return_value = True
        self.store.get.return_value = replace(DRAFT, logo=b"logo", logotype="png")
        self.store.poster_thumbnail.return_value = b"png"
        with patch.object(
            routes.layout, "layout", AsyncMock(return_value="<html></html>"),
        ) as render_layout, patch.object(
            routes.graphics, "embed_sources", AsyncMock(return_value="<html></html>"),
        ), patch.object(
            routes.poster_rendering, "poster_thumbnail", AsyncMock(return_value=b"png"),
        ) as render:
            response = self.client.get("/posters/11/thumbnail")
        self.assertEqual(response.status_code, 200)
        render_layout.assert_awaited_once_with(
            "arena", 11, uid=7, request=ANY, read_only=True,
        )
        render.assert_awaited_once_with("<html></html>", logo="data:image/png;base64,bG9nbw==")
        self.store.save_thumbnail.assert_awaited_once_with(7, 11, b"png", state.revision)
        self.store.poster_thumbnail.assert_awaited_once_with(7, 11)

    def test_thumbnail_refresh_accepts_text_preview_body(self) -> None:
        state = SimpleNamespace(stale=True, revision=("poster revision", "source revision"))
        self.store.thumbnail_state.return_value = state
        self.store.save_thumbnail.return_value = True
        self.store.poster_thumbnail.return_value = b"png"
        self.store.get.return_value = replace(DRAFT, width=None, height=None)
        with patch.object(
            routes, "preview", AsyncMock(return_value=SimpleNamespace(body="<html></html>")),
        ), patch.object(
            routes.graphics, "embed_sources", AsyncMock(return_value="<html></html>"),
        ), patch.object(
            routes.poster_rendering, "poster_thumbnail", AsyncMock(return_value=b"png"),
        ) as render:
            response = self.client.get("/posters/11/thumbnail")
        self.assertEqual(response.status_code, 200)
        render.assert_awaited_once_with("<html></html>", logo=None)

    def test_thumbnail_refresh_replaces_invalid_preview_utf8(self) -> None:
        state = SimpleNamespace(stale=True, revision=("poster revision", "source revision"))
        self.store.thumbnail_state.return_value = state
        self.store.save_thumbnail.return_value = True
        self.store.poster_thumbnail.return_value = b"png"
        self.store.get.return_value = replace(DRAFT, width=None, height=None)
        with patch.object(
            routes, "preview",
            AsyncMock(return_value=SimpleNamespace(body=b"<html>\xff</html>")),
        ), patch.object(
            routes.poster_rendering, "poster_thumbnail", AsyncMock(return_value=b"png"),
        ) as render, patch.object(
            routes.graphics, "embed_sources",
            AsyncMock(return_value="<html></html>"),
        ) as embed:
            response = self.client.get("/posters/11/thumbnail")
        self.assertEqual(response.status_code, 200)
        embed.assert_awaited_once_with("<html>�</html>", 7, 11)
        render.assert_awaited_once_with("<html></html>", logo=None)

    def test_list_does_not_render_a_current_thumbnail(self) -> None:
        self.store.thumbnail_state.return_value = SimpleNamespace(stale=False)
        with patch.object(routes.layout, "layout", AsyncMock()) as render_layout:
            response = self.client.get("/posters/list")
        self.assertEqual(response.status_code, 200)
        render_layout.assert_not_awaited()
        self.store.save_thumbnail.assert_not_awaited()

    def test_stored_thumbnail_is_owner_scoped_and_served_as_private_png(self) -> None:
        self.store.poster_thumbnail.return_value = b"\x89PNG\r\n\x1a\nimage"
        response = self.client.get("/posters/11/thumbnail")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "image/png")
        self.assertEqual(response.headers["cache-control"], "private, no-store")
        self.store.poster_thumbnail.assert_awaited_once_with(7, 11)

    def test_signed_out_pages_redirect_and_mutations_require_identity(self) -> None:
        self.uid = None
        for path in ("/posters/list", "/posters/open", "/posters/11/open", "/posters/view?pid=11"):
            response = self.client.get(path, follow_redirects=False)
            self.assertEqual(response.status_code, 303)
            self.assertEqual(response.headers["location"], "/account/signin")
        for path in ("/posters/check", "/posters/create"):
            self.assertEqual(self.client.post(path, json={}).status_code, 401)
        self.assertEqual(self.client.post("/posters/11/delete", json={"confirmed": True}).status_code, 401)
        self.assertEqual(self.client.get("/posters/11/preview").status_code, 401)
        self.store.list.assert_not_awaited()

    def test_search_normalizes_query_and_passes_sort_options(self) -> None:
        with patch.object(posters, "query_embedding", AsyncMock(return_value=([1.0], None))) as embed:
            response = self.client.get("/posters/list", params={
                "q": "  climate \n research ", "sort": "conference_date",
                "direction": "desc", "view": "grid",
            })
        self.assertEqual(response.status_code, 200)
        embed.assert_awaited_once_with("climate research")
        self.store.list.assert_awaited_once_with(7, "climate research", [1.0], "conference_date", "desc")
        self.assertEqual(self.client.get("/posters/list?sort=DROP%20TABLE").status_code, 422)
        self.assertEqual(self.client.get("/posters/list?direction=invalid").status_code, 422)
        self.assertEqual(self.client.get("/posters/list?view=invalid").status_code, 422)

    def test_blank_query_does_not_embed_and_search_unavailability_is_visible(self) -> None:
        with patch.object(posters, "query_embedding", AsyncMock(return_value=(None, "Keyword search only"))) as embed:
            self.client.get("/posters/list?q=%20%20")
            embed.assert_not_awaited()
            response = self.client.get("/posters/list?q=research")
        self.assertIn("Keyword search only", response.text)

    def test_create_poster_selects_draft_and_returns_conference_query_redirect(self) -> None:
        self.store.create.side_effect = [11, 12]
        response = self.client.post("/posters/create", json={})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ok": True, "redirect": "/conferences/query"})
        self.assertEqual(self.session["poster_id"], 11)
        self.assertEqual(self.request_state.pid, 11)
        response = self.client.post("/posters/create", json={})
        self.assertEqual(response.json(), {"ok": True, "redirect": "/conferences/query"})
        self.assertEqual(self.session["poster_id"], 12)
        self.assertEqual(self.store.create.await_count, 2)
        self.store.unpurchased.assert_not_awaited()
        self.store.initialize.assert_not_awaited()

    def test_existing_draft_does_not_block_creation_check(self) -> None:
        self.store.unpurchased.return_value = 11
        response = self.client.post("/posters/check", json={})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ok": True, "redirect": "/posters/create"})
        self.assertNotIn("poster_id", self.session)
        self.store.unpurchased.assert_not_awaited()
        self.store.create.assert_not_awaited()

    def test_open_current_draft_accepts_cleaned_affirmatives_and_sets_state(self) -> None:
        self.store.unpurchased.return_value = 11
        for answer in ("yes", " Sure ", "okay", "y"):
            response = self.client.post("/posters/open", json={"response": answer})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {
                "ok": True, "opened": True, "redirect": "/layout/edit?pid=11",
                "say": "<p>Here is your current unpurchased poster, &lt;Ada&gt;.</p>",
            })
            self.assertEqual(self.session["poster_id"], 11)
            self.assertEqual(self.request_state.poster, {"pid": 11})
        self.store.unpurchased.assert_awaited_with(7)

    def test_open_current_draft_cancels_nonaffirmatives_without_changing_selection(self) -> None:
        self.session["poster_id"] = 99
        for answer in ("no", "Not now", "maybe", "delete it"):
            response = self.client.post("/posters/open", json={"response": answer})
            self.assertEqual(response.json(), {"ok": True, "opened": False})
            self.assertEqual(self.session["poster_id"], 99)
        self.store.unpurchased.assert_not_awaited()

    def test_open_current_draft_rejects_invalid_replies_and_missing_draft(self) -> None:
        for answer in (None, True, "", " ", "y" * 2001):
            self.assertEqual(self.client.post("/posters/open", json={"response": answer}).status_code, 422)
        self.assertEqual(self.client.post("/posters/open", json={}).status_code, 404)
        with patch("identity.session", return_value=None):
            self.assertEqual(self.client.post("/posters/open", json={}).status_code, 503)
        self.uid = None
        self.assertEqual(self.client.post("/posters/open", json={}).status_code, 401)

    def test_get_open_current_redirects_with_id_and_flashes_message_once(self) -> None:
        self.store.unpurchased.return_value = 11
        response = self.client.get("/posters/open", follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/layout/edit?pid=11")
        self.assertEqual(self.session["poster_id"], 11)
        self.assertEqual(self.request_state.poster, {"pid": 11})
        self.assertIn("Here is your current unpurchased poster", self.session["wikkit_says"])
        page = self.client.get("/posters/list")
        self.assertIn("Here is your current unpurchased poster", page.text)
        self.assertNotIn("wikkit_says", self.session)
        self.assertNotIn("Here is your current unpurchased poster", self.client.get("/posters/list").text)

    def test_creation_requires_sessions_and_old_new_endpoint_is_removed(self) -> None:
        with patch("identity.session", return_value=None):
            self.assertEqual(self.client.post("/posters/create", json={}).status_code, 503)
        self.store.create.assert_not_awaited()
        self.assertEqual(self.client.post("/posters/new", json={}).status_code, 404)
        self.assertEqual(self.client.get("/posters/create").status_code, 405)

    def test_preview_applies_saved_theme_and_font_set(self) -> None:
        self.store.get.return_value = replace(DRAFT, theme="blues", fonts="technical")
        response = self.client.get("/posters/11/preview")
        self.assertEqual(response.status_code, 200)
        self.assertIn(
            'class="poster-document blue corners-very-rounded '
            'colored-poster-header colored-section-headers technical arena"',
            response.text,
        )
        self.assertIn('href="/static/css/fonts.css"', response.text)

    def test_preview_uses_alias_in_place_of_embedded_heading(self) -> None:
        self.store.content.return_value = ([("results", "<h2>Results</h2><p>Evidence</p>")], [])
        self.store.section_aliases.return_value = {"results": "<Findings>"}
        response = self.client.get("/posters/11/preview")
        self.assertIn("<h2>&lt;Findings&gt;</h2>", response.text)
        self.assertNotIn("<h2>Results</h2>", response.text)
        self.assertIn("<p>Evidence</p>", response.text)

    def test_preview_places_qr_beside_additional_information(self) -> None:
        self.store.content.return_value = ([
            ("title", "Research"),
            ("qrcode", "https://example.test"),
            ("additional information", "<p>Contact</p>"),
        ], [])
        response = self.client.get("/posters/11/preview")
        self.assertEqual(response.status_code, 200)
        self.assertIn('class="additional-information-qr" contenteditable="false"', response.text)
        self.assertIn('alt="QR code for additional information"', response.text)
        self.assertIn("<p>Contact</p>", response.text)
        self.assertNotIn("(Additional Information QR code)", response.text)

    def test_new_draft_without_dimensions_has_explicit_preview_placeholder(self) -> None:
        self.store.get.return_value = replace(DRAFT, width=None, height=None, description=None)
        response = self.client.get("/posters/11/preview")
        self.assertEqual(response.status_code, 200)
        self.assertIn("poster dimensions have not been set", response.text)
        self.assertEqual(response.headers["cache-control"], "private, no-store")
        self.store.content.assert_not_awaited()

    def test_draft_open_selects_owner_checked_poster_and_redirects_to_editor(self) -> None:
        response = self.client.get("/posters/11/open", follow_redirects=False)
        self.assertEqual(response.headers["location"], "/layout/edit")
        self.assertEqual(self.session["poster_id"], 11)
        self.store.get.assert_awaited_once_with(7, 11)
        self.store.get.return_value = None
        self.assertEqual(self.client.get("/posters/99/open").status_code, 404)

    def test_purchased_open_downloads_and_preview_is_owner_scoped(self) -> None:
        self.store.get.return_value = replace(DRAFT, purchased=True, theme="basic")
        response = self.client.get("/posters/11/open", follow_redirects=False)
        self.assertEqual(response.headers["location"], "/posters/list?download=11")
        response = self.client.get("/posters/list?download=11")
        self.assertEqual(response.status_code, 200)
        self.assertIn("data-auto-download", response.text)
        self.assertIn('data-poster-name="&lt;Research&gt;"', response.text)
        self.assertIn("/account/download?pid=11", response.text)
        response = self.client.get("/posters/11/preview")
        self.assertEqual(response.status_code, 200)
        self.assertIn('data-width="3456.0"', response.text)
        self.assertIn('data-height="4608.0"', response.text)
        self.assertIn("&lt;script&gt;", response.text)
        self.assertNotIn("<script>alert", response.text)
        self.assertEqual(response.headers["cache-control"], "private, no-store")
        self.store.content.assert_awaited_once_with(7, 11)
        self.store.get.return_value = None
        self.assertEqual(self.client.get("/posters/list?download=99").status_code, 404)
        self.assertEqual(self.client.get("/posters/99/preview").status_code, 404)

    def test_view_page_is_removed_and_drafts_cannot_auto_download(self) -> None:
        self.assertEqual(self.client.get("/posters/11/view").status_code, 404)
        response = self.client.get("/posters/list?download=11", follow_redirects=False)
        self.assertEqual(response.headers["location"], "/posters/11/open")

    def test_delete_requires_confirmation_and_clears_selected_poster(self) -> None:
        for value in (None, False, "true", 1):
            response = self.client.post("/posters/11/delete", json={"confirmed": value})
            self.assertEqual(response.status_code, 422)
        self.store.delete.assert_not_awaited()
        self.store.delete.return_value = True
        self.session["poster_id"] = 11
        response = self.client.post("/posters/11/delete", json={"confirmed": True})
        self.assertTrue(response.json()["ok"])
        self.assertNotIn("poster_id", self.session)
        self.store.delete.assert_awaited_once_with(7, 11)
        self.store.delete.return_value = False
        self.assertEqual(self.client.post("/posters/99/delete", json={"confirmed": True}).status_code, 404)

    def test_mutations_reject_cross_origin_and_non_json_requests(self) -> None:
        for path in ("/posters/check", "/posters/create", "/posters/open", "/posters/11/delete", "/posters/delete"):
            self.assertEqual(self.client.post(path, data={}).status_code, 415)
            self.assertEqual(self.client.post(path, json={}, headers={"Origin": "https://evil.example"}).status_code, 403)
        self.store.create.assert_not_awaited()
        self.store.unpurchased.assert_not_awaited()
        self.store.delete.assert_not_awaited()

    def test_ajax_delete_prompts_with_owner_checked_escaped_title(self) -> None:
        response = self.client.post("/posters/delete", json={"pid": 11})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {
            "ok": True, "confirmation_required": True,
            "say": (
                '<p>Are you sure you want to delete "&lt;Research&gt;?"</p>'
                '<p class="centered">'
                '<button class="action" data-sends="yes" data-group="confirmation">Yes</button> &nbsp;'
                '<button class="action" data-sends="no" data-group="confirmation">No</button>'
                "</p>"
            ),
        })
        self.assertEqual(self.session["delete_poster_id"], 11)
        self.store.get.assert_awaited_once_with(7, 11)
        self.store.delete.assert_not_awaited()

    def test_ajax_delete_accepts_clean_response_affirmatives_and_clears_selection(self) -> None:
        self.store.delete.return_value = True
        for answer in ("yes", " Sure ", "okay", "y"):
            with self.subTest(answer=answer):
                self.session["poster_id"] = 11
                self.client.post("/posters/delete", json={"pid": 11})
                response = self.client.post("/posters/delete", json={"pid": 11, "response": answer})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json(), {
                    "ok": True, "deleted": True,
                    "say": "<p>Okay, I deleted your poster.</p>",
                })
                self.assertNotIn("poster_id", self.session)
                self.assertNotIn("delete_poster_id", self.session)
        self.store.delete.assert_awaited_with(7, 11)
        response = self.client.post("/posters/delete", json={"pid": 11, "response": "yes"})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.store.delete.await_count, 4)

    def test_ajax_delete_nonaffirmatives_cancel_without_deleting(self) -> None:
        self.session["poster_id"] = 12
        for answer in ("no", "nope", "maybe", "delete it", "not now"):
            with self.subTest(answer=answer):
                self.client.post("/posters/delete", json={"pid": 11})
                response = self.client.post("/posters/delete", json={"pid": 11, "response": answer})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json(), {
                    "ok": True, "deleted": False,
                    "say": "<p>Okay, I won&rsquo;t delete your poster.</p>",
                })
                self.assertNotIn("delete_poster_id", self.session)
                self.assertEqual(self.session["poster_id"], 12)
        self.store.delete.assert_not_awaited()

    def test_ajax_delete_rejects_missing_prompt_invalid_inputs_and_wrong_owner(self) -> None:
        self.assertEqual(self.client.post("/posters/delete", json={
            "pid": 11, "response": "yes",
        }).status_code, 409)
        for pid in (None, True, "11", 0, -1):
            self.assertEqual(self.client.post("/posters/delete", json={"pid": pid}).status_code, 422)
        self.client.post("/posters/delete", json={"pid": 11})
        for answer in (None, True, "", " ", "y" * 2001):
            self.assertEqual(self.client.post("/posters/delete", json={
                "pid": 11, "response": answer,
            }).status_code, 422)
        self.assertEqual(self.client.post("/posters/delete", json={
            "pid": 12, "response": "yes",
        }).status_code, 409)
        self.store.get.return_value = None
        self.assertEqual(self.client.post("/posters/delete", json={"pid": 99}).status_code, 404)
        self.store.delete.assert_not_awaited()
        self.uid = None
        self.assertEqual(self.client.post("/posters/delete", json={"pid": 11}).status_code, 401)

    def test_ajax_delete_reports_database_failures_and_disappeared_posters(self) -> None:
        self.store.get.side_effect = psycopg.OperationalError("unavailable")
        with self.assertLogs("routers.posters", "ERROR"):
            self.assertEqual(self.client.post("/posters/delete", json={"pid": 11}).status_code, 503)
        self.store.get.side_effect = None
        self.client.post("/posters/delete", json={"pid": 11})
        self.store.delete.side_effect = psycopg.OperationalError("unavailable")
        with self.assertLogs("routers.posters", "ERROR"):
            self.assertEqual(self.client.post("/posters/delete", json={
                "pid": 11, "response": "yes",
            }).status_code, 503)
        self.store.delete.side_effect = None
        self.store.delete.return_value = False
        self.assertEqual(self.client.post("/posters/delete", json={
            "pid": 11, "response": "yes",
        }).status_code, 404)
        self.store.delete.side_effect = content.SourceDeletionError("could not remove source")
        with self.assertLogs("routers.posters", "ERROR"):
            self.assertEqual(self.client.post("/posters/11/delete", json={
                "confirmed": True,
            }).status_code, 503)

    def test_database_errors_are_visible(self) -> None:
        self.store.list.side_effect = psycopg.OperationalError("unavailable")
        self.store.create.side_effect = psycopg.OperationalError("unavailable")
        self.store.unpurchased.side_effect = psycopg.OperationalError("unavailable")
        self.store.delete.side_effect = psycopg.OperationalError("unavailable")
        with self.assertLogs("routers.posters", "ERROR"):
            response = self.client.get("/posters/list")
            self.assertEqual(response.status_code, 503)
            self.assertIn("could not be loaded", response.text)
            self.assertEqual(self.client.post("/posters/create", json={}).status_code, 503)
            self.assertEqual(self.client.post("/posters/open", json={}).status_code, 503)
            self.assertEqual(self.client.post("/posters/11/delete", json={"confirmed": True}).status_code, 503)


class PosterValueTests(unittest.IsolatedAsyncioTestCase):
    def test_font_scale_uses_physical_area_in_any_supported_units(self) -> None:
        for width, height, units, expected in (
            (36, 36, "in", 1), (36, 48, "in", 4 / 3),
            (72, 72, "in", 4), (96, 96, "in", 64 / 9),
            (100, 150, "cm", 15000 / (91.44 ** 2)),
            (1000, 1500, "mm", 15000 / (91.44 ** 2)),
        ):
            with self.subTest(width=width, height=height, units=units):
                poster = replace(DRAFT, width=width, height=height, units=units)
                self.assertAlmostEqual(poster.font_scale, expected)

    async def test_font_update_is_validated_owner_scoped_and_invalidates_cache(self) -> None:
        store = posters.PosterStore()
        connection = AsyncMock()
        with patch.object(store, "_connect", AsyncMock(return_value=connection)), patch.object(
            store, "invalidate",
        ) as invalidate:
            for row, expected in (((11,), True), (None, False)):
                connection.execute.return_value.fetchone.return_value = row
                self.assertEqual(await store.set_fonts(7, 11, "modern"), expected)
            self.assertEqual(invalidate.call_count, 4)
            invalidate.assert_called_with(7, 11)
            with self.assertRaises(ValueError):
                await store.set_fonts(7, 11, "unknown")
        statement, params = connection.execute.call_args.args
        self.assertIn("SET fonts = %s, updated = now()", statement)
        self.assertIn("poster_access(p.uid, p.pid, %s, TRUE) AND p.pid = %s", statement)
        self.assertIn("NOT EXISTS", statement)
        self.assertIn("purchase", statement)
        self.assertEqual(params, ("modern", 7, 11))

    async def test_theme_update_is_validated_owner_scoped_and_invalidates_cache(self) -> None:
        store = posters.PosterStore()
        connection = AsyncMock()
        settings = posters.ThemeSettings(
            corners="rounded",
            colored_poster_header=True,
            colored_section_headers=False,
        )
        with patch.object(store, "_connect", AsyncMock(return_value=connection)), patch.object(
            store, "invalidate",
        ) as invalidate:
            for row, expected in (((11,), True), (None, False)):
                connection.execute.return_value.fetchone.return_value = row
                self.assertEqual(await store.set_theme(7, 11, "green", settings), expected)
            self.assertEqual(invalidate.call_count, 4)
            invalidate.assert_called_with(7, 11)
            with self.assertRaises(ValueError):
                await store.set_theme(7, 11, "unknown", settings)
        statement, params = connection.execute.call_args.args
        self.assertIn("theme-settings", statement)
        self.assertIn("NOT EXISTS", statement)
        self.assertIn("purchase", statement)
        self.assertEqual(params[0], "green")
        self.assertEqual(params[1].obj, settings.model_dump())
        self.assertEqual(params[2:], (7, 11))

    async def test_resumption_update_is_parameterized_and_owner_scoped(self) -> None:
        store = posters.PosterStore()
        connection = AsyncMock()
        url = "/layout/edit?pid=11&title=O%27Brien&tag=a&tag=b"
        with patch.object(store, "_connect", AsyncMock(return_value=connection)):
            for row, expected in (((11,), True), (None, False)):
                connection.execute.return_value.fetchone.return_value = row
                self.assertEqual(await store.set_resumption(7, 11, url), expected)
        statement, params = connection.execute.call_args.args
        self.assertIn("WHERE uid = %s AND pid = %s", statement)
        self.assertEqual(params, (url, 7, 11))

    async def test_shared_draft_check_uses_owner_and_does_not_write(self) -> None:
        store = posters.PosterStore()
        connection = AsyncMock()
        connection.execute.return_value.fetchall.return_value = [(11,)]
        with patch.object(store, "_connect", AsyncMock(return_value=connection)):
            self.assertEqual(await store.unpurchased(7), 11)
        statement, params = connection.execute.call_args.args
        self.assertIn("uid = %s", statement)
        self.assertIn("NOT EXISTS", statement)
        self.assertEqual(params, (7,))
        connection.execute.assert_awaited_once()

    async def test_purchase_locks_user_before_poster_and_debit(self) -> None:
        store = posters.PosterStore()
        for user_row, poster_row, purchase_row, credit_row, expected in (
            (None, None, None, None, False),
            ((7,), None, None, None, False),
            ((7,), (11,), (1,), None, True),
            ((7,), (11,), None, None, False),
            ((7,), (11,), None, (0,), True),
        ):
            connection = AsyncMock()
            results = [AsyncMock() for _ in range(5)]
            for result, row in zip(results, (user_row, poster_row, purchase_row, credit_row)):
                result.fetchone.return_value = row
            connection.execute.side_effect = results
            with patch.object(store, "_connect", AsyncMock(return_value=connection)), patch.object(
                store, "invalidate",
            ) as invalidate:
                self.assertEqual(await store.purchase(7, 11, 0, "test"), expected)
            calls = connection.execute.await_args_list
            self.assertEqual(calls[0].args, ('SELECT uid FROM "user" WHERE uid = %s FOR UPDATE', (7,)))
            if user_row is not None:
                self.assertIn("FROM poster", calls[1].args[0])
                self.assertIn("FOR UPDATE", calls[1].args[0])
            if len(calls) > 3:
                self.assertIn('UPDATE "user" SET printable = printable - 1', calls[3].args[0])
            self.assertEqual(invalidate.call_count, int(expected))

    async def test_unprint_locks_owner_and_invalidates_only_after_purchase_removal(self) -> None:
        store = posters.PosterStore()
        for user_row, poster_row, purchase_row, expected in (
            (None, None, None, False), ((7,), None, None, False),
            ((7,), (11,), None, False), ((7,), (11,), (11,), True),
        ):
            connection = AsyncMock()
            user, poster, purchase, refund = (AsyncMock() for _ in range(4))
            user.fetchone.return_value = user_row
            poster.fetchone.return_value = poster_row
            purchase.fetchone.return_value = purchase_row
            connection.execute.side_effect = [user, poster, purchase, refund]
            with patch.object(store, "_connect", AsyncMock(return_value=connection)), patch.object(
                store, "invalidate",
            ) as invalidate:
                self.assertEqual(await store.unprint(7, 11), expected)
                calls = connection.execute.await_args_list
                self.assertEqual(calls[0].args, ('SELECT uid FROM "user" WHERE uid = %s FOR UPDATE', (7,)))
                if user_row is not None:
                    self.assertEqual(calls[1].args, (
                        "SELECT pid FROM poster WHERE uid = %s AND pid = %s FOR UPDATE", (7, 11),
                    ))
                if poster_row is not None:
                    self.assertEqual(calls[2].args, (
                        "DELETE FROM purchase WHERE uid = %s AND pid = %s RETURNING pid", (7, 11),
                    ))
                if expected:
                    self.assertEqual(calls[3].args, (
                        'UPDATE "user" SET printable = printable + 1 WHERE uid = %s', (7,),
                    ))
                    invalidate.assert_called_once_with(7, 11)
                else:
                    invalidate.assert_not_called()

    async def test_unpurchase_last_deletes_newest_purchase_and_invalidates_cache(self) -> None:
        store = posters.PosterStore()
        connection = AsyncMock()
        candidate, owner, latest, deleted, refund = (AsyncMock() for _ in range(5))
        candidate.fetchone.return_value = latest.fetchone.return_value = (11, 7, "created")
        owner.fetchone.return_value = (7,)
        deleted.fetchone.return_value = (11,)
        connection.execute.side_effect = [candidate, owner, latest, deleted, refund]
        with patch.object(store, "_connect", AsyncMock(return_value=connection)), patch.object(
            store,
            "invalidate",
        ) as invalidate:
            self.assertEqual(await store.unpurchase_last(), (11, 7))
        calls = connection.execute.await_args_list
        self.assertIn("ORDER BY created DESC, pid DESC LIMIT 1", calls[0].args[0])
        self.assertEqual(calls[1].args, ('SELECT uid FROM "user" WHERE uid = %s FOR UPDATE', (7,)))
        self.assertEqual(calls[2].args, calls[0].args)
        self.assertEqual(calls[3].args, (
            "DELETE FROM purchase WHERE pid = %s AND uid = %s RETURNING pid", (11, 7),
        ))
        self.assertEqual(calls[4].args, (
            'UPDATE "user" SET printable = printable + 1 WHERE uid = %s', (7,),
        ))
        invalidate.assert_called_once_with(7, 11)

    async def test_unpurchase_last_retries_if_newest_purchase_changes(self) -> None:
        store = posters.PosterStore()
        first, second = AsyncMock(), AsyncMock()
        first_candidate, first_owner, changed = (AsyncMock() for _ in range(3))
        first_candidate.fetchone.return_value = (11, 7, "earlier")
        first_owner.fetchone.return_value = (7,)
        changed.fetchone.return_value = (12, 8, "later")
        first.execute.side_effect = [first_candidate, first_owner, changed]
        candidate, owner, latest, deleted, refund = (AsyncMock() for _ in range(5))
        candidate.fetchone.return_value = latest.fetchone.return_value = (12, 8, "later")
        owner.fetchone.return_value = (8,)
        deleted.fetchone.return_value = (12,)
        second.execute.side_effect = [candidate, owner, latest, deleted, refund]
        with patch.object(store, "_connect", AsyncMock(side_effect=[first, second])), patch.object(
            store, "invalidate",
        ) as invalidate:
            self.assertEqual(await store.unpurchase_last(), (12, 8))
        self.assertEqual(first.execute.await_count, 3)
        first.__aexit__.assert_awaited_once()
        self.assertEqual(second.execute.await_args_list[1].args[1], (8,))
        invalidate.assert_called_once_with(8, 12)

    async def test_unpurchase_last_returns_none_if_candidate_disappears(self) -> None:
        store = posters.PosterStore()
        first, second = AsyncMock(), AsyncMock()
        candidate, owner, latest = (AsyncMock() for _ in range(3))
        candidate.fetchone.return_value = (11, 7, "created")
        owner.fetchone.return_value = (7,)
        latest.fetchone.return_value = None
        first.execute.side_effect = [candidate, owner, latest]
        second.execute.return_value.fetchone.return_value = None
        with patch.object(store, "_connect", AsyncMock(side_effect=[first, second])), patch.object(
            store, "invalidate",
        ) as invalidate:
            self.assertIsNone(await store.unpurchase_last())
        self.assertEqual(first.execute.await_count, 3)
        self.assertEqual(second.execute.await_count, 1)
        invalidate.assert_not_called()

    async def test_record_download_checks_purchase_after_locking_owned_poster(self) -> None:
        store = posters.PosterStore()
        connection = AsyncMock()
        owner, purchase = AsyncMock(), AsyncMock()
        owner.fetchone.return_value = (11,)
        purchase.fetchone.return_value = None
        connection.execute.side_effect = [owner, purchase]
        with patch.object(store, "_connect", AsyncMock(return_value=connection)):
            self.assertFalse(await store.record_download(7, 11, "draft", 3))
        self.assertEqual(connection.execute.await_args_list[0].args, (
            "SELECT pid FROM poster WHERE uid = %s AND pid = %s FOR UPDATE", (7, 11),
        ))
        self.assertEqual(connection.execute.await_args_list[1].args, (
            "SELECT 1 FROM purchase WHERE uid = %s AND pid = %s", (7, 11),
        ))

    async def test_creation_inserts_null_dimensions_without_checking_for_drafts(self) -> None:
        store = posters.PosterStore()
        connection = AsyncMock()
        owner, inserted = AsyncMock(), AsyncMock()
        owner.fetchone.return_value = (7,)
        inserted.fetchone.return_value = (11,)
        connection.execute.side_effect = [owner, inserted]
        with patch.object(store, "_connect", AsyncMock(return_value=connection)), patch.object(
            posters.random, "choice", side_effect=["blue", "technical"],
        ) as choose:
            self.assertEqual(await store.create(7), 11)
        self.assertEqual(choose.call_args_list[0].args, (posters.installed_themes(),))
        self.assertEqual(choose.call_args_list[1].args, (posters.installed_fonts(),))
        calls = connection.execute.await_args_list
        self.assertIn("FOR UPDATE", calls[0].args[0])
        self.assertEqual(len(calls), 2)
        self.assertIn("INSERT INTO poster (uid, width, height, theme, fonts, created)", calls[1].args[0])
        self.assertIn("VALUES (%s, NULL, NULL,", calls[1].args[0])
        uid, theme, fonts = calls[1].args[1]
        self.assertEqual(uid, 7)
        self.assertIn(theme, posters.installed_themes())
        self.assertIn(fonts, posters.installed_fonts())
        self.assertEqual((theme, fonts), ("blue", "technical"))

    async def test_embedding_fallback_is_explicit(self) -> None:
        with patch.dict(os.environ, {"OPENAI_API_KEY": ""}):
            embedding, notice = await posters.query_embedding("research")
        self.assertIsNone(embedding)
        self.assertIn("keyword", notice)
        client = AsyncMock()
        client.embeddings.create.side_effect = openai.APIConnectionError(request=None)
        context = AsyncMock()
        context.__aenter__.return_value = client
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test"}), patch.object(openai, "AsyncOpenAI", return_value=context):
            with self.assertLogs("posters", "WARNING"):
                embedding, notice = await posters.query_embedding("research")
        self.assertIsNone(embedding)
        self.assertIsNotNone(notice)

    async def test_dimensions_reject_unsafe_values(self) -> None:
        self.assertEqual(DRAFT.inches, (36, 48))
        for width, height, units in (
            (None, 48, "in"), (36, None, "in"), (0, 48, "in"),
            (36, 99999, "in"), (-1, 48, "in"), (36, 48, "invalid"),
        ):
            with self.subTest(width=width, height=height, units=units), self.assertRaises(ValueError):
                replace(DRAFT, width=width, height=height, units=units).inches

    async def test_selected_poster_identity_is_revalidated(self) -> None:
        connection = HTTPConnection({"type": "http", "headers": [], "session": {"poster_id": 11}})
        connection.state.user_id = 7
        store = AsyncMock()
        with patch.object(posters, "store", return_value=store):
            store.get.return_value = DRAFT
            await posters.poster_context(connection)
            self.assertEqual(connection.state.poster_id, 11)
            store.get.return_value = None
            await posters.poster_context(connection)
            self.assertIsNone(connection.state.poster_id)
            self.assertNotIn("poster_id", connection.scope["session"])


@unittest.skipUnless(os.environ.get("POSTERS_TEST_DATABASE_URL"), "Set POSTERS_TEST_DATABASE_URL for isolated PostgreSQL tests")
class SectionOriginalMigrationTests(unittest.TestCase):
    def test_backfill_and_repeat_preserve_first_content(self) -> None:
        schema = "test_section_original_" + uuid.uuid4().hex
        connection = psycopg.connect(os.environ["POSTERS_TEST_DATABASE_URL"], autocommit=True)
        self.addCleanup(connection.close)
        connection.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        self.addCleanup(
            connection.execute, sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)),
        )
        connection.execute(sql.SQL("SET search_path TO {}, public").format(sql.Identifier(schema)))
        connection.execute("CREATE TABLE section (id INTEGER PRIMARY KEY, content TEXT NOT NULL)")
        connection.execute("INSERT INTO section VALUES (1, 'Existing edit'), (2, E' \\n\\t')")
        migration = (ROOT / "schema/section-original.sql").read_text()
        connection.execute(migration)
        self.assertEqual(
            connection.execute("SELECT id, original FROM section ORDER BY id").fetchall(),
            [(1, "Existing edit"), (2, None)],
        )
        connection.execute("UPDATE section SET content = 'New edit' WHERE id = 1")
        connection.execute("UPDATE section SET content = '<p>First</p>' WHERE id = 2")
        connection.execute("INSERT INTO section (id, content) VALUES (3, '<p><br></p>')")
        connection.execute(migration)
        self.assertEqual(
            connection.execute("SELECT id, original FROM section ORDER BY id").fetchall(),
            [(1, "Existing edit"), (2, "<p>First</p>"), (3, "<p><br></p>")],
        )


@unittest.skipUnless(os.environ.get("POSTERS_TEST_DATABASE_URL"), "Set POSTERS_TEST_DATABASE_URL for isolated PostgreSQL tests")
class PosterDatabaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.schema = "test_posters_" + uuid.uuid4().hex
        cls.dsn = os.environ["POSTERS_TEST_DATABASE_URL"]
        cls.connection = psycopg.connect(cls.dsn, autocommit=True)
        cls.connection.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(cls.schema)))
        cls.addClassCleanup(cls.cleanup_schema)
        cls.connection.execute(sql.SQL("SET search_path TO {}, public").format(sql.Identifier(cls.schema)))
        cls.connection.execute((ROOT / "schema/schema.sql").read_text())
        cls.store = posters.PosterStore("POSTERS_TEST_DATABASE_URL", cls.schema)

    @classmethod
    def cleanup_schema(cls) -> None:
        cls.connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(cls.schema)))
        cls.connection.close()

    def setUp(self) -> None:
        self.store._last = None
        self.connection.execute('TRUNCATE "user" RESTART IDENTITY CASCADE')
        self.connection.execute("""
            INSERT INTO "user" (uid, name, username, email, password, pwd_updated, created, updated)
            VALUES (7, 'Ada', 'ada', 'ada@example.com', 'hash', now(), now(), now()),
                   (8, 'Grace', 'grace', 'grace@example.com', 'hash', now(), now(), now())
        """)

    def create(self, name: str, uid: int = 7) -> int:
        row = self.connection.execute(
            "INSERT INTO poster (uid, description, created) VALUES (%s, %s, now()) RETURNING pid",
            (uid, name),
        ).fetchone()
        return row[0]

    def purchase(self, pid: int) -> None:
        self.connection.execute(
            "INSERT INTO purchase VALUES (%s, 7, 10, 'test', now())", (pid,)
        )

    def optimization_values(self):
        return {
            "sizing": posters.LayoutSizing(left=.04),
            "fonts": posters.FontSizing(sections=.95, title=1.1),
            "geometry": posters.LayoutGeometry(
                scale=.8, header=.1, layout=.8, columns=[.25, .5, .25],
                rows=[.8, .2], vertical={}, horizontal={},
            ),
            "sections": {"results": "<p>Optimized graphic content.</p>"},
        }

    def test_optimization_commit_persists_all_groups_and_preserves_other_attributes(self):
        pid = self.create("Research")
        self.connection.execute(
            "UPDATE poster SET attributes = %s WHERE pid = %s",
            (posters.Jsonb({"custom": True, "layout-resizing": {"central": {"left": .1}}}), pid),
        )
        snapshot = asyncio.run(self.store.optimization_snapshot(7, pid))
        values = self.optimization_values()
        self.assertTrue(asyncio.run(self.store.save_optimization(
            7, pid, "arena", snapshot, **values,
        )))
        attributes = self.connection.execute(
            "SELECT attributes FROM poster WHERE pid = %s", (pid,),
        ).fetchone()[0]
        self.assertEqual(attributes["layout-resizing"]["arena"], values["sizing"].model_dump())
        self.assertEqual(attributes["layout-resizing"]["central"], {"left": .1})
        self.assertEqual(attributes["layout-geometry"]["arena"], values["geometry"].model_dump())
        self.assertEqual(attributes["font-sizing"], values["fonts"].model_dump())
        self.assertTrue(attributes["custom"])
        self.assertEqual(asyncio.run(self.store.content(7, pid))[0], list(values["sections"].items()))
        self.assertFalse(asyncio.run(self.store.save_optimization(
            7, pid, "arena", snapshot, **values,
        )))

    def test_optimization_rejects_changed_content_sources_authors_and_purchases(self):
        for change in ("content", "source", "author", "purchase"):
            with self.subTest(change=change):
                pid = self.create("Research")
                snapshot = asyncio.run(self.store.optimization_snapshot(7, pid))
                if change == "content":
                    asyncio.run(self.store.save_section(7, pid, "results", "New text"))
                elif change == "source":
                    self.connection.execute(
                        "INSERT INTO source (pid, kind, size, mimetype) VALUES (%s, 'image', 10, 'image/png')",
                        (pid,),
                    )
                elif change == "author":
                    self.connection.execute("INSERT INTO authors (pid, name) VALUES (%s, 'New author')", (pid,))
                else:
                    self.purchase(pid)
                self.assertFalse(asyncio.run(self.store.save_optimization(
                    7, pid, "arena", snapshot, **self.optimization_values(),
                )))
                self.assertNotIn("font-sizing", self.connection.execute(
                    "SELECT attributes FROM poster WHERE pid = %s", (pid,),
                ).fetchone()[0])
                self.assertIsNone(asyncio.run(self.store.optimization_snapshot(8, pid)))

    def test_optimization_failure_rolls_back_content_and_settings(self):
        pid = self.create("Research")
        snapshot = asyncio.run(self.store.optimization_snapshot(7, pid))
        values = self.optimization_values()
        values["sections"]["invalid section"] = "Invalid"
        with self.assertRaises(psycopg.Error):
            asyncio.run(self.store.save_optimization(7, pid, "arena", snapshot, **values))
        self.assertEqual(asyncio.run(self.store.content(7, pid))[0], [])
        self.assertNotIn("font-sizing", self.connection.execute(
            "SELECT attributes FROM poster WHERE pid = %s", (pid,),
        ).fetchone()[0])

    def test_sharing_migration_preserves_existing_invitations(self) -> None:
        pid = self.create("Research")
        self.connection.execute("ALTER TABLE sharing DROP COLUMN message")
        self.connection.execute("ALTER TABLE sharing RENAME COLUMN created TO sent")
        self.connection.execute("ALTER INDEX idx_sharing_created RENAME TO idx_sharing_sent")
        self.connection.execute(
            "INSERT INTO sharing (pid, name, email, sent) "
            "VALUES (%s, 'Ada', 'recipient@example.test', '2024-01-02T03:04:05Z')", (pid,),
        )
        migration = (ROOT / "schema/sharing.sql").read_text()
        self.connection.execute(migration)
        self.connection.execute(migration)
        row = self.connection.execute(
            "SELECT email, created = '2024-01-02T03:04:05Z'::timestamptz, message "
            "FROM sharing WHERE pid = %s", (pid,),
        ).fetchone()
        self.assertEqual(row, ("recipient@example.test", True, None))

    def test_poster_attributes_migration_moves_only_owner_configuration(self) -> None:
        pid = self.create("Research")
        self.connection.execute(
            "UPDATE poster SET attributes = %s WHERE pid = %s",
            (posters.Jsonb({"listSpacing": 2.0}), pid),
        )
        self.connection.execute(
            "INSERT INTO userposter (uid, pid, editor, settings) VALUES "
            "(7, %s, 1, %s), (8, %s, 1, %s)",
            (
                pid, posters.Jsonb({"font-sizing": {"title": 1.2}, "custom": "owner"}),
                pid, posters.Jsonb({"font-sizing": {"title": 0.8}, "custom": "shared"}),
            ),
        )
        migration = (ROOT / "schema/poster-attributes.sql").read_text()
        self.connection.execute(migration)
        self.connection.execute(migration)
        self.assertEqual(self.connection.execute(
            "SELECT attributes FROM poster WHERE pid = %s", (pid,),
        ).fetchone()[0], {
            "listSpacing": 2.0,
            "sentenceSeparation": 1.5,
            "lineSpacing": 1.5,
            "sideMargins": 1.0,
            "font-sizing": {"title": 1.2},
        })
        self.assertEqual(self.connection.execute(
            "SELECT uid, settings FROM userposter WHERE pid = %s ORDER BY uid", (pid,),
        ).fetchall(), [(7, {"custom": "owner"}), (8, {"custom": "shared"})])

        async def verify_shared_attribute() -> None:
            owner = await self.store.get(7, pid)
            shared = await self.store.get(8, pid)
            self.assertEqual(owner.font_sizing, shared.font_sizing)
            self.assertEqual(shared.font_sizing, {"title": 1.2})

        asyncio.run(verify_shared_attribute())

    def test_new_posters_start_with_spacing_attributes(self) -> None:
        pid = asyncio.run(self.store.create(7))
        self.assertEqual(self.connection.execute(
            "SELECT attributes FROM poster WHERE pid = %s", (pid,),
        ).fetchone()[0], {
            "listSpacing": 1.5,
            "sentenceSeparation": 1.5,
            "lineSpacing": 1.5,
            "sideMargins": 1.0,
        })

    def test_download_recording_requires_owned_purchase_and_enforces_cooldown(self) -> None:
        pid = self.create("Research")
        self.assertFalse(asyncio.run(self.store.record_download(7, pid, "draft", 3)))
        self.purchase(pid)
        self.assertFalse(asyncio.run(self.store.record_download(8, pid, "other-owner", 3)))
        with patch.object(posters.random, "randint", return_value=2) as choose:
            self.assertTrue(asyncio.run(self.store.record_download(7, pid, "first", 3)))
        choose.assert_called_once_with(1, 3)
        with self.assertRaises(posters.DownloadCooldown):
            asyncio.run(self.store.record_download(7, pid, "blocked", 3))
        created, retry_at = self.connection.execute(
            "SELECT created, next_download_at FROM download WHERE pid = %s", (pid,),
        ).fetchone()
        self.assertEqual((retry_at - created).total_seconds(), 120)
        other = self.create("Other")
        self.purchase(other)
        self.assertTrue(asyncio.run(self.store.record_download(7, other, "other-poster", 1)))
        self.connection.execute(
            "UPDATE download SET next_download_at = now() - interval '1 second' WHERE pid = %s", (pid,),
        )
        self.assertTrue(asyncio.run(self.store.record_download(7, pid, "second", 1)))
        rows = self.connection.execute(
            "SELECT hash FROM download WHERE pid = %s ORDER BY did", (pid,),
        ).fetchall()
        self.assertEqual(rows, [("first",), ("second",)])

    def test_unprint_restores_draft_preserving_other_purchases_and_downloads(self) -> None:
        pid = self.create("Research")
        other = self.create("Other")
        self.purchase(pid)
        self.purchase(other)
        self.assertTrue(asyncio.run(self.store.record_download(7, pid, "first", 1)))
        self.assertTrue(asyncio.run(self.store.get(7, pid)).purchased)
        self.assertFalse(asyncio.run(self.store.unprint(8, pid)))
        self.assertTrue(asyncio.run(self.store.unprint(7, pid)))
        self.assertFalse(asyncio.run(self.store.get(7, pid)).purchased)
        self.assertTrue(asyncio.run(self.store.get(7, other)).purchased)
        self.assertEqual(self.connection.execute(
            "SELECT hash FROM download WHERE pid = %s", (pid,),
        ).fetchall(), [("first",)])
        self.assertFalse(asyncio.run(self.store.unprint(7, pid)))

    def test_concurrent_downloads_allow_only_one_success(self) -> None:
        pid = self.create("Research")
        self.purchase(pid)

        async def run():
            return await asyncio.gather(
                *(self.store.record_download(7, pid, str(i), 1) for i in range(5)),
                return_exceptions=True,
            )

        results = asyncio.run(run())
        self.assertEqual(sum(result is True for result in results), 1)
        self.assertEqual(sum(isinstance(result, posters.DownloadCooldown) for result in results), 4)
        self.assertEqual(self.connection.execute(
            "SELECT count(*) FROM download WHERE pid = %s", (pid,),
        ).fetchone()[0], 1)

    def test_download_cooldown_migration_preserves_existing_records(self) -> None:
        pid = self.create("Research")
        self.purchase(pid)
        self.connection.execute("ALTER TABLE download DROP COLUMN next_download_at")
        self.connection.execute(
            "INSERT INTO download (pid, uid, hash, created) VALUES (%s, 7, 'legacy', now())", (pid,),
        )
        migration = (ROOT / "schema/download-cooldown.sql").read_text()
        self.connection.execute(migration)
        self.connection.execute(migration)
        self.assertIsNone(asyncio.run(self.store.download_retry_at(pid)))
        self.assertTrue(asyncio.run(self.store.record_download(7, pid, "new", 1)))

    def test_downloads_cleanup_removes_only_the_counter_and_is_repeatable(self) -> None:
        pid = self.create("Research")
        self.purchase(pid)
        self.assertTrue(asyncio.run(self.store.record_download(7, pid, "saved", 1)))
        self.connection.execute("ALTER TABLE poster ADD COLUMN downloads INTEGER NOT NULL DEFAULT 0")
        migration = (ROOT / "schema/poster-downloads-cleanup.sql").read_text()
        self.connection.execute(migration)
        self.connection.execute(migration)
        columns = self.connection.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = %s AND table_name = 'poster' AND column_name = 'downloads'",
            (self.schema,),
        ).fetchall()
        self.assertEqual(columns, [])
        self.assertEqual(self.connection.execute(
            "SELECT hash FROM download WHERE pid = %s", (pid,),
        ).fetchall(), [("saved",)])

    def test_creating_another_draft_preserves_existing_theme_and_fonts(self) -> None:
        pid = asyncio.run(self.store.create(7))
        original = self.connection.execute(
            "SELECT theme, fonts FROM poster WHERE pid = %s", (pid,),
        ).fetchone()
        other = asyncio.run(self.store.create(7))
        self.assertNotEqual(other, pid)
        self.assertEqual(self.connection.execute(
            "SELECT theme, fonts FROM poster WHERE pid = %s", (pid,),
        ).fetchone(), original)

    def test_theme_configuration_persists_with_palette_and_independent_settings(self) -> None:
        pid = self.create("Research")
        settings = posters.ThemeSettings(
            corners="slightly-rounded",
            colored_poster_header=True,
            colored_section_headers=False,
        )
        self.assertTrue(asyncio.run(self.store.set_theme(7, pid, "purple", settings)))
        poster = asyncio.run(self.store.get(7, pid))
        self.assertEqual(poster.theme, "purple")
        self.assertEqual(poster.theme_settings, settings.model_dump())
        self.assertEqual(
            posters.theme_classes(poster.theme, poster.theme_settings),
            "purple corners-slightly-rounded colored-poster-header",
        )
        self.purchase(pid)
        self.assertFalse(asyncio.run(self.store.set_theme(7, pid, "red", settings)))

    def test_concurrent_creation_allows_multiple_drafts_and_purchases(self) -> None:
        async def concurrent():
            return await asyncio.gather(*(self.store.create(7) for _ in range(6)))
        results = asyncio.run(concurrent())
        self.assertEqual(len(set(results)), 6)
        self.purchase(results[0])
        self.purchase(results[1])
        new_pid = asyncio.run(self.store.create(7))
        rows = asyncio.run(self.store.list(7))
        self.assertEqual({row.pid for row in rows}, set(results) | {new_pid})
        self.assertEqual(sum(row.purchased for row in rows), 2)

    def test_unpurchased_ids_are_owner_scoped_and_exclude_purchases(self) -> None:
        first = self.create("First")
        second = self.create("Second")
        self.create("Third")
        self.create("Someone else's", uid=8)
        self.assertEqual(asyncio.run(self.store.unpurchased_ids(7)), [first, second])
        self.purchase(first)
        remaining = asyncio.run(self.store.unpurchased_ids(7))
        self.assertEqual(len(remaining), 2)
        self.assertEqual(remaining[0], second)
        self.assertNotIn(first, remaining)
        self.assertEqual(len(asyncio.run(self.store.unpurchased_ids(8))), 1)

    def test_basic_draft_has_null_nullable_content_and_owner_scoped_check(self) -> None:
        self.assertIsNone(asyncio.run(self.store.unpurchased(7)))
        pid = asyncio.run(self.store.create(7))
        self.assertEqual(asyncio.run(self.store.unpurchased(7)), pid)
        self.assertIsNone(asyncio.run(self.store.unpurchased(8)))
        row = self.connection.execute(
            "SELECT cid, logo, logotype, width, height, description, moreinfo, moreinfopng, "
            "template, theme, fonts, updated, embedding FROM poster WHERE pid = %s", (pid,),
        ).fetchone()
        self.assertEqual(row[:8], (None,) * 8)
        self.assertIsNone(row[8])
        self.assertIn(row[9], posters.installed_themes())
        self.assertIn(row[10], posters.installed_fonts())
        self.assertEqual(row[11:], (None, None))
        poster = asyncio.run(self.store.get(7, pid))
        self.assertEqual(poster.name, "Untitled poster")
        self.assertIsNone(poster.width)
        self.assertIsNone(poster.height)
        self.assertEqual((poster.theme, poster.fonts), (row[9], row[10]))
        self.purchase(pid)
        self.assertIsNone(asyncio.run(self.store.unpurchased(7)))

    def test_list_owner_scope_sort_and_purchase_state(self) -> None:
        z = self.create("Zoology")
        a = self.create("Astronomy")
        self.create("Private", uid=8)
        self.purchase(z)
        rows = asyncio.run(self.store.list(7))
        self.assertEqual([row.pid for row in rows], [a, z])
        self.assertTrue(rows[1].purchased)
        rows = asyncio.run(self.store.list(7, direction="desc"))
        self.assertEqual([row.pid for row in rows], [z, a])
        self.assertIsNone(asyncio.run(self.store.get(8, a)))

    def test_resumption_is_nullable_persistent_and_owner_scoped(self) -> None:
        pid = self.create("Research")
        self.assertIsNone(asyncio.run(self.store.get(7, pid)).resumption)
        url = f"/layout/edit?pid={pid}&title=O%27Brien&tag=one&tag=two&blank="
        self.assertFalse(asyncio.run(self.store.set_resumption(8, pid, "/wrong")))
        self.assertIsNone(asyncio.run(self.store.get(7, pid)).resumption)
        self.assertTrue(asyncio.run(self.store.set_resumption(7, pid, url)))
        self.assertEqual(asyncio.run(self.store.get(7, pid)).resumption, url)
        self.assertEqual(asyncio.run(self.store.list(7))[0].resumption, url)
        self.assertFalse(asyncio.run(self.store.set_resumption(8, pid, None)))
        self.assertEqual(asyncio.run(self.store.get(7, pid)).resumption, url)
        self.assertTrue(asyncio.run(self.store.set_resumption(7, pid, None)))
        self.assertIsNone(asyncio.run(self.store.get(7, pid)).resumption)
        self.assertFalse(asyncio.run(self.store.set_resumption(7, pid + 1000, url)))

    def test_account_resumption_can_preserve_or_clear_persisted_url(self) -> None:
        from routers import account

        pid = self.create("Research")
        page = f"/layout/edit?pid={pid}&tag=one&tag=two"
        asyncio.run(self.store.set_resumption(7, pid, page))
        request = Request({
            "type": "http", "scheme": "https", "server": ("example.com", 443),
            "path": "/account/signin", "headers": [], "query_string": b"",
            "session": {"poster_id": pid},
        })
        request.state.user_id = 7
        with patch.object(posters, "store", return_value=self.store):
            self.assertEqual(asyncio.run(account.resumption_page(request)), page)
            self.assertEqual(asyncio.run(self.store.get(7, pid)).resumption, page)
            import common

            asyncio.run(common.resume(request, page))
            marked = page + "&xyzzy=arpa"
            self.assertEqual(asyncio.run(self.store.get(7, pid)).resumption, marked)
            self.assertEqual(asyncio.run(account.resumption_page(request)), marked)
            self.assertIsNone(asyncio.run(self.store.get(7, pid)).resumption)
            self.assertEqual(asyncio.run(account.resumption_page(request)), "/layout/edit")

    def test_save_section_persists_content_and_rejects_foreign_or_purchased_posters(self) -> None:
        pid = self.create("Research")
        self.assertTrue(asyncio.run(self.store.save_section(7, pid, "results", "<p>Quasar evidence</p>")))
        sections, _ = asyncio.run(self.store.content(7, pid))
        self.assertIn(("results", "<p>Quasar evidence</p>"), sections)
        self.assertEqual(asyncio.run(self.store.list(7, "quasar"))[0].pid, pid)
        self.assertFalse(asyncio.run(self.store.save_section(8, pid, "results", "Private")))
        self.purchase(pid)
        self.assertFalse(asyncio.run(self.store.save_section(7, pid, "results", "Purchased")))
        sections, _ = asyncio.run(self.store.content(7, pid))
        self.assertIn(("results", "<p>Quasar evidence</p>"), sections)

    def test_section_original_captures_first_content_and_survives_edits(self) -> None:
        pid = self.create("Research")
        self.assertTrue(asyncio.run(self.store.save_section_alias(7, pid, "results", "Findings")))
        self.assertTrue(asyncio.run(self.store.save_section(7, pid, "results", " \n\t")))
        row = self.connection.execute(
            "SELECT original FROM section WHERE pid = %s AND which = 'results'", (pid,),
        ).fetchone()
        self.assertEqual(row, (None,))
        first = "<p>Original evidence</p>"
        self.assertTrue(asyncio.run(self.store.save_section(7, pid, "results", first)))
        self.assertTrue(asyncio.run(self.store.save_section(7, pid, "results", "Revised")))
        self.connection.execute(
            "UPDATE section SET content = 'Auto-fit', original = 'Changed' "
            "WHERE pid = %s AND which = 'results'", (pid,),
        )
        self.assertEqual(self.connection.execute(
            "SELECT content, original FROM section WHERE pid = %s AND which = 'results'", (pid,),
        ).fetchone(), ("Auto-fit", first))

    def test_qrcode_migration_preserves_and_saves_existing_sections(self) -> None:
        pid = self.create("Research")
        self.connection.execute("ALTER TYPE section_which RENAME VALUE 'qrcode' TO 'future plans'")
        try:
            self.connection.execute(
                "INSERT INTO section (pid, which, content, updated) VALUES (%s, 'future plans', %s, now())",
                (pid, "https://example.test/old"),
            )
            self.connection.execute((ROOT / "schema/section-qrcode.sql").read_text())
        finally:
            labels = self.connection.execute(
                "SELECT enumlabel FROM pg_enum WHERE enumtypid = 'section_which'::regtype"
            ).fetchall()
            if ("future plans",) in labels:
                self.connection.execute("ALTER TYPE section_which RENAME VALUE 'future plans' TO 'qrcode'")

        self.assertIn(("qrcode", "https://example.test/old"), asyncio.run(self.store.content(7, pid))[0])
        self.assertTrue(asyncio.run(self.store.save_section(7, pid, "qrcode", "https://example.test/new")))
        self.assertIn(("qrcode", "https://example.test/new"), asyncio.run(self.store.content(7, pid))[0])

    def test_section_alias_persists_without_changing_content(self) -> None:
        pid = self.create("Research")
        self.assertTrue(asyncio.run(self.store.save_section_alias(7, pid, "results", "Findings")))
        self.assertEqual(asyncio.run(self.store.section_aliases(7, pid)), {"results": "Findings"})
        self.assertEqual(asyncio.run(self.store.section_aliases(8, pid)), {})
        self.assertTrue(asyncio.run(self.store.save_section(7, pid, "results", "<p>Evidence</p>")))
        self.assertTrue(asyncio.run(self.store.save_section_alias(7, pid, "results", "Outcomes")))
        self.assertIn(("results", "<p>Evidence</p>"), asyncio.run(self.store.content(7, pid))[0])
        self.assertFalse(asyncio.run(self.store.save_section_alias(8, pid, "results", "Private")))
        self.purchase(pid)
        self.assertFalse(asyncio.run(self.store.save_section_alias(7, pid, "results", "Purchased")))
        self.assertEqual(asyncio.run(self.store.section_aliases(7, pid)), {"results": "Outcomes"})

    def test_review_resumption_migration_repoints_only_the_removed_page(self) -> None:
        migration = (ROOT / "schema/review-resumption-cleanup.sql").read_text()
        for saved, expected in (
            ("https://presto.test/content/review?from=template&xyzzy=arpa",
             "https://presto.test/content/evaluate?from=template&xyzzy=arpa"),
            ("/content/review", "/content/evaluate"),
            ("https://presto.test/content/reviews", "https://presto.test/content/reviews"),
            ("https://presto.test/layout/edit?next=/content/review", "https://presto.test/layout/edit?next=/content/review"),
            (None, None),
        ):
            with self.subTest(saved=saved):
                pid = self.create("Research")
                asyncio.run(self.store.set_resumption(7, pid, saved))
                self.connection.execute(migration)
                self.assertEqual(asyncio.run(self.store.get(7, pid)).resumption, expected)

    def test_fts_tracks_description_sections_authors_and_keyterms(self) -> None:
        pid = self.create("Ocean science")
        private = self.create("Ocean science", uid=8)
        self.assertEqual([p.pid for p in asyncio.run(self.store.list(7, "ocean"))], [pid])
        self.connection.execute(
            "INSERT INTO section (pid, which, content, updated) VALUES (%s, 'title', 'Coral reefs', now())", (pid,)
        )
        self.assertEqual(asyncio.run(self.store.list(7, "coral"))[0].name, "Coral reefs")
        self.connection.execute("UPDATE section SET content = 'Volcanoes' WHERE pid = %s", (pid,))
        self.assertEqual(asyncio.run(self.store.list(7, "coral")), [])
        self.connection.execute("INSERT INTO authors (pid, name) VALUES (%s, 'Lovelace')", (pid,))
        self.assertEqual(asyncio.run(self.store.list(7, "Lovelace"))[0].pid, pid)
        self.connection.execute("INSERT INTO keyterm (pid, text) VALUES (%s, 'Geology')", (pid,))
        self.assertEqual(asyncio.run(self.store.list(7, "geology"))[0].pid, pid)
        self.connection.execute("DELETE FROM keyterm WHERE pid = %s", (pid,))
        self.assertEqual(asyncio.run(self.store.list(7, "geology")), [])
        self.assertIsNotNone(private)

    def test_vector_only_and_hybrid_search_are_owner_scoped(self) -> None:
        one = [1.0] + [0.0] * 1535
        other = [0.0, 1.0] + [0.0] * 1534
        exact = self.create("Coral")
        semantic = self.create("Marine ecosystems")
        private = self.create("Coral", uid=8)
        for pid, vector in ((exact, one), (semantic, other), (private, one)):
            self.connection.execute("UPDATE poster SET embedding = %s::vector WHERE pid = %s", (str(vector), pid))
        rows = asyncio.run(self.store.list(7, "coral", one, "relevance", "desc"))
        self.assertEqual([row.pid for row in rows], [exact, semantic])
        rows = asyncio.run(self.store.list(7, "no-keyword-match", other, "relevance", "desc"))
        self.assertEqual([row.pid for row in rows], [semantic, exact])

    def test_initialize_is_idempotent_and_never_modifies_purchased_or_foreign_posters(self) -> None:
        pid = self.create("Draft")
        asyncio.run(self.store.initialize(8, pid, "central", "basic"))
        self.assertIsNone(asyncio.run(self.store.get(7, pid)).template)
        asyncio.run(self.store.initialize(7, pid, "vertical", "basic"))
        asyncio.run(self.store.initialize(7, pid, "central", "other"))
        self.assertEqual(asyncio.run(self.store.get(7, pid)).template, "vertical")
        self.purchase(pid)
        asyncio.run(self.store.initialize(7, pid, "arena", "other"))
        self.assertEqual(asyncio.run(self.store.get(7, pid)).theme, "basic")

    def test_conference_sort_uses_earliest_show_date_and_keeps_unset_dates_last(self) -> None:
        early = self.create("Early")
        late = self.create("Late")
        unset = self.create("No conference")
        for name, date, pid in (
            ("First", "2026-01-01", early),
            ("Later", "2026-10-01", early),
            ("Second", "2026-06-01", late),
        ):
            cid = self.connection.execute(
                "INSERT INTO conference (name, description, starts, ends, location, "
                "administrator, password, notify, created, updated, hideafter) "
                "VALUES (%s, '', %s, %s, '', '', '', 'never', now(), now(), 0) RETURNING cid",
                (name, date, date),
            ).fetchone()[0]
            self.connection.execute(
                "INSERT INTO show (cid, pid, searchable) VALUES (%s, %s, 0)", (cid, pid)
            )
        ascending = asyncio.run(self.store.list(7, sort="conference_date"))
        descending = asyncio.run(self.store.list(7, sort="conference_date", direction="desc"))
        self.assertEqual([row.pid for row in ascending], [early, late, unset])
        self.assertEqual([row.pid for row in descending], [late, early, unset])

    def test_list_reads_assigned_conference_from_poster(self) -> None:
        pid = self.create("Assigned")
        cid = self.connection.execute(
            "INSERT INTO conference (name, description, starts, ends, location, "
            "administrator, password, notify, created, updated, hideafter) "
            "VALUES ('Assigned Meeting', '', '2028-01-02', '2028-01-03', '', '', '', 'never', now(), now(), 0) RETURNING cid"
        ).fetchone()[0]
        self.connection.execute("UPDATE poster SET cid = %s WHERE pid = %s", (cid, pid))
        poster = asyncio.run(self.store.list(7))[0]
        self.assertEqual((poster.cid, poster.conference_name), (cid, "Assigned Meeting"))
        self.assertEqual(poster.conference_date.date().isoformat(), "2028-01-02")

    def test_delete_checks_owner_and_cascades_dependents_including_memory(self) -> None:
        pid = self.create("Delete me")
        self.purchase(pid)
        self.connection.execute('CREATE TABLE IF NOT EXISTS poster_memory (pid integer REFERENCES poster(pid), key text, value jsonb)')
        self.connection.execute("INSERT INTO poster_memory VALUES (%s, 'test', '{}')", (pid,))
        self.assertFalse(asyncio.run(self.store.delete(8, pid)))
        self.assertIsNotNone(asyncio.run(self.store.get(7, pid)))
        self.assertTrue(asyncio.run(self.store.delete(7, pid)))
        self.assertIsNone(asyncio.run(self.store.get(7, pid)))
        self.assertEqual(self.connection.execute("SELECT count(*) FROM purchase WHERE pid = %s", (pid,)).fetchone()[0], 0)
        self.assertEqual(self.connection.execute("SELECT count(*) FROM poster_memory WHERE pid = %s", (pid,)).fetchone()[0], 0)

    def test_search_vector_can_be_rebuilt(self) -> None:
        pid = self.create("Backfill")
        self.connection.execute("UPDATE poster SET search_vector = NULL WHERE pid = %s", (pid,))
        self.connection.execute(
            "UPDATE poster SET search_vector = poster_search_vector(pid) WHERE pid = %s", (pid,),
        )
        self.assertEqual(asyncio.run(self.store.list(7, "backfill"))[0].pid, pid)


if __name__ == "__main__":
    unittest.main()
