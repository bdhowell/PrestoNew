"""
Autoposter module for analyzing page layout and determining suitable graphics.
"""

import json
import os
import re
from collections import namedtuple
from contextlib import nullcontext
from dataclasses import dataclass
from html import unescape
from html.parser import HTMLParser
from typing import cast

import openai
import psycopg
from openai.types.responses import ResponseInputContentParam, ResponseInputParam
from psycopg.rows import class_row
from starlette.concurrency import run_in_threadpool

import content
import graphics
import illustration
import posters
import source_processing
import upscaler
import visionlegibility
from magic import CSS_PX_PER_INCH, Page, _poster_page


@dataclass
class SourceRow:
    sid: int
    pid: int
    kind: str
    parent: int | None
    text: str | None
    description: str | None
    extracted: bool
    size: int
    height: int | None
    width: int | None
    dpi: float | None
    complexity: float | None
    legibility: float | None
    fileid: str | None
    storage_uri: str | None
    hash: str | None
    filename: str | None
    mimetype: str
    added: str
    updated: str
    usable: bool
    search_vector: str | None
    embedding: list[float] | None


FAVOR_SQUARE = 0
FAVOR_HORIZONTAL = 1
FAVOR_VERTICAL = 2

MIN_LEGIBLE_SCALE = 0.1
ACCEPTABLE_SCORE_THRESHOLD = 0.5

STANDARD_CRITICAL_SECTIONS = ['results','methods']

HORIZONTAL_ASPECT = 1.1
VERTICAL_ASPECT = 0.9

CSS_PIXELS_PER_INCH = float(os.environ.get('CSS_PIXELS_PER_INCH', '96.0'))
GENERATED_IMAGE_INSET = float(os.environ.get('GENERATED_IMAGE_INSET', '32.0')) # CSS pixels to inset from generated image dimensions
UPSCALE_MAX_HEIGHT_RATIO = float(os.environ.get('UPSCALE_MAX_HEIGHT_RATIO', '2.0')) # maximum allowed height ratio for upscaling images
SOURCE_TYPE = [ 'math_expression', 'math', 'table', 'chart', 'image', 'diagram', 'svg' ] # worst-to-best order
SOURCE_TYPE_SCALE = FAVOR_VERTICAL + 1 # radix arithmetic for kind ranking based on source
PIXEL_SOURCE_KINDS = frozenset({
    "bmp", "gif", "image", "jpeg", "jpg", "png", "tif", "tiff", "webp",
})

_INLINE_CLOSING_TAG = re.compile(
    r"</(?:a|abbr|b|cite|code|em|i|mark|s|small|span|strong|sub|sup|u)\s*>",
    re.IGNORECASE,
)
_BREAK_TAG = re.compile(r"<br\b[^>]*>", re.IGNORECASE)


RankedSource = namedtuple("RankedSource", ["source", "kind", "favor", "score"])


async def compute_space(page: Page, section: str):
    # Use playwright to compute the available space for the section
    # If the section contains a graphic, compute the graphics's space
    # Returns the dimensional, graphical, scrollable, vertical, and unoccupied space for the section

    dimensional = await page.eval_on_selector(f"#{section}", "(el) => el.clientHeight * el.clientWidth")
    scrollable = await page.eval_on_selector(f"#{section}", "(el) => el.scrollHeight * el.scrollWidth")

    return {
        'dimensional': dimensional,
        'graphical': await page.eval_on_selector_all(f"#{section} img", "(images) => images.reduce((area, image) => area + image.clientHeight * image.clientWidth, 0)"),
        'scrollable': scrollable,
        'vertical': await page.eval_on_selector(f"#{section}", "(el) => el.scrollHeight - el.clientHeight"),
        'unoccupied' : scrollable - dimensional,
    }

def wants_graphic(sections: dict, section: str):
    section_space = sections.get("section_spacea", {}).get(section, {})

    graphical = section_space.get('graphical', 0)
    dimensional = section_space.get('dimensional', 0) or 1

    graphical_percentage = graphical / dimensional * 100

    return graphical_percentage < float(os.getenv('GRAPHIC_THRESHOLD', '30.0'))

async def analyze_layout(page: Page):
    # get space for each section
    section_space = {}

    total_occupied  = 0
    total_available = 0

    section_ids = await page.eval_on_selector_all(".section[id]", "(sections) => sections.map(section => section.id)")
    for section in section_ids:
        section_space[section] = await compute_space(page, section)

        total_occupied  += section_space[section]['scrollable']
        total_available += section_space[section]['dimensional']

    results = section_space.get('results', {})
    methods = section_space.get('methods', {})

    percentage_occupied = (total_occupied / total_available * 100) if total_available > 0 else 0
    results_graphical_percentage = results.get('graphical', 0) / (results.get('dimensional', 0) or 1) * 100
    methods_graphical_percentage = methods.get('graphical', 0) / (methods.get('dimensional', 0) or 1) * 100

    return {
        'total_occupied': total_occupied,
        'total_available': total_available,
        'percentage_occupied': percentage_occupied,
        'results_graphical_percentage': results_graphical_percentage,
        'methods_graphical_percentage': methods_graphical_percentage,
        'section_spacea': section_space
    }

def _break_kind(attrs):
    classes = (dict(attrs).get("class", "") or "").split()
    return next(
        (name for name in ("sentence", "paragraph", "list-item", "list") if name in classes),
        "paragraph",
    )


class _SectionTextParser(HTMLParser):
    def __init__(self, html: str):
        super().__init__(convert_charrefs=False)
        self.html = html
        self.line_offsets = [0]
        self.line_offsets.extend(match.end() for match in re.finditer("\n", html))
        self.characters: list[str] = []
        self.ends: list[int] = []
        self.boundaries: dict[int, tuple[int, str, bool]] = {}
        self.has_html_tags = False
        self.atomic_tag: str | None = None
        self.atomic_depth = 0

    def _offset(self):
        line, column = self.getpos()
        return self.line_offsets[line - 1] + column

    def _append(self, text: str, end: int, *, literal: bool = False):
        start = end - len(text)
        for index, character in enumerate(text):
            self.characters.append(character)
            self.ends.append(start + index + 1 if literal else end)

    def _boundary(self, end: int, kind: str, existing: bool = False):
        self.boundaries[len(self.characters)] = (end, kind, existing)
        self._append("\n", end)

    def handle_data(self, data):
        if not self.atomic_tag:
            self._append(data, self._offset() + len(data), literal=True)

    def handle_entityref(self, name):
        if self.atomic_tag:
            return
        end = self._offset() + len(name) + 1
        end += self.html[end:end + 1] == ";"
        self._append(unescape(self.html[self._offset():end]), end)

    def handle_charref(self, name):
        if self.atomic_tag:
            return
        end = self._offset() + len(name) + 2
        end += self.html[end:end + 1] == ";"
        self._append(unescape(self.html[self._offset():end]), end)

    def handle_starttag(self, tag, attrs):
        self.has_html_tags = True
        raw_tag = self.get_starttag_text()
        if raw_tag is None:
            raise ValueError("Missing HTML start tag text.")
        end = self._offset() + len(raw_tag)
        if self.atomic_tag:
            if tag == self.atomic_tag:
                self.atomic_depth += 1
            return
        if tag in ("p", "div", "li", "ol", "ul"):
            last_boundary = next(reversed(self.boundaries), -1)
            if any(not character.isspace() for character in self.characters[last_boundary + 1:]):
                self._boundary(self._offset(), "paragraph")
        if tag in ("math", "mjx-container") or {"graphic", "graphic-math"} & set(
            (dict(attrs).get("class", "") or "").split()
        ):
            if tag in ("area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"):
                self._append("\ufffc", end)
            else:
                self.atomic_tag = tag
                self.atomic_depth = 1
        elif tag == "br":
            kind = _break_kind(attrs)
            if kind == "sentence":
                self._append(" ", end)

    def handle_startendtag(self, tag, attrs):
        if self.atomic_tag:
            return
        self.handle_starttag(tag, attrs)
        if self.atomic_tag == tag:
            self.atomic_tag = None
            self.atomic_depth = 0
            start_tag = self.get_starttag_text()
            self._append("\ufffc", self._offset() + len(start_tag or ""))

    def handle_endtag(self, tag):
        self.has_html_tags = True
        end = self.html.find(">", self._offset()) + 1
        if self.atomic_tag:
            if tag == self.atomic_tag:
                self.atomic_depth -= 1
                if not self.atomic_depth:
                    self.atomic_tag = None
                    self._append("\ufffc", end)
            return
        if tag in ("p", "div", "li"):
            self._boundary(end, "paragraph")


class _BreakParser(HTMLParser):
    def handle_starttag(self, tag, attrs):
        self.kind = _break_kind(attrs)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)


def _existing_break_after(html: str, offset: int) -> int | None:
    position = offset
    while True:
        remaining = html[position:]
        position += len(remaining) - len(remaining.lstrip())
        closing = _INLINE_CLOSING_TAG.match(html, position)
        if not closing:
            break
        position = closing.end()
    while existing := _BREAK_TAG.match(html, position):
        parser = _BreakParser()
        parser.feed(existing.group())
        if getattr(parser, "kind", None) == "sentence":
            return existing.end()
        position = existing.end()
        position += len(html[position:]) - len(html[position:].lstrip())
    return None


def _after_inline_closings(html: str, offset: int) -> int:
    while True:
        closing = _INLINE_CLOSING_TAG.match(html, offset)
        if closing is None:
            return offset
        offset = closing.end()


@dataclass
class _TaggedSection:
    parts: list[str]
    boundary_parts: dict[str, int]
    text: str
    paragraphs: list[dict[str, object]]
    candidates: list[dict[str, object]]
    labels: list[tuple[int, str]]


def tag_brs(section_text: str) -> _TaggedSection:
    """Split section HTML into mergeable fragments with tagged boundaries."""
    html = section_text
    parser = _SectionTextParser(html)
    parser.feed(html)
    text = "".join(
        " " if parser.has_html_tags and character in "\r\n" and index not in parser.boundaries else character
        for index, character in enumerate(parser.characters)
    )
    candidates: list[dict[str, object]] = []
    paragraphs: list[dict[str, object]] = []
    labels: list[tuple[int, str]] = []
    additions: list[tuple[int, str, str | None]] = []

    def add_sentence_boundary(offset: int, boundary_id: str):
        offset = _after_inline_closings(html, offset)
        existing_end = _existing_break_after(html, offset)
        if existing_end is not None:
            additions.append((existing_end, "", boundary_id))
        else:
            additions.append((offset, '<br class="sentence">', boundary_id))

    for paragraph_match in re.finditer(r"[^\r\n]+", text):
        raw_paragraph = paragraph_match.group(0)
        paragraph = raw_paragraph.strip()
        if not paragraph:
            continue
        paragraph_index = len(paragraphs) + 1
        paragraph_offset = paragraph_match.start() + len(raw_paragraph) - len(raw_paragraph.lstrip())
        sentences: list[dict[str, object]] = []
        parsed_paragraph = {
            "paragraph_index": paragraph_index,
            "text": paragraph,
            "character_start": paragraph_offset,
            "sentences": sentences,
        }

        decimal_point = r"\.(?=\d)"
        sentence_character = rf"(?:[^.!?]|{decimal_point})"
        sentence_terminator = rf"(?:(?!{decimal_point})[.!?])"
        sentence_matches = re.finditer(
            rf"{sentence_character}*(?:{sentence_terminator}+[\"')\]]*|$)", paragraph
        )
        for match in sentence_matches:
            raw_sentence = match.group(0)
            sentence = raw_sentence.strip()
            if not sentence:
                continue
            sentence_start = match.start() + len(raw_sentence) - len(raw_sentence.lstrip())
            sentence_end = match.start() + len(raw_sentence.rstrip())
            boundary_id = f"B{len(candidates) + 1}"
            sentence_data = {
                "sentence_index": len(sentences) + 1,
                "boundary_id": boundary_id,
                "text": sentence,
                "character_start": paragraph_offset + sentence_start,
                "character_end": paragraph_offset + sentence_end,
            }
            candidate = {
                "boundary_id": boundary_id,
                "boundary_type": "sentence",
                "character_offset": paragraph_offset + sentence_end,
                "paragraph_index": paragraph_index,
                "sentence_index": sentence_data["sentence_index"],
                "context": sentence,
            }
            candidates.append(candidate)
            sentences.append(sentence_data)
            labels.append((paragraph_offset + sentence_end, f" [{boundary_id}:sentence]"))
            add_sentence_boundary(parser.ends[paragraph_offset + sentence_end - 1], boundary_id)

        paragraph_end = paragraph_offset + len(paragraph)
        parsed_paragraph["character_end"] = paragraph_end
        paragraphs.append(parsed_paragraph)

    parts = []
    boundary_parts = {}
    cursor = 0
    for offset, markup, boundary_id in sorted(additions, key=lambda item: item[0]):
        parts.extend((html[cursor:offset], markup))
        if boundary_id is not None:
            boundary_parts[boundary_id] = len(parts)
        cursor = offset
    parts.append(html[cursor:])
    return _TaggedSection(parts, boundary_parts, text, paragraphs, candidates, labels)


def brtag(section_text: str) -> str:
    """Return section HTML with missing boundary breaks added."""
    return "".join(tag_brs(section_text).parts)


async def find_insertion_point(page: Page, section: str, graphic):
    """Choose a boundary and return parsed text with the recommended insertion marker."""
    section_key = {"methods": "materials and methods", "further information": "additional information"}.get(section.casefold(), section.casefold())
    locator = page.locator(f'.content[data-section="{section_key}"]')
    tagged = tag_brs(await locator.inner_html())
    candidates = tagged.candidates
    if not candidates:
        return None

    valid_ids = {candidate["boundary_id"] for candidate in candidates}
    labeled_parts = []
    cursor = 0
    for offset, label in sorted(tagged.labels, key=lambda item: item[0]):
        labeled_parts.extend((tagged.text[cursor:offset], label))
        cursor = offset
    labeled_parts.append(tagged.text[cursor:])
    labeled_text = "".join(labeled_parts)

    graphic_url = None
    graphic_description = None
    if isinstance(graphic, str):
        graphic_url = graphic if graphic.startswith(("http://", "https://", "data:")) else None
    elif isinstance(graphic, dict):
        graphic_url = graphic.get("image_url") or graphic.get("src") or graphic.get("url")
        graphic_description = graphic.get("description")
    else:
        graphic_url = getattr(graphic, "image_url", None) or getattr(graphic, "src", None)
        graphic_description = getattr(graphic, "description", None)

    if not graphic_url:
        sid = (
            graphic.get("sid")
            if isinstance(graphic, dict)
            else getattr(graphic, "sid", None)
        )
        if sid is not None:
            image = page.locator(
                f'[data-sid="{sid}"] img, .graphic[data-sid="{sid}"] img'
            ).first
            if await image.count():
                graphic_url = await image.get_attribute("src")

    if not graphic_url and not graphic_description:
        return None

    placement_prompt = """
You evaluate placement of a scientific graphic in a poster section.
The supplied text contains every permissible candidate at a labeled
sentence boundary. The labels are not text belonging to
the poster.

Score each candidate from 0 to 100 for:
1. Semantic proximity to the graphic.
2. Proximity to statements illustrated or supported by the graphic.
3. Preservation of narrative continuity.
4. Sufficient explanatory context before the graphic.
5. Comprehension value.

Recommend a placement only if the graphic is sufficiently relevant.
Do not rewrite the text, invent a boundary, or consider layout geometry.
Return JSON only.
"""
    source = {
        "image_id": "figure",
        "section_id": section,
        "section_text": labeled_text,
        "candidates": [
            {
                "boundary_id": candidate["boundary_id"],
                "boundary_type": candidate["boundary_type"],
            }
            for candidate in candidates
        ],
    }
    if graphic_description:
        source["graphic_description"] = graphic_description

    if isinstance(graphic, dict):
        image_id = graphic.get("sid") or graphic.get("filename") or "figure"
    else:
        image_id = getattr(graphic, "filename", None) or getattr(graphic, "sid", None)
        if image_id is None:
            image_id = graphic if isinstance(graphic, (str, int)) else "figure"

    source["image_id"] = str(image_id)

    content: list[ResponseInputContentParam] = [
        {"type": "input_text", "text": json.dumps(source, ensure_ascii=False)}
    ]
    if graphic_url:
        content.insert(0, {"type": "input_image", "image_url": graphic_url, "detail": "high"})

    response_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "image_id": {"type": "string"},
            "section_id": {"type": "string"},
            "placement_recommended": {"type": "boolean"},
            "preferred_boundary": {"type": ["string", "null"]},
            "candidates": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "boundary_id": {"type": "string"},
                        "boundary_type": {"type": "string", "enum": ["sentence"]},
                        "score": {"type": "integer", "minimum": 0, "maximum": 100},
                        "reason": {"type": "string"},
                    },
                    "required": ["boundary_id", "boundary_type", "score", "reason"],
                },
            },
        },
        "required": [
            "image_id", "section_id", "placement_recommended",
            "preferred_boundary", "candidates",
        ],
    }

    model = os.getenv("OPENAI_POSTER_MODEL", "gpt-4.1")
    response_input: ResponseInputParam = [{"role": "user", "content": content}]
    async with openai.AsyncOpenAI(timeout=120, max_retries=0) as client:
        response = await client.responses.create(
            model=model,
            instructions=placement_prompt,
            input=response_input,
            text={
                "format": {
                    "type": "json_schema",
                    "name": "graphic_placement",
                    "schema": response_schema,
                    "strict": True,
                }
            },
        )

    try:
        result = json.loads(response.output_text)
    except (json.JSONDecodeError, AttributeError) as error:
        raise ValueError("The graphic placement response was not valid JSON.") from error

    preferred = result.get("preferred_boundary")
    if preferred not in valid_ids:
        result["placement_recommended"] = False
        result["preferred_boundary"] = None

    preferred_candidate = next(
        (candidate for candidate in candidates if candidate["boundary_id"] == result["preferred_boundary"]),
        None,
    )
    if result["placement_recommended"] and preferred_candidate is not None:
        parts = tagged.parts.copy()
        parts.insert(tagged.boundary_parts[preferred], "\n[[[G]]]\n")
        text_with_graphic = "".join(parts)
    else:
        text_with_graphic = None

    result["paragraphs"] = tagged.paragraphs
    result["text_with_graphic"] = text_with_graphic
    return result


async def insert_and_fit_graphic(
    page: Page,
    section: str,
    text_with_graphic: str,
    graphic,
    legible_scale: float,
) -> int | None:
    """Insert a graphic at its marker, then grow it until the section overflows."""
    sid = graphic.get("sid") if isinstance(graphic, dict) else getattr(graphic, "sid", None)
    source_width = graphic.get("width") if isinstance(graphic, dict) else getattr(graphic, "width", None)
    source_height = graphic.get("height") if isinstance(graphic, dict) else getattr(graphic, "height", None)
    mimetype = graphic.get("mimetype", "") if isinstance(graphic, dict) else getattr(graphic, "mimetype", "")
    kind = graphic.get("kind", "") if isinstance(graphic, dict) else getattr(graphic, "kind", "")
    filename = graphic.get("filename", "") if isinstance(graphic, dict) else getattr(graphic, "filename", "")
    if not sid or not source_width or not source_height:
        raise ValueError("A graphic source with dimensions is required.")
    if not isinstance(legible_scale, (int, float)) or legible_scale <= 0:
        raise ValueError("The graphic legible scale must be positive.")

    graphic_type = content.graphic_type(mimetype or "", kind or "", filename or "")
    if graphic_type is None:
        raise ValueError("A supported graphic type is required.")

    section_key = {
        "methods": "materials and methods",
        "further information": "additional information",
    }.get(section.casefold(), section.casefold())
    minimum_width = max(1, round(source_width * legible_scale))
    return await page.evaluate(
        """(data) => {
            const section = document.querySelector(`.content[data-section="${data.section_key}"]`);
            if (!section) return null;

            const graphic = document.createElement("span");
            graphic.className = "graphic";
            graphic.contentEditable = "false";
            graphic.draggable = true;
            graphic.dataset.sid = String(data.sid);
            graphic.dataset.type = data.type;
            graphic.dataset.placement = "center";
            graphic.dataset.width = String(data.minimum_width);
            graphic.style.width = `${data.minimum_width}px`;

            if (data.type === "math") {
                const math = document.createElement("span");
                math.className = "graphic-math";
                graphic.append(math);
            } else {
                const image = document.createElement("img");
                image.src = `/layout/source?sid=${data.sid}`;
                image.alt = data.filename || "Poster graphic";
                image.draggable = false;
                graphic.append(image);
            }

            section.innerHTML = data.text.replace("[[[G]]]", graphic.outerHTML);
            const inserted = section.querySelector(".graphic");
            if (!inserted) return null;

            const overflows = () => {
                const bounds = section.getBoundingClientRect();
                const eps = 0.75;
                const rect = inserted.getBoundingClientRect();
                const outside = rect.left < bounds.left - eps
                    || rect.top < bounds.top - eps
                    || rect.right > bounds.right + eps
                    || rect.bottom > bounds.bottom + eps;
                return outside
                    || section.scrollWidth > section.clientWidth + 1
                    || section.scrollHeight > section.clientHeight + 1;
            };

            const setWidth = width => {
                width = Math.max(1, Math.round(width));
                inserted.dataset.width = String(width);
                inserted.style.width = `${width}px`;
                return width;
            };

            let low = setWidth(data.minimum_width);
            if (overflows()) return low;

            let high = Math.max(low, Math.floor(Math.min(section.clientWidth, 10000)));
            let previous = low;
            for (let index = 0; index < 12; index++) {
                const midpoint = Math.round((low + high) / 2);
                if (midpoint === previous) break;
                setWidth(midpoint);
                if (overflows()) {
                    high = midpoint;
                } else {
                    previous = midpoint;
                    low = midpoint;
                }
            }
            return setWidth(previous);
        }""",
        {
            "section_key": section_key,
            "text": text_with_graphic,
            "sid": sid,
            "type": graphic_type,
            "filename": filename,
            "minimum_width": minimum_width,
        },
    )


def toggle_br_explosion(layout):
    # if layout['attributes']['explodebr'] is True then invert it.
    if 'explodebr' in layout['body'].get('class', ''):
        layout['body']['class'].remove('explodebr')
        return False

    layout['body'].setdefault('class', []).append('explodebr')
    return True


def is_square(aspect_ratio: float):
    return VERTICAL_ASPECT <= aspect_ratio <= HORIZONTAL_ASPECT
    
def is_horizontal(aspect_ratio: float):
    return aspect_ratio > HORIZONTAL_ASPECT

def is_vertical(aspect_ratio: float):
    return aspect_ratio < VERTICAL_ASPECT

def favor_horizontal(aspect_ratio: float):
    if is_horizontal(aspect_ratio):
        return 2

    if is_square(aspect_ratio):
        return 1

    return 0

def favor_vertical(aspect_ratio: float):
    if is_vertical(aspect_ratio):
        return 2

    if is_square(aspect_ratio):
        return 1

    return 0

def favor_square(aspect_ratio: float):
    if is_square(aspect_ratio):
        return 2
    
    return 1


def is_legible_at_scale(source: SourceRow, scale: float, image: bytes) -> bool:
    if source.width is None or source.height is None:
        raise ValueError("Source dimensions are required for legibility testing.")
    width_inches = source.width * scale / CSS_PX_PER_INCH
    height_inches = source.height * scale / CSS_PX_PER_INCH
    threshold = graphics.legibility_threshold() * 100
    score = visionlegibility.estimate_legibility(image, width_inches, height_inches)
    return score >= threshold

# Find a suitable graphic for a given poster section based on aspect ratio and other criteria.

async def find_suitable_graphic(
    uid: int | dict,
    pid: int | Page | str | None = None,
    page: Page | str | None = None,
    section: str | None = None,
    generate: str | None = None,
):
    # Handle the case where uid is a layout dictionary containing _uid, _pid, and _page.
    if isinstance(uid, dict):
        layout = uid
        section = pid if isinstance(pid, str) else section
        uid_value = layout["_uid"]
        pid_value = layout.get("_pid")
        page_value = layout["_page"]
        if not isinstance(uid_value, int) or not isinstance(pid_value, int):
            raise TypeError("uid and pid must be integers.")
        uid = uid_value
        pid = pid_value
        page = cast(Page | str, page_value)
    if not isinstance(pid, int):
        raise TypeError("pid must be an integer.")
    if page is None or section is None:
        raise TypeError("page and section are required.")
    if not hasattr(page, "evaluate"):
        raise TypeError("page must provide evaluate().")
    if not isinstance(uid, int):
        raise TypeError("uid must be an integer.")
    page = cast(Page, page)

    # Get the aspect ratio and contentdimensions of the section element on the page.   
    section_ar = await page.evaluate("""
(section) => { 
    const sectionElement = document.querySelector('#' + section);
    if (!sectionElement) return null;
    
    const style = getComputedStyle(sectionElement);
    const contentWidth  = sectionElement.clientWidth  - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
    const contentHeight = sectionElement.clientHeight - parseFloat(style.paddingTop)  - parseFloat(style.paddingBottom);

    return {
        aspect_ratio: contentWidth / contentHeight,
        width: contentWidth,
        height: contentHeight
    }
}
""", section.casefold())

    # Ensure that the section element was successfully found and has valid content dimensions.
    if section_ar is None:
        raise RuntimeError(f"Section '{section}' could not be found.")

    # Ensure that the section element has non-zero content dimensions.
    if section_ar["width"] <= 0 or section_ar["height"] <= 0:
        raise RuntimeError(f"Section '{section}' has no rendered content dimensions.")

    # Determine the ratio favoring type based on the section's aspect ratio.
    if is_square(section_ar["aspect_ratio"]):
        favor = FAVOR_SQUARE
    elif is_horizontal(section_ar["aspect_ratio"]):
        favor = FAVOR_HORIZONTAL
    else: # is_vertical(section_ar["aspect_ratio"]):
        favor = FAVOR_VERTICAL

    # Connect to the database and fetch suitable sources for the given poster, section, and user.
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn, conn.cursor(binary=True, row_factory=class_row(SourceRow)) as cur:
        cur.execute("""
SELECT s.*
  FROM source s JOIN poster p USING (pid)
 WHERE (s.kind IN ('svg', 'image', 'chart', 'table', 'diagram')
       OR s.kind IN ('png', 'gif', 'jpg', 'jpeg', 'bmp', 'tif', 'tiff', 'webp')
       OR s.mimetype LIKE 'image/%')
   AND s.pid = %s
   AND s.usable
   AND (s.kind = 'svg' OR s.complexity <= %s)
   AND s.legibility >= %s
   AND poster_access(p.uid, p.pid, %s, TRUE)
   AND NOT EXISTS (SELECT 1 FROM purchase b WHERE b.pid = p.pid)
""", (pid, graphics.complexity_threshold(), graphics.legibility_threshold(), uid))

        items = []
        kind_rank = -1
        # client = None

        # rank each graphic, favoring by kind and those that generally match the section's aspect ratio
        for source in cur.fetchall():
            # Determine the kind rank for the current graphic source based on its type.
            source_kind = source.kind.casefold() if isinstance(source.kind, str) else ""
            ranked_kind = "image" if source_kind in PIXEL_SOURCE_KINDS else source_kind
            kind_rank = SOURCE_TYPE.index(ranked_kind) * SOURCE_TYPE_SCALE if ranked_kind in SOURCE_TYPE else -1

            if kind_rank == -1:
                continue
            if source.width is None or source.height is None or source.width <= 0 or source.height <= 0:
                continue

            # Calculate the aspect ratio of the current source.
            aspect = (source.width or 0) / (source.height or 1)

            # Determine the favor rank based on the section's aspect ratio and the graphic source's aspect ratio.
            if favor == FAVOR_SQUARE:
                favor_rank = favor_square(aspect)
            elif favor == FAVOR_HORIZONTAL:
                favor_rank = favor_horizontal(aspect)
            else: # FAVOR_VERTICAL:
                favor_rank = favor_vertical(aspect)

            # Accumulate the ranked graphic source into the items list.
            items.append(RankedSource(
                source=source,
                kind=kind_rank,
                favor=favor_rank,
                score=kind_rank * SOURCE_TYPE_SCALE + favor_rank
            ))

        # Sort the items by their score in descending order to prioritize the highest-ranked graphic sources.
        items.sort(key=lambda x: x.score, reverse=True)

        # If no suitable items were found or the top-scoring item is below the acceptable score threshold: generate a new illustration(?)
        generated_preview = None
        if (not items or items[0].score <= ACCEPTABLE_SCORE_THRESHOLD) and generate:
            if not isinstance(pid, int):
                raise TypeError("pid is required to save a generated illustration.")
            general_source_content = (await content.store().source_text(uid, pid)).text
            # Retrieve the section content for prompting the generation of a new illustration.
            with conn.cursor(binary=True) as texts:
                texts.execute("""
SELECT t.content
  FROM poster p, section t
 WHERE t.which = %s
   AND t.pid = p.pid
   AND p.uid = %s
   AND p.pid = %s
""", ({"methods": "materials and methods"}.get(section.casefold(), section.casefold()), uid, pid))
                found = texts.fetchone()
                if not found or not general_source_content:
                    raise RuntimeError("Required source content not found.")
                section_content, = found

                # Generate a new illustration using the retrieved content and section aspect ratio.
                async with openai.AsyncOpenAI(timeout=120, max_retries=0) as client:
                    width_pixels = illustration.output_pixels_from_screen_pixels(
                        section_ar["width"] - GENERATED_IMAGE_INSET,
                        CSS_PIXELS_PER_INCH,
                    )
                    height_pixels = illustration.output_pixels_from_screen_pixels(
                        section_ar["height"] - GENERATED_IMAGE_INSET,
                        CSS_PIXELS_PER_INCH,
                    )
                    _, image = await illustration.generate_illustration(
                        client=client,
                        general_source_content=general_source_content,
                        section_name=section,
                        section_content=section_content,
                        style_reference=posters.Path("style_reference.png"),
                        width_pixels=width_pixels,
                        height_pixels=height_pixels,
                    )

                # Save the generated illustration to the content store and retrieve its source record.
                width, height, generated_preview = await run_in_threadpool(
                    source_processing.generated_svg_preview, image,
                )
                saved = await content.store().add_generated_svg(
                    uid, pid, image, width, height, generated_preview,
                )
                cur.execute("SELECT * FROM source WHERE sid = %s AND pid = %s", (saved.sid, pid))
                generated_source = cur.fetchone()
                if generated_source is None:
                    raise RuntimeError("Generated illustration source could not be found.")

                # Create a list of the one, generated illustration
                items = [RankedSource(source=generated_source, kind=0, favor=0, score=ACCEPTABLE_SCORE_THRESHOLD)]

        # try top-scoring candidate images (or image, if solo or generated)
        filtered = []
        for item in items:
            if not item.source.width or not item.source.height or item.source.width < 0 or item.source.height < 0:
                continue

            # Use a binary search to find the minimum legible scale for the image
            max_scale = min(section_ar["width"] / item.source.width, section_ar["height"] / item.source.height)
            lower, upper = 0.0, max_scale
            scale = max_scale
            best = None
            source_mimetype = getattr(item.source, "mimetype", "") or ""
            is_svg = (
                item.source.kind == "svg"
                or source_mimetype.casefold() == "image/svg+xml"
            )
            preview: bytes = b""
            if is_svg:
                if generated_preview is not None:
                    preview = generated_preview
                else:
                    data = await content.store().source_file(uid, item.source.sid)
                    if not data:
                        raise ValueError("Source file not found.")
                    preview = await run_in_threadpool(
                        upscaler._tool,
                        ["rsvg-convert", "--width", "2048", "--height", "2048",
                         "--keep-aspect-ratio", "--format", "png"],
                        data[0], "install librsvg",
                    )
            for _ in range(12):
                if is_svg:
                    legible = await run_in_threadpool(
                        is_legible_at_scale, item.source, scale, preview
                    )
                    if legible:
                        best = (item.source, scale)
                        upper = scale
                    else:
                        if scale == max_scale:
                            break
                        lower = scale
                    scale = (lower + upper) / 2
                    continue

                # Calculate the scaled dimensions of the image at the current scale
                scaled_height = item.source.height * scale
                scaled_width  = item.source.width  * scale

                # Is there an existing upscaled version that is the same size or larger than the scaled dimensions?
                cur.execute("""
SELECT *
  FROM source
 WHERE width >= %s
   AND height >= %s
   AND parent = %s
ORDER BY width DESC
""", (scaled_width, scaled_height, item.source.sid))
                existing = cur.fetchone()

                if existing:
                    data = await content.store().source_file(uid, existing.sid)
                    if not data:
                        raise ValueError("Source file not found.")
                    image = data[0]
                    showing = existing
                    legible = await run_in_threadpool(
                        is_legible_at_scale, item.source, scale, image
                    )
                else:
                    # Use Scott's up-scaler
                    data = await content.store().source_file(uid, item.source.sid)

                    if not data:
                        raise ValueError("Source file not found.")

                    upscaled = await run_in_threadpool(
                        upscaler.upscale, data=data[0],
                        scale=min(scale, upscaler.MAX_SCALE),
                        dpi=150,
                        method="swin2sr",
                        check=True,
                        strict=False,
                    )
                    image = upscaled.png
                    legible = await run_in_threadpool(
                        is_legible_at_scale, item.source, scale, image
                    )
                    showing = await content.store().add_upscaled(
                        uid, item.source.sid, data[0], image,
                        upscaled.size, upscaled.scale,
                    )
                if legible:
                    best = (showing, scale)
                    upper = scale
                else: # IF NOT LEGIBLE
                    if scale == max_scale:
                        break
                    lower = scale
                scale = (lower + upper) / 2

            if best is not None:
                filtered.append(best)

    return filtered or None

    
def adjust_critical_section(layout, section: str):
    pass


def adjust_regular_section(layout, section: str):
    pass



def adjust_optional_section(layout, section: str):
    pass




                # CAN THE SECTION'S CONTENT BE FURTHER SUMMARIZED BECAUSE OF THE IMAGE'S CONTRIBUTION TO UNDERSTANDING?
                # IF SO, USE THE FURTHER SUMMARIZED CONTENT IN SECTION

async def find_space(layout, section: str):
    return None



async def autofit(pid: int, page: Page | None = None, *, uid: int):
    # poster = await posters.store().get(uid, pid)

    async with (nullcontext(page) if page is not None else _poster_page(pid, uid=uid)) as context:
        layout_analysis = await analyze_layout(context)
        for critical_section in STANDARD_CRITICAL_SECTIONS:
            adjust_critical_section(context, critical_section)
        for regular_section in ['Introduction', 'Discussion', 'Conclusion']:
            adjust_regular_section(context, regular_section)
        for optional_section in ['Abstract', 'Acknowledgements', 'Literature Cited', 'Further Information']:
            adjust_optional_section(context, optional_section)
        return layout_analysis

async def autoposter(pid: int, *, uid: int):
    poster = await posters.store().get(uid, pid)
    if not poster:
        return False

    async with _poster_page(pid, uid=uid) as page:
        layout_analysis = await analyze_layout(page)
        layout_analysis["_uid"] = uid
        layout_analysis["_pid"] = pid
        layout_analysis["_page"] = page

        if wants_graphic(layout_analysis, 'results'):
            suitable_graphic = await find_suitable_graphic(layout_analysis, 'Results')
            if suitable_graphic:
                if ip := await find_insertion_point(page, 'Results', suitable_graphic[0][0]):
                    if ip["placement_recommended"]:
                        await insert_and_fit_graphic(
                            page,
                            "Results",
                            ip["text_with_graphic"],
                            suitable_graphic[0][0],
                            suitable_graphic[0][1],
                        )
                    else:
                        # Could not find a suitable insertion point
                        pass
                else:
                    # Could not find a suitable insertion point
                    pass
            else:
                # Could not find a suitable graphic
                pass

        if wants_graphic(layout_analysis, 'methods'):
            suitable_graphic = await find_suitable_graphic(layout_analysis, 'Methods')
            if suitable_graphic: # NOQA: SIM102
                if ip := await find_insertion_point(page, 'Methods', suitable_graphic[0][0]): # NOQA: SIM102
                    if ip["placement_recommended"]:
                        await insert_and_fit_graphic(
                            page,
                            "Methods",
                            ip["text_with_graphic"],
                            suitable_graphic[0][0],
                            suitable_graphic[0][1],
                        )
    await autofit(pid, uid=uid)

    return True
