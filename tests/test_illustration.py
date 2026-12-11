import base64
import tempfile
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
