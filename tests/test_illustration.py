import base64
import json
import tempfile
from xml.etree import ElementTree
from pathlib import Path
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock

from openai.lib._pydantic import to_strict_json_schema
from pydantic import ValidationError

from illustration import (
    IllustrationSpec,
    IMAGE_COMPLEXITY,
    IMAGE_OUTPUT_FORMAT,
    choose_image_size,
    generate_illustration,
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
    def test_analysis_schema_has_only_closed_required_objects(self):
        schema = to_strict_json_schema(IllustrationSpec)
        objects = []

        def check(value):
            if isinstance(value, dict):
                if value.get("type") == "object":
                    objects.append(value)
                    self.assertIs(value.get("additionalProperties"), False)
                    self.assertEqual(
                        set(value.get("required", [])),
                        set(value.get("properties", {})),
                    )
                for nested in value.values():
                    check(nested)
            elif isinstance(value, list):
                for nested in value:
                    check(nested)

        check(schema)
        self.assertGreaterEqual(len(objects), 3)

    def test_chart_models_reject_extra_fields(self):
        for chart in (
            {"unexpected": 1},
            {"series": [{"label": "Response", "unexpected": 1}]},
            {"series": [{"label": "Response", "values": [True]}]},
            {"series": [{"label": "Response", "values": ["1"]}]},
            {"bins": True},
        ):
            with self.subTest(chart=chart), self.assertRaises(ValidationError):
                make_spec(chart_specification=chart)

    def test_choose_image_size(self):
        for width, height, expected in (
            (10, 8, "960x768"),
            (10.01, 8.01, "976x784"),
            (1024 / 96, 640 / 96, "1024x640"),
            (40, 22.5, "3840x2160"),
            (30, 10, "2880x960"),
            (10, 30, "960x2880"),
        ):
            with self.subTest(width=width, height=height):
                self.assertEqual(choose_image_size(width, height), expected)

    def test_choose_image_size_scales_to_api_limits(self):
        for width, height in (
            (6, 4), (4, 6), (0.01, 0.01),
            (100, 60), (60, 100), (1e200, 1e200),
            (10, 10 / 3), (10 / 3, 10),
        ):
            with self.subTest(width=width, height=height):
                pixel_width, pixel_height = map(int, choose_image_size(width, height).split("x"))
                self.assertEqual(pixel_width % 16, 0)
                self.assertEqual(pixel_height % 16, 0)
                self.assertLessEqual(max(pixel_width, pixel_height), 3840)
                self.assertLessEqual(max(pixel_width, pixel_height), 3 * min(pixel_width, pixel_height))
                self.assertGreaterEqual(pixel_width * pixel_height, 655_360)
                self.assertLessEqual(pixel_width * pixel_height, 8_294_400)
                expected_short_edge = max(pixel_width, pixel_height) * min(width, height) / max(width, height)
                self.assertLessEqual(abs(min(pixel_width, pixel_height) - expected_short_edge), 16.000001)

    def test_choose_image_size_rejects_invalid_dimensions(self):
        for width, height in (
            (0, 1), (1, float("inf")), (-1, 1),
            (float("nan"), 1),
        ):
            with self.subTest(width=width, height=height):
                with self.assertRaises(ValueError):
                    choose_image_size(width, height)

    def test_choose_image_size_extends_short_edge_for_extreme_aspect_ratios(self):
        for width, height, expected in (
            (30, 5, "2880x960"),
            (5, 30, "960x2880"),
            (300, 5, "3840x1280"),
            (5, 300, "1280x3840"),
            (100, 10, "3840x1280"),
            (10, 100, "1280x3840"),
            (3.5, 0.35, "1408x480"),
            (0.35, 3.5, "480x1408"),
            (24.5, 1, "2352x784"),
            (1, 24.5, "784x2352"),
            (24.50001, 1, "2368x800"),
            (1, 24.50001, "800x2368"),
            (30.01, 5, "2896x976"),
            (5, 30.01, "976x2896"),
            (3.01, 1, "1408x480"),
            (1, 3.01, "480x1408"),
        ):
            with self.subTest(width=width, height=height):
                self.assertEqual(choose_image_size(width, height), expected)
                pixel_width, pixel_height = map(int, expected.split("x"))
                long_edge = max(pixel_width, pixel_height)
                short_edge = min(pixel_width, pixel_height)
                self.assertEqual(short_edge, ((long_edge + 47) // 48) * 16)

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
        self.assertEqual(kwargs["size"], "992x672")
        self.assertEqual(kwargs["quality"], "high")
        self.assertEqual(kwargs["extra_body"]["complexity"], IMAGE_COMPLEXITY)
        self.assertEqual(kwargs["extra_body"]["output_format"], IMAGE_OUTPUT_FORMAT)

    async def test_generate_passes_quality_and_size_to_api(self):
        client = Mock()
        client.responses.parse = AsyncMock(return_value=Mock(
            status="completed", output_parsed=make_spec(),
        ))
        client.images.edit = AsyncMock(return_value=Mock(
            data=[Mock(b64_json=base64.b64encode(b"<svg/>").decode("ascii"))],
        ))
        with tempfile.TemporaryDirectory() as directory:
            style_reference = Path(directory) / "style.png"
            style_reference.write_bytes(b"style")
            for quality in ("low", "medium", "high", "xhigh", "max", "auto"):
                with self.subTest(quality=quality):
                    _, result = await generate_illustration(
                        client, "source", "Results", "section", style_reference,
                        10.01, 8.01, quality=quality,
                    )
                    self.assertEqual(result, b"<svg/>")
                    self.assertEqual(client.images.edit.await_args.kwargs["quality"], quality)
                    self.assertEqual(client.images.edit.await_args.kwargs["size"], "976x784")
                    payload = json.loads(
                        client.responses.parse.await_args.kwargs["input"][1]["content"]
                    )
                    self.assertEqual(payload["generation_size"], "976x784")

    async def test_generate_rejects_invalid_quality_before_api_call(self):
        client = Mock()
        with self.assertRaisesRegex(ValueError, "Unsupported image quality"):
            await generate_illustration(
                client, "source", "Results", "section", Path("unused.png"),
                10, 8, quality="invalid",
            )
        client.responses.parse.assert_not_called()

    async def test_generate_crops_extended_background_to_original_bounds(self):
        svg = (
            b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 300 100">'
            b'<rect width="300" height="100" fill="red"/></svg>'
        )
        client = Mock()
        client.responses.parse = AsyncMock(return_value=Mock(
            status="completed", output_parsed=make_spec(),
        ))
        client.images.edit = AsyncMock(return_value=Mock(
            data=[Mock(b64_json=base64.b64encode(svg).decode("ascii"))],
        ))
        namespace = "{http://www.w3.org/2000/svg}"
        with tempfile.TemporaryDirectory() as directory:
            style_reference = Path(directory) / "style.png"
            style_reference.write_bytes(b"style")
            for width, height, size in (
                (30, 5, "2880x960"),
                (5, 30, "960x2880"),
                (3.5, 0.35, "1408x480"),
                (10, 100, "1280x3840"),
            ):
                with self.subTest(width=width, height=height):
                    _, result = await generate_illustration(
                        client, "source", "Results", "section", style_reference, width, height,
                    )
                    self.assertEqual(client.images.edit.await_args.kwargs["size"], size)
                    payload = json.loads(
                        client.responses.parse.await_args.kwargs["input"][1]["content"]
                    )
                    self.assertEqual(payload["generation_size"], size)
                    root = ElementTree.fromstring(result)
                    pixel_width, pixel_height = map(int, size.split("x"))
                    canvas_width, canvas_height = pixel_width * 0.75, pixel_height * 0.75
                    if width > height:
                        expected_width = canvas_width
                        expected_height = canvas_width * height / width
                    else:
                        expected_width = canvas_height * width / height
                        expected_height = canvas_height
                    x, y, crop_width, crop_height = map(float, root.attrib["viewBox"].split())
                    self.assertAlmostEqual(x, (canvas_width - expected_width) / 2)
                    self.assertAlmostEqual(y, (canvas_height - expected_height) / 2)
                    self.assertAlmostEqual(crop_width, expected_width)
                    self.assertAlmostEqual(crop_height, expected_height)
                    self.assertAlmostEqual(float(root.attrib["width"].removesuffix("pt")), expected_width)
                    self.assertAlmostEqual(float(root.attrib["height"].removesuffix("pt")), expected_height)
                    self.assertAlmostEqual(crop_width / crop_height, width / height)
                    background, original = list(root)
                    self.assertEqual(background.tag, namespace + "rect")
                    self.assertEqual(background.attrib["fill"], "white")
                    self.assertEqual(original.tag, namespace + "svg")
                    self.assertEqual(original.attrib["viewBox"], "0 0 300 100")
                    self.assertEqual(original.attrib["preserveAspectRatio"], "xMidYMid meet")
                    content_width = float(original.attrib["width"])
                    content_height = float(original.attrib["height"])
                    self.assertAlmostEqual(content_width / content_height, width / height)
                    if width > height:
                        self.assertGreater(float(original.attrib["y"]), 0)
                    else:
                        self.assertGreater(float(original.attrib["x"]), 0)

    async def test_invalid_svg_cannot_be_cropped(self):
        client = Mock()
        client.images.edit = AsyncMock(return_value=Mock(
            data=[Mock(b64_json=base64.b64encode(b"not svg").decode("ascii"))],
        ))
        with tempfile.TemporaryDirectory() as directory:
            style_reference = Path(directory) / "style.png"
            style_reference.write_bytes(b"style")
            with self.assertRaisesRegex(ValueError, "invalid SVG"):
                await render_illustration(client, make_spec(), style_reference, 30, 5)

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
            ("histogram", {
                "chart_type": None,
                "bins": None,
                "series": [{
                    "label": "Measurements", "values": [1, 2, 3],
                    "uncertainty": None,
                }],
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
