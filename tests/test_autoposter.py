import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import autoposter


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
        locator = Mock(inner_text=AsyncMock(return_value=section_text))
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
            "Intro sentence. Next sentence.\n[[[G]]]\nSecond paragraph.",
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
        locator = Mock(inner_text=AsyncMock(return_value="One sentence."))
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
        locator = Mock(inner_text=AsyncMock(return_value="First paragraph.\n\nSecond."))
        page = Mock(locator=Mock(return_value=locator))

        with patch.object(autoposter.openai, "AsyncOpenAI", return_value=client):
            result = await autoposter.find_insertion_point(
                page, "Results", {"description": "A bar chart"}
            )

        self.assertEqual(
            result["text_with_graphic"],
            "First paragraph.\n[[[G]]]\nSecond.",
        )
