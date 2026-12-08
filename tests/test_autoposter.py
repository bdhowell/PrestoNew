import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from playwright.async_api import async_playwright

import autoposter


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


class InsertionPointTests(unittest.IsolatedAsyncioTestCase):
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
                    "boundary_id": "B3",
                    "character_end": 30,
                },
                {
                    "paragraph_index": 2,
                    "text": "Second paragraph.",
                    "character_start": 32,
                    "sentences": [
                        {
                            "sentence_index": 1,
                            "boundary_id": "B4",
                            "text": "Second paragraph.",
                            "character_start": 32,
                            "character_end": 49,
                        }
                    ],
                    "boundary_id": "B5",
                    "character_end": 49,
                },
            ],
        )
        self.assertEqual(
            result["text_with_graphic"],
            'Intro sentence.<br class="sentence"> Next sentence.<br class="sentence">'
            '\n[[[G]]]\n<br class="paragraph">\n\nSecond paragraph.'
            '<br class="sentence"><br class="paragraph">',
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
        locator = Mock(inner_html=AsyncMock(return_value="First paragraph.\n\nSecond."))
        page = Mock(locator=Mock(return_value=locator))

        with patch.object(autoposter.openai, "AsyncOpenAI", return_value=client):
            result = await autoposter.find_insertion_point(
                page, "Results", {"description": "A bar chart"}
            )

        self.assertEqual(
            result["text_with_graphic"],
            'First paragraph.<br class="sentence"><br class="paragraph">'
            '\n[[[G]]]\n\n\nSecond.<br class="sentence"><br class="paragraph">',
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
            '\n[[[G]]]\n Next result.<br class="sentence"></p><br class="paragraph">'
            '<ol><li>One.<br class="sentence"></li><br class="list-item">'
            '<li>Two!<br class="sentence"></li><br class="list-item"></ol>'
            '<br class="list"><p>Last paragraph.<br class="sentence"></p>'
            '<br class="paragraph">',
        )
        source = json.loads(client.responses.create.await_args.kwargs["input"][0]["content"][0]["text"])
        self.assertEqual(
            {candidate["boundary_type"] for candidate in source["candidates"]},
            {"sentence", "paragraph", "list-item", "list"},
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
            result["text_with_graphic"],
            '<ul><li>One.<br class="sentence"></li><br class="list-item" data-x="1">'
            '\n[[[G]]]\n</ul><br class="list" data-x="2">',
        )

    async def test_nested_paragraph_and_list_item_have_separate_boundaries(self):
        html = '<ol><li><p><strong>A &amp; B.</strong></p></li></ol>'
        placement = {
            "image_id": "figure-1",
            "section_id": "Results",
            "placement_recommended": True,
            "preferred_boundary": "B3",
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
            '<ol><li><p><strong>A &amp; B.</strong><br class="sentence"></p>'
            '<br class="paragraph"></li><br class="list-item">\n[[[G]]]\n'
            '</ol><br class="list">',
        )
