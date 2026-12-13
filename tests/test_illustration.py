import base64
import tempfile
from xml.etree import ElementTree
from pathlib import Path
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock

from illustration import (
    IllustrationSpec,
    IMAGE_COMPLEXITY,
    IMAGE_OUTPUT_FORMAT,
    choose_image_size,
    render_illustration,
)


def make_spec(**overrides):
    values = {
        "suitable": True,
        "rationale": "",
        "visual_type": "scientific_illustration",
        "subject": "Cellular mechanism",
        "central_message": "Treatment reduces proliferation",
        "elements": ["cells", "treatment arrow"],
        "relationships": ["treatment is associated with reduced proliferation"],
        "composition": "Two adjacent panels",
        "labels": ["Control", "Treatment"],
        "scientific_constraints": ["Keep observed and conceptual elements distinct"],
        "excluded_elements": ["microscopy evidence"],
    }
    values.update(overrides)
    return IllustrationSpec(**values)


class IllustrationTests(IsolatedAsyncioTestCase):
    def test_choose_image_size(self):
        self.assertEqual(choose_image_size(6, 4), "1536x1024")
        self.assertEqual(choose_image_size(4, 6), "1024x1536")
        self.assertEqual(choose_image_size(5, 5), "1024x1024")

    def test_choose_image_size_rejects_invalid_dimensions(self):
        for width, height in ((0, 1), (1, float("inf")), (-1, 1)):
            with self.subTest(width=width, height=height):
                with self.assertRaises(ValueError):
                    choose_image_size(width, height)

    async def test_render_uses_gpt_image_2_6_parameters(self):
        svg = b"<svg></svg>"
        with tempfile.TemporaryDirectory() as directory:
            style_reference = Path(directory) / "style.png"
            style_reference.write_bytes(b"style")

            client = Mock()
            client.images.edit = AsyncMock(return_value=Mock(
                data=[Mock(b64_json=base64.b64encode(svg).decode("ascii"))]
            ))
            spec = make_spec(
                image_generation_prompt="Create a restrained scientific schematic.",
            )

            result = await render_illustration(
                client,
                spec,
                style_reference,
                6,
                4,
            )

        self.assertEqual(result, svg)
        kwargs = client.images.edit.await_args.kwargs
        self.assertEqual(kwargs["model"], "gpt-image-2.6-sunburst")
        self.assertEqual(kwargs["size"], "1536x1024")
        self.assertEqual(kwargs["quality"], "high")
        self.assertEqual(kwargs["extra_body"]["complexity"], IMAGE_COMPLEXITY)
        self.assertEqual(kwargs["extra_body"]["output_format"], IMAGE_OUTPUT_FORMAT)

    async def test_render_matplotlib_charts_as_sized_svg(self):
        charts = (
            ("bar_chart", {
                "categories": ["Control", "Treatment"],
                "series": [{
                    "label": "Proliferation",
                    "values": [100, 58],
                    "uncertainty": [3, 4],
                }],
                "y_label": "Relative proliferation (%)",
            }),
            ("line_chart", {
                "x_values": [0, 1, 2],
                "series": [{"label": "Response", "values": [1, 2, 3]}],
            }),
            ("dot_plot", {
                "x_values": ["Control", "Treatment"],
                "series": [{"label": "Response", "values": [1, 2]}],
            }),
            ("dot_plot", {
                "x_values": [0.2, 0.8],
                "series": [{"label": "Response", "values": [1, 2]}],
            }),
            ("scatter_plot", {
                "series": [{
                    "label": "Measurements",
                    "x_values": [1, 2],
                    "y_values": [2, 3],
                    "x_uncertainty": [0.1, 0.1],
                    "y_uncertainty": [0.2, 0.3],
                }],
            }),
            ("histogram", {
                "bins": 2,
                "series": [{"label": "Measurements", "values": [1, 2, 3]}],
            }),
            ("box_plot", {
                "series": [
                    {"label": "Control", "values": [1, 2, 3]},
                    {"label": "Treatment", "values": [2, 3, 4]},
                ],
            }),
            ("heatmap", {
                "x_labels": ["A", "B"],
                "y_labels": ["Control", "Treatment"],
                "values": [[1, 2], [3, 4]],
            }),
        )
        client = Mock()

        for graphic_type, chart_specification in charts:
            with self.subTest(graphic_type=graphic_type):
                specification = make_spec(
                    graphic_type=graphic_type,
                    rendering_method="chart",
                    chart_specification=chart_specification,
                )
                result = await render_illustration(
                    client, specification, Path("unused.png"), 6, 4,
                )
                svg = ElementTree.fromstring(result)
                self.assertTrue(svg.tag.endswith("svg"))
                self.assertEqual(svg.attrib["width"], "432pt")
                self.assertEqual(svg.attrib["height"], "288pt")

        client.images.edit.assert_not_called()

    async def test_chart_rejects_series_that_do_not_match_categories(self):
        specification = make_spec(
            graphic_type="bar_chart",
            rendering_method="chart",
            chart_specification={
                "categories": ["Control", "Treatment"],
                "series": [{"label": "Response", "values": [1]}],
            },
        )

        with self.assertRaisesRegex(ValueError, "match the categories length"):
            await render_illustration(
                Mock(), specification, Path("unused.png"), 6, 4,
            )
