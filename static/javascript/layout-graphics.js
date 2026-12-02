(() => {
    "use strict";

    const imageButton = document.getElementById("image");
    const dialog = document.getElementById("graphics-dialog");
    const preview = document.getElementById("graphics-preview");
    const grid = document.getElementById("graphics-grid");
    const status = document.getElementById("graphics-status");
    const insert = document.getElementById("graphics-insert");
    const layout = document.getElementById("layout");
    if (!imageButton || !dialog || !preview || !grid || !status || !insert || !layout) return;

    let target = null;
    let selected = null;
    let qrBusy = false;
    const growthRate = 300;
    const growing = new WeakMap();

    function say(message) {
        const paragraph = document.createElement("p");
        paragraph.textContent = message;
        if (window.wikkit?.say) window.wikkit.say(paragraph.outerHTML);
        else document.getElementById("content-save-status").textContent = message;
    }

    window.posterGraphicSectionAvailable = editor => {
        if (!editor.querySelector(".graphic")) return true;
        const name = document.body.dataset.userName || "Friend";
        say(`${name}, you must first cut or otherwise delete the existing graphic in the ${editor.dataset.section} section before you insert a new graphic.`);
        return false;
    };

    function graphicContents(graphic) {
        if (graphic.type === "math") {
            const contents = document.createDocumentFragment();
            for (const expression of graphic.math_expressions) {
                const math = document.createElement("span");
                math.className = "graphic-math";
                math.textContent = `\\[${expression}\\]`;
                contents.append(math);
            }
            if (!graphic.math_expressions.length) {
                const message = document.createElement("span");
                message.textContent = "No LaTeX is available for this source.";
                contents.append(message);
            }
            return contents;
        }
        const image = document.createElement("img");
        image.src = `/layout/source?sid=${encodeURIComponent(graphic.sid)}`;
        image.alt = graphic.filename;
        image.draggable = false;
        return image;
    }

    window.setPosterMathGraphicFontSize = (graphic, size) => {
        const rounded = Number(size.toFixed(6));
        if (!Number.isFinite(rounded) || rounded <= 0 || rounded > 10000) {
            throw new Error("The math graphic size is invalid.");
        }
        graphic.dataset.mathFontSize = String(rounded);
        graphic.style.fontSize = `${rounded}px`;
    };

    async function renderMathGraphic(element, options) {
        if (!window.mathJaxSource?.typeset) throw new Error("MathJax is unavailable. Please reload.");
        let timer;
        try {
            const rendered = await Promise.race([
                window.mathJaxSource.typeset(element, options),
                new Promise((_, reject) => {
                    timer = setTimeout(() => reject(new Error("MathJax did not finish loading. Please reload.")), 15000);
                }),
            ]);
            if (!rendered) throw new Error("The math graphic could not be rendered.");
        } finally {
            clearTimeout(timer);
        }
    }

    async function measureMathGraphic(graphic) {
        const measurement = graphic.cloneNode(true);
        window.setPosterMathGraphicFontSize(measurement, 32);
        Object.assign(measurement.style, {
            position: "fixed", left: "-100000px", top: "0", visibility: "hidden",
            width: "max-content", height: "auto", maxWidth: "none", maxHeight: "none", margin: "0",
        });
        document.body.append(measurement);
        try {
            await renderMathGraphic(measurement, {normalize: false});
            await document.fonts.ready;
            const rect = measurement.getBoundingClientRect();
            if (!rect.width || !rect.height) throw new Error("The math graphic could not be measured.");
            return {width: rect.width, height: rect.height, fontSize: 32};
        } finally {
            window.MathJax?.typesetClear?.([measurement]);
            measurement.remove();
        }
    }

    function growInsertedGraphic(graphic, editor, natural) {
        const section = editor.closest(".section") || editor;
        const heightFor = width => Math.max(1, Math.round(width * natural.height / natural.width));
        const fontSizeFor = width => natural.fontSize * width / natural.width;

        function measureGraphic() {
            const rect = graphic.getBoundingClientRect();
            const style = getComputedStyle(graphic);
            const width = parseFloat(style.width);
            const height = parseFloat(style.height);
            const extraWidth = style.boxSizing === "border-box" ? 0
                : parseFloat(style.paddingLeft) + parseFloat(style.paddingRight)
                    + parseFloat(style.borderLeftWidth) + parseFloat(style.borderRightWidth);
            const extraHeight = style.boxSizing === "border-box" ? 0
                : parseFloat(style.paddingTop) + parseFloat(style.paddingBottom)
                    + parseFloat(style.borderTopWidth) + parseFloat(style.borderBottomWidth);
            const scaleX = rect.width / (width + extraWidth);
            const scaleY = rect.height / (height + extraHeight);
            if (!Number.isFinite(scaleX) || !Number.isFinite(scaleY) || scaleX <= 0 || scaleY <= 0) {
                throw new Error("The graphic could not be measured.");
            }
            return {rect, style, width, height, scaleX, scaleY};
        }

        function fits(width) {
            graphic.style.width = `${width}px`;
            const height = heightFor(width);
            graphic.style.height = `${height}px`;
            if (natural.fontSize) {
                const fontSize = fontSizeFor(width);
                if (fontSize < 0.000001 || fontSize > 10000) return false;
                graphic.style.fontSize = `${fontSize}px`;
            }
            const bounds = section.getBoundingClientRect();
            if (!bounds.width || !bounds.height || !section.clientWidth || !section.clientHeight) {
                throw new Error("The section could not be measured.");
            }
            const measurement = measureGraphic();
            const style = getComputedStyle(section);
            const bottom = bounds.top + (section.clientTop + section.clientHeight
                - parseFloat(style.paddingBottom)) * measurement.scaleY;
            return measurement.width >= width - 0.02
                && measurement.height >= height - 0.02
                && measurement.height <= 10000
                && measurement.rect.width * measurement.rect.height <= bounds.width * bounds.height * 0.4
                && measurement.rect.bottom + parseFloat(measurement.style.marginBottom) * measurement.scaleY <= bottom + 0.01
                && section.scrollHeight <= section.clientHeight
                && section.scrollWidth <= section.clientWidth;
        }

        function setSize(width) {
            const height = heightFor(width);
            graphic.style.width = `${width}px`;
            graphic.style.height = `${height}px`;
            graphic.dataset.width = String(width);
            graphic.dataset.height = String(height);
            if (natural.fontSize) window.setPosterMathGraphicFontSize(graphic, fontSizeFor(width));
        }
        let frame = null;
        let width = 1;
        let progress = 1;
        let previousTime = null;
        function stop() {
            if (frame !== null) cancelAnimationFrame(frame);
            growing.delete(graphic);
            if (graphic.isConnected && editor.contains(graphic)) {
                editor.dispatchEvent(new Event("input", {bubbles: true}));
            }
        }
        let initiallyFits;
        try {
            initiallyFits = fits(width);
        } catch (error) {
            graphic.style.width = "1px";
            graphic.style.height = "1px";
            if (natural.fontSize) graphic.style.fontSize = `${graphic.dataset.mathFontSize}px`;
            throw error;
        }
        if (!initiallyFits) {
            graphic.style.width = "1px";
            graphic.style.height = "1px";
            if (natural.fontSize) graphic.style.fontSize = `${graphic.dataset.mathFontSize}px`;
            say("The graphic could not fit in this section. Try shortening the text or resizing the graphic.");
            return;
        }
        setSize(width);
        editor.dispatchEvent(new Event("poster-graphic-growing"));
        growing.set(graphic, stop);
        function step(time) {
            if (!graphic.isConnected || !editor.contains(graphic)
                || graphic.dataset.width !== String(width)
                || graphic.dataset.height !== String(heightFor(width))) {
                stop();
                return;
            }
            try {
                if (previousTime !== null) {
                    progress += growthRate * (time - previousTime) / (1000 * measureGraphic().scaleX);
                }
                previousTime = time;
                const next = Math.min(10000, Math.floor(progress));
                if (next > width) {
                    if (!fits(next)) {
                        let low = 1;
                        if (fits(width)) {
                            low = width;
                        } else if (!fits(low)) {
                            setSize(low);
                            stop();
                            say("The graphic could not fit in this section. Try shortening the text or resizing the graphic.");
                            return;
                        }
                        let high = next;
                        while (high - low > 1) {
                            const middle = Math.floor((low + high) / 2);
                            if (fits(middle)) low = middle;
                            else high = middle;
                        }
                        setSize(low);
                        stop();
                        return;
                    }
                    width = next;
                    setSize(width);
                    editor.dispatchEvent(new Event("poster-graphic-growing"));
                    if (width === 10000) {
                        stop();
                        return;
                    }
                }
            } catch (error) {
                setSize(width);
                stop();
                console.error("Could not size inserted graphic", error);
                say(error.message || "The graphic could not be sized. Please try again.");
                return;
            }
            frame = requestAnimationFrame(step);
        }
        frame = requestAnimationFrame(step);
    }

    window.cancelPosterGraphicGrowth = element => growing.get(element)?.();

    function select(graphic, button) {
        selected = graphic;
        for (const item of grid.querySelectorAll("button")) {
            item.setAttribute("aria-pressed", String(item === button));
        }
        insert.disabled = graphic.type === "math" && !graphic.math_expressions.length;
    }

    function showPreview(graphic) {
        const body = document.getElementById("graphics-preview-content");
        body.replaceChildren(graphicContents(graphic));
        document.getElementById("graphics-preview-title").textContent = graphic.filename;
        preview.showModal();
        window.mathJaxSource?.typeset(body);
    }

    async function createQr(editor) {
        if (qrBusy) return;
        qrBusy = true;
        let locked = false;
        try {
            if (!window.wikkit?.requestResponse) throw new Error("Wikkit is unavailable. Please try again.");
            const response = await fetch(`/layout/qrcode/status?pid=${encodeURIComponent(layout.dataset.pid)}`);
            const result = await response.json();
            if (!response.ok || result.ok !== true || typeof result.exists !== "boolean") {
                throw new Error(result.detail || "Your QR code could not be checked.");
            }
            const question = result.exists
                ? "A QR code already exists for this poster. Would you like to replace it?"
                : "Would you like to insert an internally generated QR code?";
            window.wikkit.say(`<p>Only internally generated QR codes can be inserted into Additional Information. ${question}</p>`
                + '<p><button data-sends="yes">Yes</button> <button data-sends="no">No</button></p>');
            let answer = "";
            for (let attempt = 0; attempt < 3; attempt++) {
                answer = (await window.wikkit.requestResponse()).trim().toLowerCase();
                if (answer === "yes" || answer === "no") break;
                say("Please answer yes or no.");
            }
            if (answer !== "yes") {
                if (result.exists && answer === "no") say("Okay, we won’t replace the existing QR code.");
                else if (answer !== "no") say("I couldn't confirm your choice, so I didn't change the QR code.");
                return;
            }
            window.wikkit.say("<p>Please provide the URL for the QR code.</p>");
            const url = (await window.wikkit.requestResponse()).trim();
            if (!url) return;
            if (!editor.isConnected) throw new Error("The section is no longer available. Please reload.");
            if (typeof window.flushPosterContent !== "function") {
                throw new Error("Poster changes cannot be saved. Please reload and try again.");
            }
            await window.flushPosterContent();
            editor.contentEditable = "false";
            locked = true;
            const saved = await fetch("/layout/qrcode", {
                method: "POST",
                credentials: "same-origin",
                headers: {"Content-Type": "application/json"},
                body: JSON.stringify({pid: Number(layout.dataset.pid), url, replace: result.exists}),
            });
            const body = await saved.json();
            if (!saved.ok || body.ok !== true || typeof body.content !== "string") {
                throw new Error(body.detail || "Your QR code could not be saved.");
            }
            const container = document.createElement("div");
            container.innerHTML = body.content;
            if (container.firstElementChild?.matches("h2, h3")) container.firstElementChild.remove();
            editor.replaceChildren(...container.childNodes);
            document.dispatchEvent(new Event("poster-layout-updated"));
            say("Your QR code has been added to Additional Information.");
        } catch (error) {
            console.error("Could not insert poster QR code", error);
            say(error.message || "Your QR code could not be inserted. Please try again.");
        } finally {
            if (locked) editor.contentEditable = "true";
            qrBusy = false;
        }
    }

    imageButton.addEventListener("click", async () => {
        const selection = window.posterEditorSelection?.();
        const editor = selection?.editor;
        if (!editor || !selection.range || !layout.contains(editor)) {
            say("Please select a poster section into which to insert a graphic.");
            return;
        }
        const section = editor.dataset.section;
        if (["literature cited", "acknowledgements"].includes(section)) {
            say("Graphics cannot be inserted into Literature Cited or Acknowledgements. Those sections are reserved for specific content and should be kept as brief as possible.");
            return;
        }
        if (section === "additional information") {
            const existing = editor.querySelector(".graphic");
            if (existing && existing.dataset.type !== "qrcode") {
                window.posterGraphicSectionAvailable(editor);
                return;
            }
            await createQr(editor);
            return;
        }
        if (!window.posterGraphicSectionAvailable(editor)) return;
        target = {editor, range: selection.range, html: editor.innerHTML};
        selected = null;
        insert.disabled = true;
        grid.replaceChildren();
        status.textContent = "Loading your poster's source graphics...";
        dialog.showModal();
        try {
            const query = new URLSearchParams({pid: layout.dataset.pid, section});
            const response = await fetch(`/layout/graphics?${query}`, {credentials: "same-origin"});
            const result = await response.json();
            if (!response.ok || result.ok !== true || !Array.isArray(result.graphics)) {
                throw new Error(result.detail || "Your graphics could not be loaded.");
            }
            if (!dialog.open || target?.editor !== editor) return;
            status.textContent = !result.graphics.length
                ? "No suitable source graphics are available for this section."
                : result.graphics.some(graphic => graphic.stale_assessments?.length)
                    ? "Some graphics use previous assessments; relevance may have changed since your last edits."
                    : "";
            for (const graphic of result.graphics) {
                const button = document.createElement("button");
                button.type = "button";
                button.className = "graphics-choice";
                button.setAttribute("aria-pressed", "false");
                const caption = document.createElement("span");
                caption.textContent = graphic.filename;
                button.append(graphicContents(graphic), caption);
                if (graphic.stale_assessments?.length) {
                    const notice = document.createElement("small");
                    notice.textContent = "Assessment out of date";
                    button.append(notice);
                }
                button.addEventListener("click", () => select(graphic, button));
                button.addEventListener("dblclick", () => showPreview(graphic));
                grid.append(button);
            }
            window.mathJaxSource?.typeset(grid);
        } catch (error) {
            console.error("Could not load poster graphics", error);
            status.textContent = error.message || "Your graphics could not be loaded. Please try again.";
        }
    });

    insert.addEventListener("click", () => {
        if (!target || !selected) return;
        const {editor, range, html} = target;
        if (!window.posterGraphicSectionAvailable(editor)) return;
        if (!editor.isConnected || editor.innerHTML !== html
            || !editor.contains(range.startContainer) || !editor.contains(range.endContainer)) {
            status.textContent = "The section changed. Close this dialog and select the insertion point again.";
            return;
        }
        const graphic = document.createElement("span");
        graphic.className = "graphic";
        graphic.contentEditable = "false";
        graphic.draggable = true;
        graphic.dataset.sid = String(selected.sid);
        graphic.dataset.type = selected.type;
        graphic.dataset.placement = "center";
        graphic.dataset.width = "1";
        graphic.dataset.height = "1";
        graphic.style.width = "1px";
        graphic.style.height = "1px";
        if (selected.type === "math") window.setPosterMathGraphicFontSize(graphic, 1);
        graphic.append(graphicContents(selected));
        dialog.close();
        editor.focus({preventScroll: true});
        const selection = window.getSelection();
        selection.removeAllRanges();
        selection.addRange(range);
        if (!document.execCommand("insertHTML", false, graphic.outerHTML)) {
            say("Your browser could not insert this graphic. Please try again.");
            return;
        }
        const inserted = editor.querySelector(".graphic");
        editor.dispatchEvent(new Event("input", {bubbles: true}));
        const image = inserted.querySelector("img");
        let cancelled = false;
        growing.set(inserted, () => {
            cancelled = true;
            growing.delete(inserted);
        });
        const ready = image ? new Promise((resolve, reject) => {
            const loaded = () => resolve({width: image.naturalWidth, height: image.naturalHeight});
            if (image.complete) {
                if (image.naturalWidth && image.naturalHeight) loaded();
                else reject(new Error("The graphic could not be loaded."));
                return;
            }
            image.addEventListener("load", loaded, {once: true});
            image.addEventListener("error", () => reject(new Error("The graphic could not be loaded.")), {once: true});
        }) : measureMathGraphic(inserted).then(async natural => {
            if (inserted.isConnected && editor.contains(inserted)) {
                if (inserted.dataset.width === "1" && inserted.dataset.height === "1"
                    && inserted.dataset.mathFontSize === "1") {
                    window.setPosterMathGraphicFontSize(inserted, natural.fontSize / natural.width);
                    editor.dispatchEvent(new Event("poster-graphic-growing"));
                }
                await renderMathGraphic(inserted);
            }
            return natural;
        });
        ready.then(natural => {
            if (cancelled || !inserted.isConnected || !editor.contains(inserted)
                || inserted.dataset.width !== "1" || inserted.dataset.height !== "1") {
                growing.delete(inserted);
                return;
            }
            growing.delete(inserted);
            growInsertedGraphic(inserted, editor, natural);
        }).catch(error => {
            growing.delete(inserted);
            console.error("Could not size inserted graphic", error);
            say(error.message || "The graphic could not be sized. Please try again.");
        });
    });

    document.getElementById("graphics-cancel").addEventListener("click", () => dialog.close());
    document.getElementById("graphics-preview-close").addEventListener("click", () => preview.close());
    dialog.addEventListener("close", () => { target = null; });
})();
