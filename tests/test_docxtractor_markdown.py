import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from docling_core.types.doc import DocItemLabel, DoclingDocument, ImageRef
from PIL import Image

import docxtractor


class MarkdownExportTests(unittest.TestCase):
    def test_markdown_is_written_alongside_plain_text_with_asset_links(self):
        document = DoclingDocument(name="research")
        document.add_text(label=DocItemLabel.SECTION_HEADER, text="Research results", level=1)
        document.add_text(label=DocItemLabel.PARAGRAPH, text="Useful text.")
        document.add_picture(image=ImageRef.from_pil(Image.new("RGB", (4, 3), "red"), dpi=144))
        client = Mock()
        client.convert.return_value = SimpleNamespace(status="success", document=document, errors=[])

        with tempfile.TemporaryDirectory() as directory:
            result = docxtractor.extract_document(
                b"# Research", filename="paper.md", output_dir=directory, client=client,
            )
            output = Path(result["output_directory"])
            markdown = (output / result["markdown_file"]).read_text(encoding="utf-8")
            plain_text = (output / result["text_file"]).read_text(encoding="utf-8")
            element = result["elements"][0]
            self.assertTrue((output / element["assets"][0]).is_file())

        self.assertIn("## Research results", markdown)
        self.assertIn("Useful text.", markdown)
        self.assertIn(f"`{element['id']}` (picture): [asset 1]({element['assets'][0]})", markdown)
        self.assertEqual(plain_text, result["linked_text"])
        self.assertIn(f"[ELEMENT {element['id']} label=picture]", plain_text)


if __name__ == "__main__":
    unittest.main()
