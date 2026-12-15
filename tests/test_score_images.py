import unittest
from unittest.mock import patch

import score_images


class ScoreImagesTests(unittest.TestCase):
    def test_complexity_value_error_is_reported_instead_of_raised(self) -> None:
        with (
            patch("score_images.graphics.complexity_threshold", return_value=0.5),
            patch("score_images.graphics.legibility_threshold", return_value=0.95),
            patch(
                "score_images.processing.image_complexity_score",
                side_effect=ValueError("invalid complexity image"),
            ),
            patch(
                "score_images.processing.image_legibility_score",
                return_value=1.0,
            ),
        ):
            result = score_images.score("bad.png", b"bad", "image/png")

        self.assertEqual(result["error"], "invalid complexity image")
        self.assertFalse(result["suitable"])
        self.assertIsNone(result["complexity"])

    def test_svg_is_recognized_as_a_direct_image(self) -> None:
        self.assertIn(".svg", score_images.IMAGE_SUFFIXES)

    def test_main_handles_missing_module_docstring(self) -> None:
        with (
            patch("score_images.__doc__", None),
            patch("argparse.ArgumentParser") as parser_class,
        ):
            parser = parser_class.return_value
            parser.parse_args.return_value = type(
                "Args",
                (),
                {
                    "files": [],
                    "output": None,
                    "json": False,
                    "latex": False,
                    "formula_preset": "codeformulav2",
                    "timeout": 600,
                },
            )()

            score_images.main()

        description = parser_class.call_args.kwargs["description"]
        self.assertEqual(description, "Extract and score document images")


if __name__ == "__main__":
    unittest.main()
