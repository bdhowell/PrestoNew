import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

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


class AutoposterTests(unittest.IsolatedAsyncioTestCase):
    async def test_methods_graphic_analysis_reaches_autofit(self):
        for wants_methods in (False, True):
            with self.subTest(wants_methods=wants_methods):
                page = Mock()
                page_context = MagicMock()
                page_context.__aenter__.return_value = page
                analysis = {"section_spacea": {}}
                graphic = {"description": "A diagram"}
                store = Mock(get=AsyncMock(return_value={"id": 1}))
                with (
                    patch.object(autoposter.posters, "store", return_value=store),
                    patch.object(autoposter, "_poster_page", return_value=page_context),
                    patch.object(autoposter, "analyze_layout", new_callable=AsyncMock, return_value=analysis),
                    patch.object(autoposter, "wants_graphic", side_effect=[False, wants_methods]),
                    patch.object(autoposter, "find_suitable_graphic", return_value=graphic) as find_graphic,
                    patch.object(autoposter, "find_insertion_point", new_callable=AsyncMock) as find_insertion,
                    patch.object(autoposter, "autofit", new_callable=AsyncMock) as autofit,
                ):
                    self.assertTrue(await autoposter.autoposter(1, uid=2))

                autofit.assert_awaited_once_with(1, uid=2)
                if wants_methods:
                    find_graphic.assert_called_once_with(analysis, "Methods")
                    find_insertion.assert_awaited_once_with(page, "Methods", graphic)
                else:
                    find_graphic.assert_not_called()
                    find_insertion.assert_not_awaited()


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
                    ["sentence", "sentence", "paragraph"],
                )
                self.assertEqual(autoposter.brtag(result), result)
                for part in tagged.boundary_parts.values():
                    marked = "".join(tagged.parts[:part]) + "[[[G]]]" + "".join(tagged.parts[part:])
                    self.assertIn(graphic, marked)

    def test_standalone_math_graphic_is_not_split(self):
        graphic = r'<span class="graphic-math">\[\text{e.g.}\]</span>'
        expected = graphic + '<br class="sentence"><br class="paragraph">'
        self.assertEqual(autoposter.brtag(graphic), expected)
        self.assertEqual(autoposter.brtag(expected), expected)

    def test_brtag_merges_tagged_fragments_and_is_idempotent(self):
        cases = [
            (
                "First. Second.\n\nThird.",
                'First.<br class="sentence"> Second.<br class="sentence">'
                '<br class="paragraph">\n\nThird.<br class="sentence"><br class="paragraph">',
            ),
            (
                '<p>One.</p><ol><li>Two!</li></ol>',
                '<p>One.<br class="sentence"></p><br class="paragraph">'
                '<ol><li>Two!<br class="sentence"></li><br class="list-item">'
                '</ol><br class="list">',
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
                first = tagged.paragraphs[0]
                candidate = next(c for c in tagged.candidates if c["boundary_id"] == first["boundary_id"])
                self.assertEqual(candidate["boundary_type"], "paragraph")
                parts = tagged.parts[:]
                parts.insert(tagged.boundary_parts[first["boundary_id"]], "[[[G]]]")
                self.assertIn(f'<br class="paragraph">[[[G]]]<{tag}>', "".join(parts))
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
                self.assertEqual(result.count('<br class="paragraph">'), 2)


class InsertionPointTests(unittest.IsolatedAsyncioTestCase):
    async def test_decimal_numbers_are_not_sentence_boundaries(self):
        cases = [
            (
                "<p>The measured rate was 0.05 mg/ml. The value was 3.14e-2.</p>",
                ["The measured rate was 0.05 mg/ml.", "The value was 3.14e-2."],
                '<p>The measured rate was 0.05 mg/ml.<br class="sentence">'
                '\n[[[G]]]\n The value was 3.14e-2.<br class="sentence"></p>'
                '<br class="paragraph">',
            ),
            (
                "<p>The measured rate was 0.05</p>",
                ["The measured rate was 0.05"],
                '<p>The measured rate was 0.05<br class="sentence">'
                '\n[[[G]]]\n</p><br class="paragraph">',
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
                    ["sentence"] * len(expected_sentences) + ["paragraph"],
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
            '<p>The measured rate\nwas unchanged.<br class="sentence"></p>'
            '<br class="paragraph">\n[[[G]]]\n\n'
            '<p>Next <em>result\nremained</em> stable.<br class="sentence"></p>'
            '<br class="paragraph">',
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

    async def test_breaks_are_reused_only_for_their_boundary_type(self):
        cases = [
            (
                'First.<br class="sentence">',
                "B2",
                'First.<br class="sentence"><br class="paragraph">\n[[[G]]]\n',
            ),
            (
                'First.<br class="paragraph">',
                "B1",
                'First.<br class="sentence">\n[[[G]]]\n<br class="paragraph">',
            ),
            (
                'First.<br class="sentence"><br class="paragraph" data-x="1">',
                "B2",
                'First.<br class="sentence"><br class="paragraph" data-x="1">\n[[[G]]]\n',
            ),
            (
                'First.<br>',
                "B2",
                'First.<br class="sentence"><br>\n[[[G]]]\n',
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
            '<ul><li>One.<br class="sentence"></li><br class="paragraph">'
            '<br class="list-item">\n[[[G]]]\n</ul><br class="list-item"><br class="list">',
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
