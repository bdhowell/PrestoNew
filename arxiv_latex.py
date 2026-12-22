"""Exact LaTeX for the display equations of arXiv papers.

arXiv publishes each paper's LaTeX source at https://arxiv.org/e-print/<id>. When
an uploaded PDF is an arXiv paper, `formula_latex` downloads that source, pulls
out the display equations (expanding the paper's own macros so each one renders
on its own), and matches them to the formula regions Docling found by comparing
the glyphs printed inside each region with a plain-text reading of the LaTeX.

Everything here is best effort: any failure (no arXiv ID, no network, source
withheld, nothing matches) returns no LaTeX, and callers keep their usual
behaviour. Set ARXIV_LATEX=false to turn it off.
"""

import gzip
import io
import logging
import os
import posixpath
import re
import tarfile
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path

import httpx
from pylatexenc.latex2text import LatexNodes2Text

logger = logging.getLogger(__name__)

E_PRINT_URL = "https://arxiv.org/e-print/{}"
# A generic client name: arXiv asks automated clients to identify themselves,
# but nothing about the user or deployment belongs in the request.
USER_AGENT = "presto-arxiv-source/1.0"
FETCH_TIMEOUT = 20.0
MAX_DOWNLOAD_BYTES = 50 * 1024 * 1024
MAX_UNPACKED_BYTES = 100 * 1024 * 1024
MAX_MEMBERS = 5000
# The same MathJax build the poster pages load (layout.py).
MATHJAX_URL = "https://cdn.jsdelivr.net/npm/mathjax@3.2.2/es5/tex-chtml.js"

# New-style IDs (0704.0001 onward) and old-style ones (hep-th/9901001).
NEW_ID = r"\d{4}\.\d{4,5}(?:v\d+)?"
OLD_ID = r"[a-z][a-z\-]*(?:\.[A-Z]{2})?/\d{7}(?:v\d+)?"
FILENAME_ID = re.compile(rf"^({NEW_ID})$")
STAMP_ID = re.compile(rf"\barXiv:\s*({NEW_ID}|{OLD_ID})")

MATCH_THRESHOLD = 0.6
SHORT_MATCH_THRESHOLD = 0.9
SHORT_GLYPHS = 8
MIN_GLYPHS = 3
# An equation contained in a region scores up to CONTAINED_WEIGHT, if it has at least
# CONTAINED_GLYPHS glyphs and they make up CONTAINED_SHARE of the region's.
CONTAINED_GLYPHS = 8
CONTAINED_SHARE = 0.3
CONTAINED_WEIGHT = 0.85
ORDER_WEIGHT = 0.15

DISPLAY_ENVIRONMENTS = {
    "equation", "equation*", "displaymath", "align", "align*", "flalign", "flalign*",
    "alignat", "alignat*", "gather", "gather*", "multline", "multline*", "eqnarray", "eqnarray*",
}
# Top-level environments become their inner (in-display) counterparts for MathJax.
INNER_ENVIRONMENT = {
    "align": "aligned", "flalign": "aligned", "alignat": "alignedat",
    "gather": "gathered", "multline": "gathered",
}


@dataclass
class Equation:
    """One display equation: `latex` renders it whole, `rows` line by line."""
    latex: str
    rows: list[str]
    environment: str
    label: str | None = None


def enabled() -> bool:
    return os.environ.get("ARXIV_LATEX", "true").strip().lower() not in ("0", "false", "no", "off")


# ---------------------------------------------------------------------------
# Finding the paper
# ---------------------------------------------------------------------------

def arxiv_id(filename: str, pdf: bytes) -> str | None:
    """The arXiv ID from an arXiv download's filename or its first-page stamp."""
    match = FILENAME_ID.match(Path(filename).stem)
    if match:
        return match.group(1)
    try:
        import pypdfium2 as pdfium
        document = pdfium.PdfDocument(pdf)
        try:
            if len(document) == 0:
                return None
            text = document[0].get_textpage().get_text_range()
        finally:
            document.close()
    except Exception:  # noqa: BLE001 - unreadable PDFs simply are not arXiv papers here
        return None
    match = STAMP_ID.search(text)
    return match.group(1) if match else None


def fetch_source(identifier: str) -> bytes | None:
    """The e-print download for `identifier`, or None if unavailable."""
    url = E_PRINT_URL.format(identifier)
    try:
        with httpx.stream("GET", url, headers={"User-Agent": USER_AGENT},
                          follow_redirects=True, timeout=FETCH_TIMEOUT) as response:
            if response.status_code != 200:
                logger.info("arXiv source for %s unavailable (HTTP %s)", identifier, response.status_code)
                return None
            data = bytearray()
            for chunk in response.iter_bytes():
                data.extend(chunk)
                if len(data) > MAX_DOWNLOAD_BYTES:
                    logger.info("arXiv source for %s is too large", identifier)
                    return None
            return bytes(data)
    except httpx.HTTPError as error:
        logger.info("Could not download arXiv source for %s: %s", identifier, error)
        return None


def source_files(download: bytes) -> dict[str, str]:
    """TeX and style files from an e-print download, keyed by normalized path.

    A download is a gzipped tar, a single gzipped .tex file, or (when the
    authors withheld their source) a PDF, which yields nothing. Files are read
    in memory only and never written to disk.
    """
    data = download
    if data[:2] == b"\x1f\x8b":
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
                data = stream.read(MAX_UNPACKED_BYTES + 1)
        except (OSError, EOFError):
            return {}
        if len(data) > MAX_UNPACKED_BYTES:
            return {}
    try:
        archive = tarfile.open(fileobj=io.BytesIO(data), mode="r:")
    except tarfile.TarError:
        text = _decode(data)
        return {"main.tex": text} if re.search(r"\\(documentclass|begin\{document\})", text) else {}
    files: dict[str, str] = {}
    with archive:
        try:
            members = archive.getmembers()
        except tarfile.TarError:
            return {}
        for member in members[:MAX_MEMBERS]:
            name = posixpath.normpath(member.name.lstrip("/"))
            if (not member.isfile() or name.startswith("..")
                    or Path(name).suffix.lower() not in (".tex", ".sty")):
                continue
            extracted = archive.extractfile(member)
            if extracted is not None:
                files[name] = _decode(extracted.read())
    return files


def _decode(data: bytes) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("latin-1")


# ---------------------------------------------------------------------------
# Reading the LaTeX
# ---------------------------------------------------------------------------

def strip_comments(text: str) -> str:
    """Remove % comments, comment environments and \\iffalse blocks."""
    lines = []
    for line in text.splitlines():
        index = 0
        while True:
            index = line.find("%", index)
            if index < 0:
                break
            backslashes = len(line[:index]) - len(line[:index].rstrip("\\"))
            if backslashes % 2 == 0:
                line = line[:index]
                break
            index += 1
        lines.append(line)
    text = "\n".join(lines)
    text = re.sub(r"\\begin\{comment\}.*?\\end\{comment\}", "", text, flags=re.DOTALL)
    return re.sub(r"\\iffalse\b.*?\\fi\b", "", text, flags=re.DOTALL)


def main_file(files: dict[str, str]) -> str | None:
    candidates = [
        name for name, text in files.items()
        if name.endswith(".tex") and re.search(r"\\begin\{document\}", strip_comments(text))
    ]
    return max(candidates, key=lambda name: len(files[name])) if candidates else None


def expand_inputs(files: dict[str, str], name: str, depth: int = 0, seen: frozenset[str] = frozenset()) -> str:
    """The file's text with \\input, \\include and \\subfile replaced by their files."""
    text = strip_comments(files[name])
    if depth > 10:
        return text

    def replace(match: re.Match[str]) -> str:
        target = (match.group(1) or match.group(2) or "").strip()
        resolved = _resolve(files, name, target)
        if resolved is None or resolved == name or resolved in seen:
            return ""
        return expand_inputs(files, resolved, depth + 1, seen | {name})

    return re.sub(r"\\(?:input|include|subfile)\s*(?:\{([^}]*)\}|\s([^\s{}\\]+))", replace, text)


def _resolve(files: dict[str, str], current: str, target: str) -> str | None:
    for base in ("", posixpath.dirname(current)):
        for suffix in ("", ".tex"):
            candidate = posixpath.normpath(posixpath.join(base, target + suffix))
            if candidate in files:
                return candidate
    return None


@dataclass
class Macro:
    parameters: int
    body: str
    default: str | None = None


def _braced(text: str, start: int) -> tuple[str, int] | None:
    """The contents of the brace group opening at `start` and the index after it."""
    if start >= len(text) or text[start] != "{":
        return None
    depth = 0
    index = start
    while index < len(text):
        char = text[index]
        if char == "\\":
            index += 2
            continue
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[start + 1:index], index + 1
        index += 1
    return None


def _skip_space(text: str, index: int) -> int:
    while index < len(text) and text[index] in " \t\n":
        index += 1
    return index


def _bracketed(text: str, start: int) -> tuple[str, int] | None:
    if start >= len(text) or text[start] != "[":
        return None
    depth = 0
    index = start
    while index < len(text):
        char = text[index]
        if char == "\\":
            index += 2
            continue
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
        elif char == "]" and depth == 0:
            return text[start + 1:index], index + 1
        index += 1
    return None


def _macro_name(text: str, index: int) -> tuple[str, int] | None:
    """A control sequence name, written \\name or {\\name}, at `index`."""
    index = _skip_space(text, index)
    group = _braced(text, index)
    if group is not None:
        inner = group[0].strip()
        found = re.fullmatch(r"\\([A-Za-z]+|.)", inner)
        return (found.group(1), group[1]) if found else None
    found = re.compile(r"\\([A-Za-z]+|.)").match(text, index)
    return (found.group(1), found.end()) if found else None


def macros(text: str) -> dict[str, Macro]:
    """Macro definitions (\\newcommand and friends, \\DeclareMathOperator, simple \\def)."""
    found: dict[str, Macro] = {}
    pattern = re.compile(
        r"\\(newcommand|renewcommand|providecommand|DeclareMathOperator|DeclareRobustCommand|def)(\*?)"
    )
    for match in pattern.finditer(text):
        kind, star = match.group(1), match.group(2)
        named = _macro_name(text, match.end())
        if named is None or "@" in named[0]:
            continue
        name, index = named
        if kind == "def":
            parameters = re.compile(r"(?:#[1-9])*").match(text, index)
            assert parameters is not None
            count = len(parameters.group()) // 2
            body = _braced(text, parameters.end())
            if body is not None:
                found[name] = Macro(count, body[0])
            continue
        if kind == "DeclareMathOperator":
            body = _braced(text, _skip_space(text, index))
            if body is not None:
                found[name] = Macro(0, rf"\operatorname{'*' if star else ''}{{{body[0]}}}")
            continue
        index = _skip_space(text, index)
        count = 0
        default = None
        bracket = _bracketed(text, index)
        if bracket is not None:
            if not bracket[0].strip().isdigit():
                continue
            count = int(bracket[0])
            index = _skip_space(text, bracket[1])
            optional = _bracketed(text, index)
            if optional is not None:
                default = optional[0]
                index = _skip_space(text, optional[1])
        body = _braced(text, index)
        if body is None:
            continue
        if kind == "providecommand" and name in found:
            continue
        found[name] = Macro(count, body[0], default)
    return found


def _argument(text: str, index: int) -> tuple[str, int] | None:
    index = _skip_space(text, index)
    if index >= len(text):
        return None
    group = _braced(text, index)
    if group is not None:
        return group
    found = re.compile(r"\\[A-Za-z]+|\\.|.", re.DOTALL).match(text, index)
    assert found is not None
    return found.group(), found.end()


def expand_macros(text: str, definitions: dict[str, Macro], limit: int = 20000) -> str | None:
    """`text` with the paper's macros expanded, or None if expansion runs away."""
    if not definitions:
        return text
    pattern = re.compile(r"\\([A-Za-z]+|.)", re.DOTALL)
    for _ in range(20):
        output = []
        index = 0
        changed = False
        while True:
            found = pattern.search(text, index)
            if found is None:
                output.append(text[index:])
                break
            output.append(text[index:found.start()])
            macro = definitions.get(found.group(1))
            if macro is None:
                output.append(found.group())
                index = found.end()
                continue
            index = found.end()
            arguments = []
            if macro.default is not None:
                optional = _bracketed(text, _skip_space(text, index))
                if optional is not None:
                    arguments.append(optional[0])
                    index = optional[1]
                else:
                    arguments.append(macro.default)
            while len(arguments) < macro.parameters:
                argument = _argument(text, index)
                if argument is None:
                    return None
                arguments.append(argument[0])
                index = argument[1]
            body = macro.body.replace("##", "\x00")
            for number, argument in enumerate(arguments, start=1):
                body = body.replace(f"#{number}", argument)
            body = body.replace("\x00", "#")
            # Keep a control word from running into the letters that follow it.
            if re.search(r"\\[A-Za-z]+$", body) and index < len(text) and text[index].isalpha():
                body += " "
            output.append(body)
            changed = True
        text = "".join(output)
        if len(text) > limit:
            return None
        if not changed:
            return text
    return None


TOKENS = re.compile(r"\\\\|\\\$|\\\[|\\\]|\$\$|\\begin\s*\{([^}]*)\}")


def display_math(text: str) -> list[tuple[str, str]]:
    """(environment, body) for each display equation in document order."""
    found = []
    index = 0
    while True:
        token = TOKENS.search(text, index)
        if token is None:
            return found
        value = token.group()
        index = token.end()
        if value in ("\\\\", "\\$", "\\]"):
            continue
        if value == "\\[":
            end = _find_unescaped(text, "\\]", index)
            if end < 0:
                return found
            found.append(("displaymath", text[index:end]))
            index = end + 2
        elif value == "$$":
            end = _find_unescaped(text, "$$", index)
            if end < 0:
                return found
            found.append(("displaymath", text[index:end]))
            index = end + 2
        else:
            name = token.group(1).strip()
            if name not in DISPLAY_ENVIRONMENTS:
                continue
            end = _environment_end(text, name, index)
            if end is None:
                return found
            body_end, after = end
            body = text[index:body_end]
            if name.startswith("alignat"):
                columns = _braced(body, _skip_space(body, 0))
                if columns is not None:
                    name = f"{name}{{{columns[0]}}}"
                    body = body[columns[1]:]
            found.append((name, body))
            index = after


def _find_unescaped(text: str, needle: str, start: int) -> int:
    index = start
    while True:
        index = text.find(needle, index)
        if index < 0:
            return -1
        backslashes = len(text[:index]) - len(text[:index].rstrip("\\"))
        if backslashes % 2 == 0:
            return index
        index += 1


def _environment_end(text: str, name: str, start: int) -> tuple[int, int] | None:
    pattern = re.compile(r"\\(begin|end)\s*\{" + re.escape(name) + r"\}")
    depth = 1
    for match in pattern.finditer(text, start):
        depth += 1 if match.group(1) == "begin" else -1
        if depth == 0:
            return match.start(), match.end()
    return None


def split_rows(body: str) -> list[str]:
    """Split on top-level \\\\ (not inside braces or nested environments)."""
    rows = []
    depth = 0
    start = 0
    index = 0
    while index < len(body):
        if body.startswith("\\begin", index) or body.startswith("\\end", index):
            depth += 1 if body.startswith("\\begin", index) else -1
            index += 4
            continue
        char = body[index]
        if char == "\\" and body.startswith("\\\\", index):
            if depth == 0:
                rows.append(body[start:index])
                index += 2
                # A row break may carry extra space, e.g. \\[2pt].
                bracket = _bracketed(body, _skip_space(body, index))
                if bracket is not None:
                    index = bracket[1]
                start = index
                continue
            index += 2
            continue
        if char == "\\":
            index += 2
            continue
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
        index += 1
    rows.append(body[start:])
    return [row for row in rows if row.strip()]


def _top_level_ampersands_removed(row: str) -> str:
    output = []
    depth = 0
    index = 0
    while index < len(row):
        if row.startswith("\\begin", index) or row.startswith("\\end", index):
            depth += 1 if row.startswith("\\begin", index) else -1
        char = row[index]
        if char == "\\":
            output.append(row[index:index + 2])
            index += 2
            continue
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
        if char == "&" and depth == 0:
            index += 1
            continue
        output.append(char)
        index += 1
    return "".join(output)


# Numbering and page-layout commands that mean nothing inside a poster's equation
# (and that MathJax would reject).
LAYOUT_COMMANDS = re.compile(
    r"\\(?:addtocounter|setcounter)\s*\{[^}]*\}\s*\{[^}]*\}"
    r"|\\(?:stepcounter|refstepcounter|label|vspace\*?|tag\*?)\s*\{[^}]*\}"
    r"|\\(?:allowdisplaybreaks|displaybreak)(?:\s*\[\d\])?"
    r"|\\(?:nonumber|notag|noindent|linebreak|nolinebreak|pagebreak|nopagebreak|protect)(?![A-Za-z])"
)
# Common package macros MathJax lacks, and their MathJax equivalents.
EQUIVALENTS = {
    "bm": r"\boldsymbol", "mathbbm": r"\mathbb", "bold": r"\mathbf",
    "coloneqq": r"\mathrel{:=}", "eqqcolon": r"\mathrel{=:}",
    "Coloneqq": r"\mathrel{::=}", "coloneq": r"\mathrel{:-}",
}
EQUIVALENT = re.compile(r"\\(" + "|".join(EQUIVALENTS) + r")(?![A-Za-z])")
# An accent applied to a font command without braces (\hat\mathbf{x}): TeX allows
# it, MathJax needs the braces.
UNBRACED_ACCENT = re.compile(
    r"(\\(?:hat|widehat|tilde|widetilde|bar|overline|underline|vec|dot|ddot|check|breve|acute|grave))"
    r"\s*(\\(?:math[a-z]+|boldsymbol|operatorname|text[a-z]*)\s*\{[^{}]*\})"
)


def _tidy(latex: str) -> str:
    latex = LAYOUT_COMMANDS.sub("", latex)
    latex = EQUIVALENT.sub(lambda found: EQUIVALENTS[found.group(1)], latex)
    latex = UNBRACED_ACCENT.sub(r"\1{\2}", latex)
    latex = re.sub(r"\s+", " ", latex).strip()
    # Sentence punctuation after an equation means nothing on a poster.
    latex = re.sub(r"(?:\s*\\[,;:!\s]|\s*~)*\s*[.,;]\s*$", "", latex)
    return latex.strip()


def equation(environment: str, body: str) -> Equation | None:
    label = re.search(r"\\label\s*\{([^}]*)\}", body)
    base = environment.split("{")[0].rstrip("*")
    rows = [_tidy(_top_level_ampersands_removed(row)) for row in split_rows(body)]
    rows = [row for row in rows if row]
    if not rows:
        return None
    if base == "eqnarray":
        inner = "array}{rcl"
    elif base in INNER_ENVIRONMENT:
        inner = INNER_ENVIRONMENT[base]
        if inner.startswith("aligned") and all(
            _top_level_ampersands_removed(row) == row for row in split_rows(body)
        ):
            inner = "gathered"  # Nothing to align on: centre the lines instead.
        elif base == "alignat":
            inner += "}{" + environment.split("{", 1)[1].rstrip("}")
    else:
        inner = None
    if inner is None or len(rows) == 1:
        latex = _tidy(body) if inner is None else rows[0]
        if inner is None and len(split_rows(body)) > 1:
            # A plain display with line breaks: keep them, as MathJax does.
            latex = r"\begin{gathered}" + _tidy(body).rstrip("\\ ") + r"\end{gathered}"
    else:
        cleaned = [_tidy(row) for row in split_rows(body)]
        latex = rf"\begin{{{inner}}}" + r" \\ ".join(row for row in cleaned if row) + rf"\end{{{inner.split('}')[0]}}}"
    return Equation(latex, rows, environment, label.group(1) if label else None)


def equations(files: dict[str, str]) -> list[Equation]:
    """Display equations of the paper, in order, with its macros expanded."""
    name = main_file(files)
    if name is None:
        return []
    document = expand_inputs(files, name)
    preamble = ""
    for package in re.findall(r"\\(?:usepackage|RequirePackage)\s*(?:\[[^\]]*\])?\s*\{([^}]*)\}", document):
        for item in package.split(","):
            style = _resolve(files, name, item.strip() + ".sty") if item.strip() else None
            if style is not None:
                preamble += strip_comments(files[style]) + "\n"
    definitions = macros(preamble + document)
    start = re.search(r"\\begin\{document\}", document)
    body = document[start.end():] if start else document
    # Shorthand such as \be ... \ee for \begin{equation} ... \end{equation}.
    delimiters = {
        name: macro for name, macro in definitions.items()
        if macro.parameters == 0 and re.search(r"\\(?:begin|end)\s*\{|\\\[|\\\]|\$\$", macro.body)
    }
    body = expand_macros(body, delimiters, limit=max(20000, 4 * len(body))) or body
    found = []
    for environment, math in display_math(body):
        expanded = expand_macros(math, definitions)
        if expanded is None:
            continue
        item = equation(environment, expanded)
        if item is not None:
            found.append(item)
    return found


# ---------------------------------------------------------------------------
# Matching equations to the formulas Docling found
# ---------------------------------------------------------------------------

_to_text = LatexNodes2Text(math_mode="text")
EQUATION_NUMBER = re.compile(r"\(\s*[A-Za-z]?\d+(?:[.\-]\d+)*[a-z]?\s*\)\s*$")


def glyph_key(text: str) -> str:
    """Letters and digits only, in a canonical form, for comparing renderings."""
    text = unicodedata.normalize("NFKC", text)
    return "".join(char for char in text if char.isalnum()).casefold()


def latex_key(latex: str) -> str:
    try:
        text = _to_text.latex_to_text(latex)
    except Exception:  # noqa: BLE001 - pylatexenc can fail on malformed input
        text = re.sub(r"\\[A-Za-z]+", " ", latex)
    return glyph_key(text)


def pdf_key(text: str) -> str:
    return glyph_key(EQUATION_NUMBER.sub("", text.strip()))


def formula_glyphs(pdf: bytes, elements: list[dict]) -> dict[str, str]:
    """The text printed inside each formula element's region, keyed by element id."""
    import pypdfium2 as pdfium
    glyphs: dict[str, str] = {}
    document = pdfium.PdfDocument(pdf)
    try:
        pages: dict[int, object] = {}
        textpages: dict[int, list[tuple[str, float, float]]] = {}
        for element in elements:
            if element.get("kind") != "formula":
                continue
            parts = []
            for provenance in element.get("provenance") or []:
                number = provenance.get("page_no")
                box = provenance.get("bbox") or {}
                if not isinstance(number, int) or not 1 <= number <= len(document):
                    continue
                if number not in pages:
                    pages[number] = document[number - 1]
                page = pages[number]
                left, right = box.get("l"), box.get("r")
                top, bottom = box.get("t"), box.get("b")
                if None in (left, right, top, bottom):
                    continue
                if box.get("coord_origin", "BOTTOMLEFT") == "TOPLEFT":
                    height = page.get_height()  # type: ignore[attr-defined]
                    top, bottom = height - top, height - bottom
                if number not in textpages:
                    textpages[number] = _characters(page)
                low, high = min(top, bottom), max(top, bottom)
                parts.append("".join(
                    char for char, x, y in textpages[number]
                    if left <= x <= right and low <= y <= high
                ))
            if parts:
                glyphs[element["id"]] = " ".join(parts)
    finally:
        document.close()
    return glyphs


def _characters(page: object) -> list[tuple[str, float, float]]:
    """Each character on the page with the centre of its box (PDF points)."""
    textpage = page.get_textpage()  # type: ignore[attr-defined]
    characters = []
    for index in range(textpage.count_chars()):
        left, bottom, right, top = textpage.get_charbox(index)
        characters.append((textpage.get_text_range(index, 1), (left + right) / 2, (bottom + top) / 2))
    return characters


@dataclass
class _Unit:
    equation: int
    start: int
    end: int
    latex: str
    key: str


def _similarity(pdf: str, latex: str) -> float:
    """How well a formula region's glyphs match an equation's, from 0 to 1.

    Mostly the plain similarity ratio. A region's box sometimes takes in part of
    a neighbouring line of prose, so an equation found almost entirely inside a
    region also scores well, as long as it accounts for a fair share of it.
    """
    if len(pdf) < MIN_GLYPHS or len(latex) < MIN_GLYPHS:
        return 0.0
    matcher = SequenceMatcher(None, pdf, latex, autojunk=False)
    matched = sum(block.size for block in matcher.get_matching_blocks())
    score = 2 * matched / (len(pdf) + len(latex))
    if len(latex) >= CONTAINED_GLYPHS and matched / len(pdf) >= CONTAINED_SHARE:
        score = max(score, CONTAINED_WEIGHT * matched / len(latex))
    shortest = min(len(pdf), len(latex))
    threshold = SHORT_MATCH_THRESHOLD if shortest < SHORT_GLYPHS else MATCH_THRESHOLD
    return score if score >= threshold else 0.0


def match(formulas: list[str], found: list[Equation]) -> list[str | None]:
    """LaTeX for each formula (by its PDF glyphs), or None where nothing fits.

    A formula may be a whole equation or one row of a multi-row one (Docling
    sometimes splits aligned equations). The best-scoring pairs are taken first,
    each source row at most once. Floats and algorithm boxes make page order and
    source order differ, so order is only a tie-breaker: a small penalty for
    pairing a formula with an equation far from its relative position.
    """
    units: list[_Unit] = []
    rows = 0
    for number, item in enumerate(found):
        first = rows
        if len(item.rows) > 1:
            for offset, text in enumerate(item.rows):
                units.append(_Unit(number, first + offset, first + offset, text, latex_key(text)))
        rows += len(item.rows)
        units.append(_Unit(number, first, rows - 1, item.latex, latex_key(item.latex)))
    keys = [pdf_key(text) for text in formulas]
    candidates = []
    for formula, key in enumerate(keys):
        place = formula / max(len(keys) - 1, 1)
        for index, unit in enumerate(units):
            similarity = _similarity(key, unit.key)
            if similarity:
                distance = abs(place - (unit.start + unit.end) / 2 / max(rows - 1, 1))
                candidates.append((similarity - ORDER_WEIGHT * distance, formula, index))
    result: list[str | None] = [None] * len(keys)
    used: set[int] = set()
    for _, formula, index in sorted(candidates, key=lambda item: -item[0]):
        unit = units[index]
        span = set(range(unit.start, unit.end + 1))
        if result[formula] is None and not span & used:
            result[formula] = unit.latex
            used |= span
    return result


# ---------------------------------------------------------------------------
# Checking that MathJax can draw them
# ---------------------------------------------------------------------------

VALIDATION_PAGE = (
    "<!doctype html><html><head><script>window.MathJax = {"
    "tex: {packages: {'[-]': ['noundefined']}}, startup: {typeset: false}};</script>"
    f'<script src="{MATHJAX_URL}"></script></head><body></body></html>'
)
VALIDATE_SCRIPT = """async (items) => {
    await MathJax.startup.promise;
    const results = [];
    for (const tex of items) {
        try {
            const node = await MathJax.tex2chtmlPromise(tex, {display: true});
            results.push(!node.querySelector("mjx-merror"));
        } catch (error) {
            results.push(false);
        }
    }
    return results;
}"""


def renders(expressions: list[str]) -> list[bool] | None:
    """Whether MathJax renders each expression without errors, or None if it can't tell.

    Undefined macros count as errors here (the poster would show them in red).
    """
    if not expressions:
        return []
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page()
                page.set_content(VALIDATION_PAGE, wait_until="load", timeout=30000)
                results = page.evaluate(VALIDATE_SCRIPT, expressions)
            finally:
                browser.close()
    except Exception as error:  # noqa: BLE001 - validation is an optional check
        logger.warning("Could not check arXiv LaTeX with MathJax: %s", error)
        return None
    if not isinstance(results, list) or len(results) != len(expressions):
        return None
    return [bool(result) for result in results]


# ---------------------------------------------------------------------------
# Putting it together
# ---------------------------------------------------------------------------

# A connecting word that starts an equation or one of its rows ("where head_i =
# ..."). It joins the equation to the paper's prose, so it means nothing on a
# poster. Only a text box holding just the word counts, not "where $x$ is ...".
LEAD_IN = re.compile(
    r"(^|\\\\|\\begin\s*\{[^}]*\}(?:\{[^}]*\})?)(\s*&?)\s*"
    r"\\(?:text|textrm|textnormal|textit|mbox|mathrm)\s*\{\s*"
    r"(?:where|and|with|such\s+that|s\.\s*t\.|subject\s+to)\s*,?\s*\}"
    r"(?:\s*(?:~|\\[,;:! ]|\\q?quad(?![A-Za-z])|\\hspace\*?\s*\{[^}]*\}))*\s*",
    re.IGNORECASE,
)


def without_lead_in(latex: str) -> str:
    """The equation without a leading "where", "and", etc. on it or its rows."""
    stripped = LEAD_IN.sub(r"\1\2", latex).strip()
    # Keep the original if the word was all there was.
    return stripped if latex_key(stripped) else latex


def formula_latex(filename: str, pdf: bytes, elements: list[dict]) -> dict[str, str]:
    """Exact LaTeX for formula elements of an arXiv PDF, keyed by element id.

    Never raises: anything unexpected is logged and yields an empty result.
    """
    if not enabled() or not any(element.get("kind") == "formula" for element in elements):
        return {}
    try:
        identifier = arxiv_id(filename, pdf)
        if identifier is None:
            return {}
        download = fetch_source(identifier)
        if download is None:
            return {}
        found = equations(source_files(download))
        if not found:
            logger.info("arXiv %s: no display equations in the source", identifier)
            return {}
        glyphs = formula_glyphs(pdf, elements)
        ids = [element["id"] for element in elements
               if element.get("kind") == "formula" and element.get("id") in glyphs]
        matched = match([glyphs[item] for item in ids], found)
        latex = {item: without_lead_in(value) for item, value in zip(ids, matched) if value}
        checks = renders(list(latex.values()))
        if checks is not None:
            latex = {item: value for (item, value), ok in zip(latex.items(), checks) if ok}
        logger.info("arXiv %s: exact LaTeX for %d of %d formulas", identifier, len(latex), len(ids))
        return latex
    except Exception:  # noqa: BLE001 - this enrichment must never break extraction
        logger.exception("Could not use arXiv source LaTeX for %s", filename)
        return {}
