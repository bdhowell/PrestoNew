"""Browser-measured typography for poster headers."""

import math
import re
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit

import pypdfium2
from lxml import etree
from lxml import html as dom
from playwright.async_api import Page, Route, async_playwright

ROOT = Path(__file__).resolve().parent
STATIC_ROOT = ROOT / "static"
BALANCE_SCRIPT = (ROOT / "static/javascript/layout-balance.js").read_text()
AUTHOR_BALANCE_SCRIPT = (ROOT / "static/javascript/layout-authors.js").read_text()
THUMBNAIL_WIDTH = 640
THUMBNAIL_HEIGHT = 640
BLEED = 24  # CSS pixels: 0.25 inches at 96 pixels per inch
MARK_AREA = 24


async def balance_text_width(page: Page, selector: str) -> float:
    """Balance rendered line widths at CSS-pixel precision, returning a percentage.

    Keep the initial line count and minimize normalized line-width variance.
    The container must initially fill its available, centered layout slot.
    """
    await page.evaluate("""async () => {
        await document.fonts.ready;
        if (Array.from(document.fonts).some(font => font.status === "error")) {
            throw new Error("Poster fonts could not be loaded.");
        }
    }""")
    return await page.locator(selector).evaluate(BALANCE_SCRIPT)


async def balance_header_widths(rendered: str, width: float) -> dict[str, float]:
    """Measure a script-free header at the poster's physical CSS-pixel width."""
    document = dom.document_fromstring(rendered)
    for script in document.xpath("//script"):
        script.getparent().remove(script)
    body = document.find("body")
    if body is None:
        raise ValueError("Poster document has no body")
    headers = document.find_class("poster-header")
    if not headers:
        raise ValueError("Poster document has no header")
    header = headers[0]
    canvases = document.xpath('//*[@id="poster-canvas"]')
    header_parent = header.getparent()
    if header_parent is None:
        raise ValueError("Poster header has no parent")
    header_parent.remove(header)
    for child in list(body):
        body.remove(child)
    if canvases:
        canvas = dom.Element("div", attrib=dict(canvases[0].attrib))
        canvas.append(header)
        body.append(canvas)
    else:
        body.append(header)
    body.set("style", f"{body.get('style', '')}; width: {width}px")
    for image in body.xpath(".//img"):
        image.getparent().remove(image)
    for link in document.xpath("//link"):
        href = link.get("href", "")
        if link.get("rel") == "stylesheet" and href.startswith("/static/"):
            path = (ROOT / href.lstrip("/")).resolve()
            if not path.is_relative_to(ROOT / "static") or path.suffix != ".css":
                raise ValueError("Invalid poster stylesheet")
            style = dom.Element("style")
            style.text = path.read_text()
            link.getparent().replace(link, style)
        elif not (
            link.get("rel") == "stylesheet"
            and urlsplit(href).hostname == "fonts.googleapis.com"
        ):
            link.getparent().remove(link)

    async def assets_only(route: Route) -> None:
        url = urlsplit(route.request.url)
        if url.scheme == "https" and url.hostname in ("fonts.googleapis.com", "fonts.gstatic.com"):
            await route.continue_()
        else:
            await route.abort()

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        try:
            page = await browser.new_page(viewport={"width": round(width), "height": 900})
            await page.route("**/*", assets_only)
            await page.set_content(dom.tostring(document, encoding="unicode"), wait_until="load")
            if not await page.evaluate(
                "() => Array.from(document.querySelectorAll('link[rel=stylesheet]')).every(link => link.sheet)"
            ):
                raise ValueError("Poster font stylesheet could not be loaded")
            title_width = await balance_text_width(page, "#title")
            await page.add_script_tag(content=AUTHOR_BALANCE_SCRIPT)
            authors_width = await page.locator("#authors").evaluate(
                "element => window.balancePosterAuthors(element)"
            )
            return {"#title": title_width, "#authors": authors_width}
        finally:
            await browser.close()


async def poster_thumbnail(rendered: str, *, logo: str | None = None) -> bytes:
    """Contain a proportionally scaled poster on a contrasting square PNG."""
    document = dom.document_fromstring(rendered)
    if document.xpath('//*[@id="poster-canvas"]'):
        return await _render_poster(rendered, logo=logo, thumbnail=True)
    for link in document.xpath("//link[@rel='stylesheet']"):
        href = link.get("href", "")
        if href.startswith("/static/"):
            path = (ROOT / href.lstrip("/")).resolve()
            if not path.is_relative_to(ROOT / "static") or path.suffix != ".css":
                raise ValueError("Invalid poster stylesheet")
            style = etree.Element("style")
            style.text = path.read_text()
            link.getparent().replace(link, style)
        else:
            link.getparent().remove(link)

    body = document.find("body")
    if body is None:
        raise ValueError("Poster preview has no body")
    posters = document.xpath(
        ".//article[contains(concat(' ', normalize-space(@class), ' '), ' poster-document ')]"
    )
    poster = posters[0] if posters else None
    frame = dom.Element("div", id="thumbnail-frame")
    if poster is not None:
        poster.getparent().remove(poster)
        frame.append(poster)
    else:
        for child in list(body):
            body.remove(child)
            frame.append(child)
    for child in list(body):
        body.remove(child)
    body.append(frame)
    body.set("style", "margin: 0; width: 640px; height: 640px; overflow: hidden;")
    head = document.find("head")
    if head is None:
        head = dom.Element("head")
        document.insert(document.index(body), head)
    style = etree.SubElement(head, "style")
    style.text = """
        html, body { width: 640px; height: 640px; margin: 0; }
        #thumbnail-frame {
            position: relative; width: 640px; height: 640px; overflow: hidden;
            display: flex; align-items: center; justify-content: center;
            background: #d6d8da; color: #111;
        }
    """

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        try:
            page = await browser.new_page(
                viewport={"width": THUMBNAIL_WIDTH, "height": THUMBNAIL_HEIGHT},
                device_scale_factor=1,
            )
            await page.set_content(dom.tostring(document, encoding="unicode"), wait_until="load")
            await page.evaluate("""async () => {
                await document.fonts.ready;
                const frame = document.getElementById("thumbnail-frame");
                const poster = frame.querySelector(".poster-document");
                if (!poster) return;
                poster.style.position = "absolute";
                const scale = Math.min(
                    (frame.clientWidth - 24) / poster.offsetWidth,
                    (frame.clientHeight - 24) / poster.offsetHeight,
                );
                poster.style.transformOrigin = "top left";
                poster.style.transform = `scale(${scale})`;
                poster.style.left = `${(frame.clientWidth - poster.offsetWidth * scale) / 2}px`;
                poster.style.top = `${(frame.clientHeight - poster.offsetHeight * scale) / 2}px`;
            }""")
            return await page.locator("#thumbnail-frame").screenshot(type="png", animations="disabled")
        finally:
            await browser.close()


async def poster_pdf(rendered: str, *, logo: str | None = None) -> bytes:
    """Render the owner's saved poster layout as a single print-ready PDF page."""
    return await _render_poster(rendered, logo=logo)


async def _render_poster(
    rendered: str, *, logo: str | None = None, thumbnail: bool = False,
) -> bytes:
    document = dom.document_fromstring(rendered)
    canvases = document.xpath('//*[@id="poster-canvas"]')
    canvas = canvases[0] if canvases else None
    print_render = canvas is not None
    width: float | None = None
    height: float | None = None
    posters: list[etree._Element] = []
    if print_render:
        width, height = _editor_canvas_size(canvas)
        artwork_width = width if thumbnail else width + 2 * BLEED
        artwork_height = height if thumbnail else height + 2 * BLEED
        container = canvas
        while container.getparent() is not None and container.get("id") != "poster-container":
            container = container.getparent()
        if container.get("id") != "poster-container":
            raise ValueError("Poster layout has no printable container")
        stage = canvas
        while stage.getparent() is not None and stage.get("id") != "poster-stage":
            stage = stage.getparent()
        if stage.get("id") != "poster-stage" or stage.getparent() is not container:
            raise ValueError("Poster layout has no printable stage")
        body = document.find("body")
        if body is None:
            raise ValueError("Poster document has no body")
        for sibling in list(body):
            if sibling.get("id") != "poster-container":
                body.remove(sibling)
        for sibling in list(container):
            if sibling.get("id") != "poster-stage":
                sibling.getparent().remove(sibling)
        for sibling in list(stage):
            if sibling.get("id") != "poster-canvas":
                sibling.getparent().remove(sibling)
        body.set("data-print-render", "true")
        container.attrib["style"] = (
            f"display:block;width:{artwork_width}px;height:{artwork_height}px;overflow:hidden;"
            "background:var(--background-color,#fff)"
            + ("" if thumbnail else f";position:absolute;left:{MARK_AREA}px;top:{MARK_AREA}px")
        )
        stage.attrib["style"] = (
            f"position:relative;width:{artwork_width}px;height:{artwork_height}px;margin:0;overflow:hidden"
        )
        canvas.attrib["style"] = (
            f"{canvas.get('style', '')};width:{width}px;height:{height}px;"
            f"left:{0 if thumbnail else BLEED}px;top:{0 if thumbnail else BLEED}px;transform:none"
        )
        if logo is not None:
            for image in canvas.xpath('.//img[starts-with(@src, "/layout/logo")]'):
                image.set("src", logo)

    for link in document.xpath("//link[@rel='stylesheet']"):
        href = link.get("href", "")
        url = urlsplit(href)
        if url.scheme == "https" and url.hostname == "fonts.googleapis.com":
            continue
        if not href.startswith("/static/"):
            link.getparent().remove(link)
            continue
        path = (ROOT / href.lstrip("/")).resolve()
        if not path.is_relative_to(STATIC_ROOT) or path.suffix != ".css":
            raise ValueError("Invalid poster stylesheet")
        style = etree.Element("style")
        style.text = path.read_text()
        link.getparent().replace(link, style)

    if print_render:
        for script in document.xpath("//script"):
            src = script.get("src", "")
            if src == "/static/javascript/mathjax.js":
                script.text = (ROOT / "static/javascript/mathjax.js").read_text()
                del script.attrib["src"]
            elif src != "https://cdn.jsdelivr.net/npm/mathjax@3.2.2/es5/tex-chtml.js":
                script.getparent().remove(script)
        for name in ("layout-authors", "layout-geometry", "layout-resize"):
            script = etree.Element("script")
            script.text = (ROOT / f"static/javascript/{name}.js").read_text()
            document.find("body").append(script) # pyright: ignore
    else:
        posters = document.xpath(
            ".//article[contains(concat(' ', normalize-space(@class), ' '), ' poster-document ')]"
        )
        if not posters:
            raise ValueError("Poster document has no printable canvas")
        try:
            width, height = float(posters[0].get("data-width", "")), float(posters[0].get("data-height", ""))
        except ValueError:
            raise ValueError("Poster document has invalid print dimensions") from None
    if width is None or height is None or not all(
        math.isfinite(value) and value > 0 for value in (width, height)
    ):
        raise ValueError("Poster document has invalid print dimensions")

    if not thumbnail:
        if not print_render:
            poster = posters[0]
            bleed_background = etree.Element(
                "div",
                id="poster-bleed-background",
                style=(
                    f"position:absolute;left:{MARK_AREA}px;top:{MARK_AREA}px;"
                    f"width:{width + 2 * BLEED}px;height:{height + 2 * BLEED}px"
                ),
            )
            poster.addprevious(bleed_background)
            poster.set("style", (
                f"{poster.get('style', '')};position:absolute;left:{MARK_AREA + BLEED}px;"
                f"top:{MARK_AREA + BLEED}px;width:{width}px;height:{height}px"
            ))
        mark_offset = MARK_AREA + BLEED
        media_width = width + 2 * mark_offset
        media_height = height + 2 * mark_offset
        marks = dom.fragment_fromstring(
            f'<svg id="crop-marks" width="{media_width}" height="{media_height}" '
            'style="position:absolute;left:0;top:0;visibility:visible;pointer-events:none" '
            'xmlns="http://www.w3.org/2000/svg"></svg>'
        )
        for x in (mark_offset, mark_offset + width):
            for y1, y2 in ((0, MARK_AREA), (media_height - MARK_AREA, media_height)):
                etree.SubElement(marks, "line", x1=str(x), y1=str(y1), x2=str(x), y2=str(y2))
        for y in (mark_offset, mark_offset + height):
            for x1, x2 in ((0, MARK_AREA), (media_width - MARK_AREA, media_width)):
                etree.SubElement(marks, "line", x1=str(x1), y1=str(y), x2=str(x2), y2=str(y))
        marks.set("stroke", "black")
        marks.set("stroke-width", "1")
        body = document.find("body")
        if body is None:
            raise ValueError("Poster document has no body")
        body.append(marks)
    else:
        media_width, media_height = width, height

    head = document.find("head")
    if head is None:
        raise ValueError("Poster document has no head")
    page_style = etree.SubElement(head, "style")
    page_style.text = (
        f"@page {{ size: {media_width}px {media_height}px; margin: 0; }} "
        f"html, body {{ width: {media_width}px; height: {media_height}px; margin: 0; }}"
        + (
            " body { display: block; overflow: hidden; background: #fff; } "
            "#poster-container { flex: none; } "
            "body[data-print-render='true'] #poster-container, "
            "body[data-print-render='true'] #poster-container *, "
            "body[data-print-render='true'] #crop-marks, "
            "body[data-print-render='true'] #crop-marks * { visibility: visible; }"
            if print_render else ""
        )
    )

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        try:
            page = await browser.new_page(
                viewport={"width": round(media_width), "height": round(media_height)},
                device_scale_factor=1,
            )
            failed_assets: list[str] = []
            page.on("requestfailed", lambda request: failed_assets.append(request.url))
            page.on("response", lambda response: failed_assets.append(response.url) if not response.ok else None)
            await page.set_content(dom.tostring(document, encoding="unicode"), wait_until="load")
            if not await page.evaluate(
                "() => Array.from(document.querySelectorAll('link[rel=stylesheet]')).every(link => link.sheet)"
            ):
                raise ValueError("Poster font stylesheet could not be loaded")
            if print_render:
                await page.evaluate("() => window.posterSizingReady")
            await page.evaluate("""async () => {
                await document.fonts.ready;
                if (Array.from(document.fonts).some(font => font.status === "error")) {
                    throw new Error("Poster fonts could not be loaded.");
                }
                if (window.MathJax?.startup?.promise) await window.MathJax.startup.promise;
            }""")
            if not print_render and not thumbnail:
                await page.evaluate("""() => {
                    const poster = document.querySelector(".poster-document");
                    const background = document.getElementById("poster-bleed-background");
                    if (poster && background) {
                        background.style.background = getComputedStyle(poster).background;
                    }
                }""")
            if any(
                urlsplit(url).hostname in ("fonts.googleapis.com", "fonts.gstatic.com")
                for url in failed_assets
            ):
                raise ValueError("Poster fonts could not be loaded")
            if thumbnail:
                await page.evaluate("""() => {
                    const canvas = document.getElementById("poster-canvas");
                    const width = canvas.offsetWidth;
                    const height = canvas.offsetHeight;
                    const frame = document.createElement("div");
                    frame.id = "thumbnail-frame";
                    frame.style.cssText = "position:relative;width:640px;height:640px;"
                        + "overflow:hidden;background:#d6d8da";
                    frame.append(canvas);
                    document.body.replaceChildren(frame);
                    document.body.style.cssText = "display:block;width:640px;height:640px;margin:0";
                    const scale = Math.min(616 / width, 616 / height);
                    canvas.style.position = "absolute";
                    canvas.style.transformOrigin = "top left";
                    canvas.style.transform = `scale(${scale})`;
                    canvas.style.left = `${(640 - width * scale) / 2}px`;
                    canvas.style.top = `${(640 - height * scale) / 2}px`;
                }""")
                await page.set_viewport_size({"width": THUMBNAIL_WIDTH, "height": THUMBNAIL_HEIGHT})
                return await page.locator("#thumbnail-frame").screenshot(type="png", animations="disabled")
            pdf = await page.pdf(
                prefer_css_page_size=True, print_background=True,
                margin={"top": 0, "right": 0, "bottom": 0, "left": 0},
            )
            with pypdfium2.PdfDocument(pdf) as result:
                if len(result) != 1:
                    raise ValueError("Poster PDF must contain exactly one page")
                pdf_page = result[0]
                try:
                    mediabox = pdf_page.get_mediabox()
                    if mediabox is None:
                        raise ValueError("Poster PDF page has no mediabox")
                    left, bottom, right, top = mediabox
                    points_per_pixel = 72 / 96
                    bleed_inset = MARK_AREA * points_per_pixel
                    trim_inset = (MARK_AREA + BLEED) * points_per_pixel
                    pdf_page.set_bleedbox(
                        left + bleed_inset, bottom + bleed_inset,
                        right - bleed_inset, top - bleed_inset,
                    )
                    pdf_page.set_trimbox(
                        left + trim_inset, bottom + trim_inset,
                        right - trim_inset, top - trim_inset,
                    )
                finally:
                    pdf_page.close()
                output = BytesIO()
                result.save(output)
                return output.getvalue()
        finally:
            await browser.close()


def _editor_canvas_size(canvas: etree._Element) -> tuple[float, float]:
    style = canvas.get("style", "")
    dimensions = {}
    for name in ("width", "height"):
        match = re.search(rf"(?:^|;)\s*{name}\s*:\s*([0-9]+(?:\.[0-9]+)?)px", style)
        if match is None:
            raise ValueError(f"Poster canvas has no valid {name}")
        dimensions[name] = float(match.group(1))
    return dimensions["width"], dimensions["height"]
