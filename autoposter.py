import os
import json
import re
from dataclasses import dataclass
from html import unescape
from html.parser import HTMLParser

import openai

import posters

from magic import Page, _poster_page


# state constants

FONT_SIZE_GROWING = 1
FONT_SIZE_SHRINKING = 2

LINE_SPACING_INCREASING = 3
LINE_SPACING_DECREASING = 4

SENTENCE_SEPARATION_INCREASING = 5
SENTENCE_SEPARATION_DECREASING = 6

BR_DISPLAY_BLOCK = 7
BR_SPACING_INCREASING = 8
BR_SPACING_DECREASING = 9

RESULTS_GRAPHIC_GROWING = 10
RESULTS_GRAPHIC_SHRINKING = 11

METHODS_GRAPHIC_GROWING = 12
METHODS_GRAPHIC_SHRINKING = 13

STANDARD_CRITICAL_SECTIONS = ['results','methods']

CRITICAL_SECTIONS = {
    'alternate' : ['results'],
    'arena' : STANDARD_CRITICAL_SECTIONS,
    'center' : STANDARD_CRITICAL_SECTIONS,
    'vertical' : STANDARD_CRITICAL_SECTIONS
}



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

    return graphical_percentage < float(os.getenv('GRAPHIC_THRESHOLD', 30))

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
        self.structural_boundaries: list[tuple[int, int, str]] = []
        self.list_boundaries: list[tuple[int, int, bool]] = []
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
            else:
                self._boundary(end, kind, True)
        elif tag in ("ol", "ul"):
            self.list_boundaries.append((len(self.characters), self._offset(), False))

    def handle_startendtag(self, tag, attrs):
        if self.atomic_tag:
            return
        self.handle_starttag(tag, attrs)
        if self.atomic_tag == tag:
            self.atomic_tag = None
            self.atomic_depth = 0
            self._append("\ufffc", self._offset() + len(self.get_starttag_text()))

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
            kind = "list-item" if tag == "li" else "paragraph"
            self.structural_boundaries.append((len(self.characters), end, kind))
            self._boundary(end, kind)
        elif tag in ("ol", "ul"):
            self.list_boundaries.append((len(self.characters), end, True))
            self._boundary(end, "list")


_INLINE_CLOSING_TAG = re.compile(
    r"</(?:a|abbr|b|cite|code|em|i|mark|s|small|span|strong|sub|sup|u)\s*>",
    re.IGNORECASE,
)
_BREAK_TAG = re.compile(r"<br\b[^>]*>", re.IGNORECASE)


class _BreakParser(HTMLParser):
    def handle_starttag(self, tag, attrs):
        self.kind = _break_kind(attrs)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)


def _existing_break_after(html: str, offset: int, kind: str) -> tuple[int | None, int]:
    position = offset
    while True:
        remaining = html[position:]
        position += len(remaining) - len(remaining.lstrip())
        closing = _INLINE_CLOSING_TAG.match(html, position)
        if not closing:
            break
        position = closing.end()
    insertion_offset = offset
    while existing := _BREAK_TAG.match(html, position):
        parser = _BreakParser()
        parser.feed(existing.group())
        if getattr(parser, "kind", None) == kind:
            return existing.end(), insertion_offset
        insertion_offset = existing.end()
        position = insertion_offset
        position += len(html[position:]) - len(html[position:].lstrip())
    return None, insertion_offset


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
    covered_structural_offsets: set[int] = set()

    def add_boundary(offset: int, kind: str, boundary_id: str, existing: bool = False):
        if kind == "sentence":
            offset = _after_inline_closings(html, offset)
        if existing:
            existing_end, insertion_offset = offset, offset
        else:
            existing_end, insertion_offset = _existing_break_after(html, offset, kind)
        if existing_end is not None:
            additions.append((existing_end, "", boundary_id))
        else:
            additions.append((offset if kind == "sentence" else insertion_offset, f'<br class="{kind}">', boundary_id))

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
            add_boundary(parser.ends[paragraph_offset + sentence_end - 1], "sentence", boundary_id)

        boundary_id = f"B{len(candidates) + 1}"
        paragraph_end = paragraph_offset + len(paragraph)
        parsed_paragraph["boundary_id"] = boundary_id
        parsed_paragraph["character_end"] = paragraph_end
        paragraphs.append(parsed_paragraph)
        separator = parser.boundaries.get(paragraph_match.end())
        boundary_offset, boundary_type, existing = (
            separator if separator else (_after_inline_closings(html, parser.ends[paragraph_end - 1]), "paragraph", False)
        )
        candidate = {
            "boundary_id": boundary_id,
            "boundary_type": boundary_type,
            "character_offset": paragraph_end,
            "paragraph_index": paragraph_index,
            "context": paragraph,
        }
        candidates.append(candidate)
        labels.append((paragraph_end, f" [{boundary_id}:{boundary_type}]"))
        add_boundary(boundary_offset, boundary_type, boundary_id, existing)
        if separator and not existing:
            covered_structural_offsets.add(boundary_offset)

    for text_offset, html_offset, boundary_type in parser.structural_boundaries:
        if html_offset in covered_structural_offsets:
            continue
        boundary_id = f"B{len(candidates) + 1}"
        candidates.append({
            "boundary_id": boundary_id,
            "boundary_type": boundary_type,
            "character_offset": text_offset,
            "context": "",
        })
        labels.append((text_offset, f" [{boundary_id}:{boundary_type}]"))
        add_boundary(html_offset, boundary_type, boundary_id)

    for text_offset, html_offset, is_end in parser.list_boundaries:
        boundary_id = f"B{len(candidates) + 1}"
        candidates.append({
            "boundary_id": boundary_id,
            "boundary_type": "list",
            "character_offset": text_offset,
            "context": "",
        })
        labels.append((text_offset, f" [{boundary_id}:list]"))
        if is_end:
            add_boundary(html_offset, "list", boundary_id)
        else:
            additions.append((html_offset, "", boundary_id))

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
sentence, paragraph, list-item, or list boundary. The labels are not text belonging to
the poster.

Score each candidate from 0 to 100 for:
1. Semantic proximity to the graphic.
2. Proximity to statements illustrated or supported by the graphic.
3. Preservation of narrative continuity.
4. Sufficient explanatory context before the graphic.
5. Comprehension value.
6. Paragraph boundaries over sentence boundaries when approximately equivalent.
7. Embedded list <ul>, <ol>, and table <table> boundaries, especially upper boundaries, over sentence and paragraph boundaries when approximately equivalent.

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

    content = [{"type": "input_text", "text": json.dumps(source, ensure_ascii=False)}]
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
                        "boundary_type": {"type": "string", "enum": ["sentence", "paragraph", "list-item", "list"]},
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
    async with openai.AsyncOpenAI(timeout=120, max_retries=0) as client:
        response = await client.responses.create(
            model=model,
            instructions=placement_prompt,
            input=[{"role": "user", "content": content}],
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


def adjust_critical_section(layout, section: str):
    pass


def adjust_regular_section(layout, section: str):
    pass



def adjust_optional_section(layout, section: str):
    pass


def toggle_br_explosion(layout):
    # if layout['attributes']['explodebr'] is True then invert it.
    if 'explodebr' in layout['body'].get('class', ''):
        layout['body']['class'].remove('explodebr')
        return False

    layout['body'].setdefault('class', []).append('explodebr')
    return True

def find_suitable_graphic(layout, section: str):
    return None





async def autofit(pid: int, page: Page | None = None, *, uid: int):
    poster = await posters.store().get(uid, pid)

    from contextlib import nullcontext

    async with (nullcontext(page) if page is not None else _poster_page(pid, uid=uid)) as page:
        layout_analysis = await analyze_layout(page)
        for critical_section in STANDARD_CRITICAL_SECTIONS:
            adjust_critical_section(page, critical_section)
        for regular_section in ['Introduction', 'Discussion', 'Conclusion']:
            adjust_regular_section(layout_analysis, regular_section)
        for optional_section in ['Abstract', 'Acknowledgements', 'Literature Cited', 'Further Information']:
            adjust_optional_section(layout_analysis, optional_section)
        return layout_analysis


async def autoposter(pid: int, *, uid: int):
    poster = await posters.store().get(uid, pid)
    if not poster:
        return False

    async with _poster_page(pid, uid=uid) as page:
        layout_analysis = await analyze_layout(page)

        if wants_graphic(layout_analysis, 'results'):
            suitable_graphic = find_suitable_graphic(layout_analysis, 'Results')
            if suitable_graphic:
                if ip := await find_insertion_point(page, 'Results', suitable_graphic):
                    if ip["placement_recommended"]:
                        # INSERT THE GRAPHIC HERE
                        # ENLARGE THE GRAPHIC ACCORDING TO THE EXISTING LIMITS
                        pass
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
            suitable_graphic = find_suitable_graphic(layout_analysis, 'Methods')
            if suitable_graphic:
                await find_insertion_point(page, 'Methods', suitable_graphic)
    await autofit(pid, uid=uid)

    return True
