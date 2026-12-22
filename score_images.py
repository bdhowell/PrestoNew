"""Extract a document's images and print the complexity and legibility scores the app stores.

Documents go through the same Docling extraction as an upload
(source_processing.extract), and each image asset is scored with the same
functions content.py uses when it inserts the source. Settings come from .env
(DOCLING_*, IMAGE_COMPLEXITY_*, DIAGRAM_LEGIBILITY_*), so results match the app
when the environment matches. No database or web server is needed.

    bin/python score_images.py paper.pdf -o extracted/
    bin/python score_images.py figure.png other.png
    bin/python score_images.py paper.pdf --json
    bin/python score_images.py paper.pdf --latex -o extracted/

--latex turns on Docling formula enrichment (the CodeFormula model) for this
run only, so each formula also gets LaTeX: printed after the table, included as
"latex" in JSON, and saved beside its image as .tex with -o. Picture
descriptions and chart extraction still follow DOCLING_ENABLE_ENRICHMENT.
It uses Docling's codeformulav2 preset by default (the model `docling-tools
models download code_formula` installs); pick another with --formula-preset.
Formula enrichment is slow on CPU; raise --timeout for long documents.

For arXiv papers (recognized by filename or the arXiv stamp on page 1), formulas
get the exact LaTeX of the paper's source instead, with or without --latex
("source": "arxiv" in JSON). --no-arxiv turns that off, e.g. to compare it with
--latex.
"""

import argparse
import json
import mimetypes
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent / ".env")

import graphics  # (loaded after .env so thresholds see its settings)
import source_processing as processing

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff"}


def score(name: str, data: bytes, mimetype: str, raster: bytes | None = None,
          physical_width_mm: float | None = None, dpi: float | None = None) -> dict:
    result: dict = {"file": name, "mimetype": mimetype, "complexity": None, "legibility": None}
    try:
        complexity = graphics.complexity_threshold()
        legibility = graphics.legibility_threshold()
    except ValueError as error:
        result["error"] = str(error)
        result["suitable"] = False
        result["reasons"] = []
        return result
    # As in content.py: complexity is skipped for SVG; SVG legibility uses its raster crop.
    if mimetype != "image/svg+xml":
        try:
            result["complexity"] = processing.image_complexity_score(
                data, physical_width_mm=physical_width_mm, dpi=dpi,
            )
        except ValueError as error:
            result["error"] = str(error)
    try:
        result["legibility"] = processing.image_legibility_score(data, mimetype, raster_data=raster,
                                                             physical_width_mm=physical_width_mm, dpi=dpi)
    except ValueError as error:
        result["error"] = str(error)
    reasons = []
    if result["complexity"] is not None and result["complexity"] > complexity:
        reasons.append(f"complexity above {complexity:.1%}")
    if result["legibility"] is not None and result["legibility"] < legibility:
        reasons.append(f"legibility below {legibility:.1%}")
    result["suitable"] = not reasons and "error" not in result
    result["reasons"] = reasons
    return result


def from_document(path: Path, output: Path | None, latex: bool = False,
                  formula_preset: str | None = None, timeout: float = 600) -> list[dict]:
    processed = processing.extract(path.name, path.read_bytes(), enrich_formulas=True if latex else None,
                                   formula_preset=formula_preset, timeout=timeout)
    for warning in processed.warnings:
        print(f"warning: {warning}", file=sys.stderr)
    if output:
        output.mkdir(parents=True, exist_ok=True)
    results = []
    for asset in processed.assets:
        # Without enrichment or arXiv source, a formula's text is not LaTeX.
        formula = (latex or asset.exact_latex) and asset.kind == "math expression" and asset.text
        if not asset.mimetype.startswith("image/"):
            if formula:  # A formula with LaTeX but no crop image.
                if output:
                    (output / asset.filename).write_bytes(asset.data)
                results.append({"file": asset.filename, "kind": asset.kind, "latex": asset.text,
                                "source": "arxiv" if asset.exact_latex else "docling"})
            continue
        if output:
            if formula:
                (output / (Path(asset.filename).stem + ".tex")).write_text(asset.text + "\n")
            (output / asset.filename).write_bytes(asset.data)
            if asset.description_image:
                (output / (Path(asset.filename).stem + ".raster.png")).write_bytes(asset.description_image)
        result = score(asset.filename, asset.data, asset.mimetype, asset.description_image,
                       asset.physical_width_mm, asset.dpi)
        result["kind"] = asset.kind
        if formula:
            result["latex"] = asset.text
            result["source"] = "arxiv" if asset.exact_latex else "docling"
        results.append(result)
    return results


def percent(value: float | None) -> str:
    return "-" if value is None else f"{value:.1%}"


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__.split("\n")[0] if __doc__ else "Extract and score document images",
    )
    parser.add_argument("files", nargs="+", type=Path, help="documents (PDF, DOCX, ...) or images")
    parser.add_argument("-o", "--output", type=Path, help="directory to save extracted images")
    parser.add_argument("--json", action="store_true", help="print JSON instead of a table")
    parser.add_argument("--latex", action="store_true",
                        help="recognize formulas as LaTeX with Docling formula enrichment (slow)")
    parser.add_argument("--formula-preset", default="codeformulav2",
                        help="Docling formula model preset for --latex (default codeformulav2; "
                             "granite_docling needs ibm-granite/granite-docling-258M)")
    parser.add_argument("--no-arxiv", action="store_true",
                        help="don't use the LaTeX source of arXiv papers for their formulas")
    parser.add_argument("--timeout", type=float, default=600,
                        help="seconds to wait for each document conversion (default 600)")
    args = parser.parse_args()
    if args.no_arxiv:
        os.environ["ARXIV_LATEX"] = "false"

    results = []
    for path in args.files:
        if path.suffix.lower() in IMAGE_SUFFIXES:
            try:
                data = path.read_bytes()
            except OSError as error:
                parser.exit(1, f"{path}: {error}\n")
            mimetype = mimetypes.guess_type(path.name)[0] or "image/png"
            results.append(score(path.name, data, mimetype))
        else:
            try:
                results.extend(from_document(path, args.output, args.latex, args.formula_preset, args.timeout))
            except (processing.ProcessingError, ValueError) as error:
                parser.exit(1, f"{path}: {error}\n")

    if args.json:
        print(json.dumps(results, indent=2))
        return
    scored = [r for r in results if "suitable" in r]
    width = max([len(r["file"]) for r in scored] + [4])
    print(f"{'file':<{width}}  {'complexity':>10}  {'legibility':>10}  verdict")
    for r in scored:
        verdict = "ok" if r["suitable"] else "; ".join(r["reasons"]) or r.get("error", "")
        print(f"{r['file']:<{width}}  {percent(r['complexity']):>10}  {percent(r['legibility']):>10}  {verdict}")
    formulas = [r for r in results if r.get("latex")]
    if formulas:
        print("\nLaTeX")
        for r in formulas:
            origin = " (arXiv source)" if r.get("source") == "arxiv" else ""
            print(f"{r['file']}{origin}:\n    {r['latex']}")
    elif args.latex:
        print("\nNo formula LaTeX was recognized.")


if __name__ == "__main__":
    main()
