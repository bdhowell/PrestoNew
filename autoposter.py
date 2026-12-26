"""
Autoposter module for analyzing page layout and determining suitable graphics.
"""

import asyncio
import base64
import json
import logging
import math
import os
import re
import time
from collections import namedtuple
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager, nullcontext
from dataclasses import dataclass
from html import unescape
from html.parser import HTMLParser
from typing import Any, cast

import openai
import psycopg
from fastapi import HTTPException
from lxml import html as dom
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
from POLO.poster_native_optimizer import NativeEvaluator, NativeSettings
from POLO.poster_optimizer import Options, PosterOptimizer
from POLO.poster_template_optimizer import DEFAULT_PRIORITIES, SizeRange

logger = logging.getLogger(__name__)
OptimizationEvents = Callable[[dict[str, Any]], Awaitable[None]]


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


@dataclass(frozen=True)
class _PhysicalGraphic:
    width: float
    height: float


FAVOR_SQUARE = 0
FAVOR_HORIZONTAL = 1
FAVOR_VERTICAL = 2

MIN_LEGIBLE_SCALE = 0.1
ACCEPTABLE_SCORE_THRESHOLD = 0.5

STANDARD_CRITICAL_SECTIONS = ['results','methods']

HORIZONTAL_ASPECT = 1.1
VERTICAL_ASPECT = 0.9

GRAPHIC_MINIMUM_HEIGHT = float(os.environ.get('GRAPHIC_MINIMUM_HEIGHT', '32.0'))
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
    *,
    image_url: str | None = None,
    physical_scale: float = 1.0,
    math_expressions: list[str] | None = None,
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
    if graphic_type == "math" and not math_expressions:
        raise ValueError("Math expressions are required to insert an equation graphic.")

    section_key = {
        "methods": "materials and methods",
        "further information": "additional information",
    }.get(section.casefold(), section.casefold())
    if not math.isfinite(physical_scale) or physical_scale <= 0:
        raise ValueError("The poster physical scale must be positive.")
    minimum_width = max(1, math.ceil(source_width * legible_scale / physical_scale))
    return await page.evaluate(
        """async (data) => {
            const section = document.querySelector(`.content[data-section="${data.section_key}"]`);
            if (!section) return null;

            const graphic = document.createElement("span");
            graphic.className = "graphic";
            graphic.dataset.autoposterInserted = "true";
            graphic.contentEditable = "false";
            graphic.draggable = true;
            graphic.dataset.sid = String(data.sid);
            graphic.dataset.type = data.type;
            graphic.dataset.placement = "center";
            graphic.dataset.width = String(data.minimum_width);
            graphic.style.width = `${data.minimum_width}px`;

            if (data.type === "math") {
                for (const expression of data.math_expressions) {
                    const math = document.createElement("span");
                    math.className = "graphic-math";
                    math.textContent = expression;
                    graphic.append(math);
                }
            } else {
                const image = document.createElement("img");
                image.src = data.image_url || `/layout/source?sid=${data.sid}`;
                image.alt = data.filename || "Poster graphic";
                image.draggable = false;
                graphic.append(image);
            }

            section.innerHTML = data.text.replace("[[[G]]]", graphic.outerHTML);
            const inserted = section.querySelector(".graphic[data-autoposter-inserted]");
            if (!inserted) return null;
            delete inserted.dataset.autoposterInserted;
            if (data.type === "math") {
                await MathJax.startup.promise;
                if (!await mathJaxSource.typeset(section)) throw new Error("Equation could not be rendered.");
            } else {
                await inserted.querySelector("img").decode();
            }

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
                if (data.type !== "math") {
                    const height = Math.max(1, Math.round(width / data.ratio));
                    inserted.dataset.height = String(height);
                    inserted.style.height = `${height}px`;
                }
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
            "ratio": source_width / source_height,
            **({"image_url": image_url} if image_url is not None else {}),
            **({"math_expressions": math_expressions} if math_expressions is not None else {}),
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


def is_legible_at_scale(source: SourceRow | _PhysicalGraphic, scale: float, image: bytes) -> bool:
    if source.width is None or source.height is None:
        raise ValueError("Source dimensions are required for legibility testing.")
    width_inches = source.width * scale / CSS_PX_PER_INCH
    height_inches = source.height * scale / CSS_PX_PER_INCH
    threshold = graphics.legibility_threshold() * 100
    score = visionlegibility.estimate_legibility(image, width_inches, height_inches)
    logger.info(">>>>>>>>>>>>>> Legibility score: %s, threshold: %s", score, threshold)
    return score >= threshold

# Find a suitable graphic for a given poster section based on aspect ratio and other criteria.

async def find_suitable_graphic(
    uid: int | dict,
    pid: int | Page | str | None = None,
    page: Page | str | None = None,
    section: str | None = None,
    generate: str | None = None,
    *,
    optimization: content.OptimizationSnapshot | None = None,
):
    logger.info("Finding suitable graphic for uid=%s, pid=%s, page=%s, section=%s", uid, pid, page, section)
    # Handle the case where uid is a layout dictionary containing _uid, _pid, and _page.
    if isinstance(uid, dict):
        layout = uid
        logger.info("Extracted layout from uid dictionary: %s", layout)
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
        logger.info("pid is not an integer: %s", pid)
        raise TypeError("pid must be an integer.")
    if page is None or section is None:
        logger.info("page or section is missing: page=%s, section=%s", page, section)
        raise TypeError("page and section are required.")
    if not hasattr(page, "evaluate"):
        logger.info("page does not provide evaluate(): %s", page)
        raise TypeError("page must provide evaluate().")
    if not isinstance(uid, int):
        logger.info("uid is not an integer: %s", uid)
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
        logger.info("Section element not found: %s", section)
        raise RuntimeError(f"Section '{section}' could not be found.")

    # Ensure that the section element has non-zero content dimensions.
    if section_ar["width"] <= 0 or section_ar["height"] <= 0:
        logger.info("Section has no rendered content dimensions: %s", section)
        raise RuntimeError(f"Section '{section}' has no rendered content dimensions.")

    physical_scale = await _physical_scale(page)
    if not math.isfinite(physical_scale) or physical_scale <= 0:
        raise ValueError("The poster physical scale must be positive.")
    if not math.isfinite(GRAPHIC_MINIMUM_HEIGHT) or GRAPHIC_MINIMUM_HEIGHT <= 0:
        raise ValueError("GRAPHIC_MINIMUM_HEIGHT must be positive.")
    if illustration.PRINT_IMAGE_DENSITY <= 0:
        raise ValueError("PRINTED_IMAGE_DENSITY must be positive.")
    minimum_height = GRAPHIC_MINIMUM_HEIGHT * CSS_PX_PER_INCH / illustration.PRINT_IMAGE_DENSITY

    # Determine the ratio favoring type based on the section's aspect ratio.
    if is_square(section_ar["aspect_ratio"]):
        logger.info("Section is square: %s", section)
        favor = FAVOR_SQUARE
    elif is_horizontal(section_ar["aspect_ratio"]):
        logger.info("Section is horizontal: %s", section)
        favor = FAVOR_HORIZONTAL
    else: # is_vertical(section_ar["aspect_ratio"]):
        logger.info("Section is vertical: %s", section)
        favor = FAVOR_VERTICAL

    # Connect to the database and fetch suitable sources for the given poster, section, and user.
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn, conn.cursor(binary=True, row_factory=class_row(SourceRow)) as cur:
        cur.execute("""
SELECT s.*
  FROM source s JOIN poster p USING (pid)
 WHERE (s.kind IN ('svg', 'image', 'chart', 'table', 'diagram')
       OR s.kind IN ('png', 'gif', 'jpg', 'jpeg', 'bmp', 'tif', 'tiff', 'webp')
       OR s.mimetype LIKE 'image/%%')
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
        logger.info("Starting to rank graphics for section: %s", section)
        for source in cur.fetchall():
            logger.info("Evaluating source: %s", source.sid)
            # Determine the kind rank for the current graphic source based on its type.
            source_kind = source.kind.casefold() if isinstance(source.kind, str) else ""
            logger.info("Source kind: %s", source_kind)
            ranked_kind = "image" if source_kind in PIXEL_SOURCE_KINDS else source_kind
            logger.info("Ranked kind: %s", ranked_kind)
            kind_rank = SOURCE_TYPE.index(ranked_kind) * SOURCE_TYPE_SCALE if ranked_kind in SOURCE_TYPE else -1
            logger.info("Kind rank: %s", kind_rank)

            if kind_rank == -1:
                continue
            if source.width is None or source.height is None or source.width <= 0 or source.height <= 0:
                continue

            # Calculate the aspect ratio of the current source.
            aspect = (source.width or 0) / (source.height or 1)
            logger.info("Source aspect ratio: %s", aspect)

            # Determine the favor rank based on the section's aspect ratio and the graphic source's aspect ratio.
            if favor == FAVOR_SQUARE:
                favor_rank = favor_square(aspect)
            elif favor == FAVOR_HORIZONTAL:
                favor_rank = favor_horizontal(aspect)
            else: # FAVOR_VERTICAL:
                favor_rank = favor_vertical(aspect)
            logger.info("Favor rank: %s", favor_rank)

            # Accumulate the ranked graphic source into the items list.
            items.append(RankedSource(
                source=source,
                kind=kind_rank,
                favor=favor_rank,
                score=kind_rank * SOURCE_TYPE_SCALE + favor_rank
            ))

        # Sort the items by their score in descending order to prioritize the highest-ranked graphic sources.
        logger.info("Sorting items by score in descending order.")
        items.sort(key=lambda x: x.score, reverse=True)

        # If no suitable items were found or the top-scoring item is below the acceptable score threshold: generate a new illustration(?)
        generated_preview = None
        if (not items or items[0].score <= ACCEPTABLE_SCORE_THRESHOLD) and generate:
            logger.info("Generating new illustration for section: %s", section)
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
        logger.info("Filtering items for section: %s", section)
        for item in items:
            if not item.source.width or not item.source.height or item.source.width < 0 or item.source.height < 0:
                logger.info("Skipping item due to invalid dimensions: %s", item.source.sid)
                continue

            logger.info("Calculating minimum legible scale for item: %s", item.source.sid)
            max_scale = physical_scale * min(
                section_ar["width"] / item.source.width,
                section_ar["height"] / item.source.height,
            )
            min_scale = minimum_height / item.source.height
            if max_scale < min_scale:
                logger.info("Skipping item below minimum physical height: %s", item.source.sid)
                continue
            scale = max_scale
            best = None
            source_mimetype = getattr(item.source, "mimetype", "") or ""
            is_svg = (
                item.source.kind == "svg"
                or source_mimetype.casefold() == "image/svg+xml"
            )
            preview: bytes = b""
            if is_svg:
                logger.info("Item is SVG: %s", item.source.sid)
                if generated_preview is not None:
                    logger.info("Using generated preview for item: %s", item.source.sid)
                    preview = generated_preview
                else:
                    logger.info("Generating preview for SVG item: %s", item.source.sid)
                    data = await content.store().source_file(uid, item.source.sid)
                    if not data:
                        raise ValueError("Source file not found.")
                    preview = await run_in_threadpool(
                        upscaler._tool,
                        ["rsvg-convert", "--width", "2048", "--height", "2048",
                         "--keep-aspect-ratio", "--format", "png"],
                        data[0], "install librsvg",
                    )
                logger.info("Preview generated for SVG item: %s", item.source.sid)
            while True:
                logger.info("Evaluating legibility for item: %s at scale: %s", item.source.sid, scale)
                if is_svg:
                    legible = await run_in_threadpool(
                        is_legible_at_scale, item.source, scale, preview
                    )
                    showing = item.source
                else:
                    logger.info("Calculating scaled dimensions for item: %s at scale: %s", item.source.sid, scale)
                    scaled_height = item.source.height * scale
                    scaled_width = item.source.width * scale
                    logger.info("Checking for existing upscaled version for item: %s at scale: %s", item.source.sid, scale)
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
                        logger.info("Found existing upscaled version for item: %s at scale: %s", item.source.sid, scale)
                        data = await content.store().source_file(uid, existing.sid)
                        if not data:
                            raise ValueError("Source file not found.")
                        showing = existing
                        legible = await run_in_threadpool(
                            is_legible_at_scale, item.source, scale, data[0]
                        )
                    else:
                        logger.info("No existing upscaled version found for item: %s at scale: %s", item.source.sid, scale)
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
                        legible = await run_in_threadpool(
                            is_legible_at_scale, item.source, scale, upscaled.png
                        )
                        if not legible:
                            break
                        showing = await content.store().add_upscaled(
                            uid, item.source.sid, data[0], upscaled.png,
                            upscaled.size, upscaled.scale, optimization=optimization,
                        )
                if not legible:
                    break
                if showing.width is None or showing.width <= 0:
                    raise ValueError("Selected graphic dimensions are invalid.")
                best = (showing, scale * item.source.width / showing.width)
                if scale <= min_scale:
                    break
                scale = max(min_scale, scale / 2)

            if best is not None:
                filtered.append(best)

    return filtered or None


class _OptimizerPage:
    """Run async Playwright on its owning loop while POLO searches in a worker."""

    def __init__(self, page: Page):
        self.page = page
        self.loop = asyncio.get_running_loop()
        self.deadline = time.monotonic() + 120

    def evaluate(self, expression: str, arg: Any = None) -> Any:
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Poster optimization exceeded its 120-second deadline.")
        future = asyncio.run_coroutine_threadsafe(self.page.evaluate(expression, arg), self.loop)
        try:
            return future.result(timeout=remaining)
        except TimeoutError:
            future.cancel()
            raise


_active_optimizations: set[int] = set()


@asynccontextmanager
async def _optimization_run(pid: int):
    if pid in _active_optimizations:
        raise HTTPException(409, "This poster is already being optimized.")
    _active_optimizations.add(pid)
    try:
        yield
    finally:
        _active_optimizations.remove(pid)


async def _physical_scale(page: Page) -> float:
    return await page.evaluate("""() =>
        new DOMMatrixReadOnly(getComputedStyle(document.getElementById('poster-content')).transform).a
    """)


async def _graphic_data_url(uid: int, pid: int, graphic) -> str:
    sid = graphic.get("sid") if isinstance(graphic, dict) else graphic.sid
    if type(sid) is not int or sid <= 0:
        raise ValueError("A graphic source ID is required.")
    asset = await content.store().graphic_source(uid, pid, sid)
    if asset is None:
        raise ValueError(f"Graphic source {sid} is unavailable.")
    return f"data:{asset[1]};base64,{base64.b64encode(asset[0]).decode('ascii')}"


async def _graphic_preview_data(page: Page, uid: int, pid: int, graphic) -> dict:
    def value(key):
        return graphic.get(key) if isinstance(graphic, dict) else getattr(graphic, key, "")

    if content.graphic_type(value("mimetype") or "", value("kind") or "", value("filename") or "") != "math":
        return {"image_url": await _graphic_data_url(uid, pid, graphic)}
    sources = await content.store().graphic_sources(uid, pid)
    source = next((source for source in sources if source.sid == value("sid")), None)
    if source is None or not source.math_expressions:
        raise ValueError("The selected equation graphic has no canonical expressions.")
    if not await page.evaluate("() => Boolean(window.MathJax?.typesetPromise)"):
        await page.add_script_tag(url="https://cdn.jsdelivr.net/npm/mathjax@3.2.2/es5/tex-chtml.js")
    return {"math_expressions": [rf"\[{expression}\]" for expression in source.math_expressions]}


async def _optimization_settings(evaluator: NativeEvaluator, *, uid: int, pid: int):
    description = await run_in_threadpool(evaluator.discover)
    images = {}
    for image in description["graphics"]:
        width = image["width"]
        if image["fixed"]:
            images[image["id"]] = SizeRange(width, width, width, 1, 1)
            continue
        match = re.fullmatch(r".+/sid:([1-9][0-9]*)", image["id"])
        if match is None:
            raise ValueError(f"Graphic {image['id']} has no canonical source identity.")
        asset = await content.store().graphic_source(uid, pid, int(match[1]))
        if asset is None:
            raise ValueError(f"Graphic source {match[1]} is unavailable.")
        if asset[1] == "image/svg+xml":
            _, _, preview = await run_in_threadpool(source_processing.generated_svg_preview, asset[0])
            asset = (preview, "image/png")
        ratio = image["ratio"]
        if not math.isfinite(ratio) or ratio <= 0 or not math.isfinite(width) or width <= 0:
            raise ValueError(f"Graphic {image['id']} has invalid dimensions.")
        maximum = min(10000 * description["scale"], 10000 * description["scale"] * ratio,
                      description["poster_width"], description["poster_height"] * ratio)
        if not math.isfinite(maximum) or maximum <= 0:
            raise ValueError("Poster dimensions are invalid.")
        source = _PhysicalGraphic(maximum, maximum / image["ratio"])
        simulated_width = maximum / CSS_PX_PER_INCH * visionlegibility.PERCEPTUAL_PPI
        simulated_height = simulated_width / ratio
        if not all(math.isfinite(value) and value > 0 for value in (simulated_width, simulated_height)):
            raise ValueError(f"Graphic {image['id']} has invalid simulation dimensions.")
        pixel_limit = visionlegibility.MAX_SIMULATED_PIXELS
        simulation_scale = min(1.0, pixel_limit / simulated_width, pixel_limit / simulated_height,
                               math.sqrt(pixel_limit / simulated_width / simulated_height))
        if simulation_scale < 1:
            simulation_scale = math.nextafter(simulation_scale, 0)
        testable_maximum = maximum * simulation_scale
        if testable_maximum <= 0:
            raise ValueError(f"Graphic {image['id']} cannot be simulated at a valid size.")
        low, high = 0.0, min(width, testable_maximum)
        while not await run_in_threadpool(is_legible_at_scale, source, high / maximum, asset[0]):
            if high == testable_maximum:
                if simulation_scale < 1:
                    raise ValueError(
                        f"Graphic {image['id']} is not legible within the simulation size limit; "
                        "its maximum poster size could not be tested."
                    )
                raise ValueError(f"Graphic {image['id']} is not legible at its maximum size.")
            low, high = high, min(testable_maximum, high * 2)
        for _ in range(14):
            if high - low <= 1:
                break
            middle = (low + high) / 2
            if await run_in_threadpool(is_legible_at_scale, source, middle / maximum, asset[0]):
                high = middle
            else:
                low = middle
        images[image["id"]] = SizeRange(high, min(maximum, high * 1.25), maximum, 32, 1)

    def font_range(key):
        base = description["fonts"][key]["base"]
        return SizeRange(base * .75, base * 1.10, base * 1.25, base * .04, base * .01)

    priorities = dict(DEFAULT_PRIORITIES)
    for section in description["sections"]:
        if section not in priorities:
            priorities[section] = max(priorities.values()) + 1
    if "information" in description["sections"]:
        priorities["information"] = max(priorities.values()) + 1
    return NativeSettings(
        font_range("body_font"), font_range("title_font"), font_range("author_font"),
        images=images, priorities=priorities,
    )


async def _preview_sections(page: Page) -> dict[str, str]:
    return await page.evaluate("""() => Object.fromEntries(
        [...document.querySelectorAll('#layout .content[data-section]')].map(element => [
            element.dataset.section,
            window.mathJaxSource ? mathJaxSource.serialize(element) : element.innerHTML
        ]))""")


def _optimized_sections(
    sections: dict[str, str], patch: dict, section_names: dict[str, str], sources,
    *, changed: set[str] | None = None,
) -> dict[str, str]:
    documents = {}
    for graphic in patch["graphics"]:
        which = section_names[graphic["section"]]
        if which not in documents:
            documents[which] = dom.fragment_fromstring(sections[which], create_parent="div")
        matches = documents[which].xpath(
            './/*[contains(concat(" ", normalize-space(@class), " "), " graphic ") '
            'and @data-sid=$sid]', sid=graphic["sid"],
        )
        if len(matches) != 1:
            raise ValueError("An optimized graphic must match exactly one canonical graphic.")
        node = matches[0]
        for dimension in ("width", "height"):
            value = graphic[dimension]
            if type(value) is not int or not 1 <= value <= 10000:
                raise ValueError("An optimized graphic dimension is invalid.")
            node.set(f"data-{dimension}", str(value))
        node.set("style", f"width:{graphic['width']}px;height:{graphic['height']}px")
    updated = dict(sections)
    for which, document in documents.items():
        updated[which] = (document.text or "") + "".join(
            dom.tostring(child, encoding="unicode", method="html") for child in document
        )
    return {
        which: graphics.clean_section(value, sources=sources, section=which)
        for which, value in updated.items() if which in documents or which in (changed or set())
    }


async def autofit(
    pid: int, page: Page | None = None, *, uid: int,
    settings: NativeSettings | None = None, options: Options | None = None,
    snapshot: str | None = None,
    on_event: OptimizationEvents | None = None,
):
    """Optimize an isolated preview and atomically persist a feasible native patch."""
    logger.info("Starting autofit optimization for pid: %s, uid: %s", pid, uid)
    store = posters.store()
    snapshot = snapshot or await store.optimization_snapshot(uid, pid)
    if snapshot is None:
        raise HTTPException(409, "This poster cannot be optimized or can no longer be edited.")
    async with _optimization_run(pid), (
        nullcontext(page) if page is not None else _poster_page(pid, uid=uid, optimizer_preview=True)
    ) as context:
        if not await context.evaluate("""() => document.body.dataset.optimizerPreview === 'true'
            && document.body.dataset.printRender === 'true'"""):
            raise ValueError("Optimization requires an isolated optimizer preview.")
        sections = await _preview_sections(context)
        original, _ = await store.content(uid, pid)
        original = dict(original)
        logger.info("Retrieved original content for pid: %s, uid: %s", pid, uid)
        metadata = await context.evaluate("""() => ({
            template: document.getElementById('layout').dataset.template,
            geometry: JSON.parse(document.getElementById('layout').dataset.initialGeometry),
            baseline: window.posterOptimizationContent,
            sections: Object.fromEntries([...document.querySelectorAll('#layout .section')]
                .map(section => [section.id, section.querySelector('.content').dataset.section]))
        })""")
        logger.info("Retrieved metadata for pid: %s, uid: %s", pid, uid)
        if await store.optimization_snapshot(uid, pid) != snapshot:
            raise HTTPException(409, "The poster changed before optimization. Retry with a fresh layout.")
        if metadata.get("baseline") is None:
            raise ValueError("Optimizer preview has no original content snapshot.")
        changed = {which for which, value in sections.items() if value != metadata["baseline"].get(which)}
        canonical = dict(original)
        canonical.update({which: sections[which] for which in changed})
        logger.info("Updated canonical content for changed sections for pid: %s, uid: %s", pid, uid)
        evaluator = NativeEvaluator(_OptimizerPage(context))
        if on_event is not None:
            await on_event({"type": "progress", "stage": "legibility"})
        logger.info("Starting legibility evaluation for pid: %s, uid: %s", pid, uid)
        settings = settings or await _optimization_settings(evaluator, uid=uid, pid=pid)

        def search():
            problem = evaluator.build_problem(settings)
            result = PosterOptimizer(options or Options(max_evaluations=350, max_coupled_pairs=24)).optimize(problem)
            evaluator(result.values)
            return {
                "feasible": result.feasible, "score": result.score,
                "violations": dict(result.violations),
                "section_utilities": dict(result.section_utilities),
                "priority_weights": dict(result.priority_weights),
                "evaluations": result.evaluations, "termination": result.termination,
                "patch": evaluator.export_layout() if result.feasible else None,
            }

        if on_event is not None:
            await on_event({"type": "progress", "stage": "search"})
        logger.info("Starting search for optimal layout for pid: %s, uid: %s", pid, uid)
        result = await run_in_threadpool(search)
        result["saved"] = False
        if not result["feasible"]:
            logger.warning("No feasible optimization for poster %s: %s", pid, result["violations"])
            logger.info("Ending search for optimal layout for pid: %s, uid: %s", pid, uid)
            return result
        patch = result["patch"]
        if on_event is not None:
            await on_event({"type": "progress", "stage": "save"})
        sources = await content.store().graphic_sources(uid, pid)
        logger.info("Applying optimized sections for pid: %s, uid: %s", pid, uid)
        updated = _optimized_sections(canonical, patch, metadata["sections"], sources, changed=changed)
        saved = await store.save_optimization(
            uid, pid, metadata["template"], snapshot,
            sizing=posters.LayoutSizing.model_validate(patch["sizing"]),
            fonts=posters.FontSizing.model_validate(patch["font_sizing"]),
            geometry=posters.LayoutGeometry.model_validate(metadata["geometry"]),
            sections={which: value for which, value in updated.items() if value != original.get(which, "")},
        )
        if not saved:
            raise HTTPException(409, "The poster changed during optimization. No optimization was saved.")
        logger.info("Optimization saved for pid: %s, uid: %s", pid, uid)
        result["saved"] = True
        return result

async def autoposter(pid: int, *, uid: int, on_event: OptimizationEvents | None = None):
    logger.info("Starting autoposter for pid: %s, uid: %s", pid, uid)
    if on_event is not None:
        await on_event({"type": "progress", "stage": "preview"})
    poster = await posters.store().get(uid, pid)
    if not poster:
        logger.warning("Poster not found for pid: %s, uid: %s", pid, uid)
        raise HTTPException(404, "Poster not found.")

    snapshot = await posters.store().optimization_snapshot(uid, pid)
    if snapshot is None:
        logger.warning("Optimization snapshot not found for pid: %s, uid: %s", pid, uid)
        raise HTTPException(409, "This poster can no longer be edited.")
    optimization = content.OptimizationSnapshot(pid, snapshot)
    async with _poster_page(pid, uid=uid, optimizer_preview=True) as page:
        if on_event is not None:
            await on_event({"type": "progress", "stage": "graphics"})
        layout_analysis = await analyze_layout(page)
        layout_analysis["_uid"] = uid
        layout_analysis["_pid"] = pid
        layout_analysis["_page"] = page
        logger.info("Analyzed layout for pid: %s, uid: %s", pid, uid)

        for section in ("Results", "Methods"):
            if not wants_graphic(layout_analysis, section.casefold()):
                continue
            logger.info("Wants graphic for '%s' section for pid: %s, uid: %s", section, pid, uid)
            try:
                suitable_graphic = await find_suitable_graphic(
                    layout_analysis, section, optimization=optimization,
                )
            except content.OptimizationConflictError as error:
                raise HTTPException(409, str(error)) from error
            if not suitable_graphic:
                logger.warning("Could not find a suitable graphic for '%s' section for pid: %s, uid: %s", section, pid, uid)
                continue
            else:
                logger.info("####################### Found suitable graphic %s for '%s' section for pid: %s, uid: %s", suitable_graphic[0][0].get("sid") if isinstance(suitable_graphic[0][0], dict) else getattr(suitable_graphic[0][0], "sid", None), section, pid, uid)

            for index, (candidate, scale) in enumerate(suitable_graphic):
                sid = candidate.get("sid") if isinstance(candidate, dict) else getattr(candidate, "sid", None)
                logger.info(
                    "Graphic candidate pid=%s uid=%s section=%s sid=%s scale=%s selected=%s",
                    pid, uid, section, sid, scale, index == 0,
                )
            graphic, scale = suitable_graphic[0]
            sid = graphic.get("sid") if isinstance(graphic, dict) else getattr(graphic, "sid", None)
            ip = await find_insertion_point(page, section, graphic)
            if not ip:
                logger.warning("Graphic pid=%s uid=%s section=%s sid=%s placement result unavailable", pid, uid, section, sid)
                continue
            scores = [
                {"boundary_id": candidate["boundary_id"], "score": candidate["score"]}
                for candidate in ip.get("candidates", [])
            ]
            logger.info(
                "Graphic placement pid=%s uid=%s section=%s sid=%s recommended=%s preferred_boundary=%s scores=%s",
                pid, uid, section, sid, ip["placement_recommended"], ip.get("preferred_boundary"), scores,
            )
            if not ip["placement_recommended"]:
                logger.warning("Could not find a suitable insertion point for '%s' section for pid: %s, uid: %s", section, pid, uid)
                continue
            width = await insert_and_fit_graphic(
                page,
                section,
                ip["text_with_graphic"],
                graphic,
                scale,
                physical_scale=await _physical_scale(page),
                **await _graphic_preview_data(page, uid, pid, graphic),
            )
            if width is None:
                logger.warning("Graphic pid=%s uid=%s section=%s sid=%s insertion failed", pid, uid, section, sid)
            else:
                logger.info("Graphic fitted pid=%s uid=%s section=%s sid=%s width=%s", pid, uid, section, sid, width)
        result = await autofit(pid, page, uid=uid, snapshot=optimization.fingerprint, on_event=on_event)

    if on_event is not None:
        await on_event({
            "type": "complete",
            **{key: result[key] for key in ("feasible", "saved", "violations", "evaluations", "termination")},
        })
    return result["feasible"]
