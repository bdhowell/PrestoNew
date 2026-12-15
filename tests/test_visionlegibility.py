import base64
import io
import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image

import visionlegibility


class ModelSelectionTests(unittest.TestCase):
    def test_data_url_enlarges_tiny_raster_without_changing_aspect_ratio(self):
        image = Image.new("RGB", (10, 20))

        data_url = visionlegibility._data_url(image)
        encoded = data_url.partition(",")[2]
        resized = Image.open(io.BytesIO(base64.b64decode(encoded)))

        self.assertTrue(data_url.startswith("data:image/png;base64,"))
        self.assertEqual(resized.size, (70, 140))

    def test_text_comparison_uses_text_model_independently_of_vision(self):
        cases = [
            ({"OPENAI_TEXT_MODEL": "text-model", "OPENAI_VISION_MODEL": "vision-env"}, "vision-override",
             ["vision-override", "vision-override", "text-model"]),
            ({}, None, [visionlegibility.DEFAULT_VISION_MODEL, visionlegibility.DEFAULT_VISION_MODEL,
                        visionlegibility.DEFAULT_TEXT_MODEL]),
        ]
        for environment, vision_model, expected_models in cases:
            with self.subTest(environment=environment):
                client = Mock()
                client.responses.create.side_effect = [
                    SimpleNamespace(output_text=json.dumps({"features": [
                        {"description": "Label", "importance": 2},
                    ]})),
                    SimpleNamespace(output_text=json.dumps({"observations": ["Label"]})),
                    SimpleNamespace(output_text=json.dumps({"ratings": [
                        {"feature_id": 0, "recognition": 3, "explanation": "Mostly visible"},
                    ]})),
                ]
                with patch.dict(os.environ, environment, clear=True):
                    result = visionlegibility.evaluate_legibility(
                        Image.new("RGB", (10, 10)), 1, 1, vision_model=vision_model, client=client
                    )

                calls = client.responses.create.call_args_list
                self.assertEqual([call.kwargs["model"] for call in calls], expected_models)
                self.assertEqual(
                    [item["type"] for item in calls[2].kwargs["input"][0]["content"]],
                    ["input_text", "input_text"],
                )
                self.assertEqual(result.model, expected_models[0])
                self.assertEqual(result.score, 75.0)


if __name__ == "__main__":
    unittest.main()
