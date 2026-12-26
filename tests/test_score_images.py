import contextlib
import io
import tempfile
import unittest
from pathlib import Path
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

    def test_standalone_svg_is_unsupported(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "figure.SVG"
            path.write_bytes(b"<svg/>")
            stderr = io.StringIO()
            with (
                patch("sys.argv", ["score_images.py", str(path)]),
                contextlib.redirect_stderr(stderr),
                self.assertRaises(SystemExit) as exit_error,
            ):
                score_images.main()

        self.assertEqual(exit_error.exception.code, 1)
        self.assertIn("This document type is not supported.", stderr.getvalue())

    def test_document_svg_uses_extracted_raster(self) -> None:
        asset = score_images.processing.Asset(
            "figure.svg", b"<svg/>", "image/svg+xml", "svg", description_image=b"raster",
        )
        with (
            patch("score_images.processing.extract",
                  return_value=score_images.processing.Processed(assets=[asset])),
            patch("score_images.score", return_value={"suitable": True}) as score,
            patch.object(Path, "read_bytes", return_value=b"document"),
        ):
            result = score_images.from_document(Path("paper.pdf"), None)

        score.assert_called_once_with("figure.svg", b"<svg/>", "image/svg+xml", b"raster", None, None)
        self.assertEqual(result, [{"suitable": True, "kind": "svg"}])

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
                    "no_arxiv": False,
                    "timeout": 600,
                },
            )()

            score_images.main()

        description = parser_class.call_args.kwargs["description"]
        self.assertEqual(description, "Extract and score document images")


if __name__ == "__main__":
    unittest.main()
