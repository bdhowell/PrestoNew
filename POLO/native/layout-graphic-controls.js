(() => {
    "use strict";

    const layout = document.getElementById("layout");
    const canvas = document.getElementById("poster-canvas");
    if (!layout || !canvas) return;
    const safeDpi = Number(layout.dataset.graphicsSafeDpi);
    if (!Number.isFinite(safeDpi) || safeDpi <= 0) {
        console.error("Invalid poster graphic resolution threshold.");
        return;
    }

    let selected = null;
    let overlay = null;
    let operation = null;
    let draggedGraphic = null;
    let dragPreview = null;
    const directions = ["nw", "n", "ne", "e", "se", "s", "sw", "w"];
    const placementControls = [
        ["graphics-left", "left"],
        ["graphics-center", "center"],
        ["graphics-right", "right"],
    ].map(([id, placement]) => [document.getElementById(id), placement])
        .filter(([button]) => button);

    function say(text) {
        const paragraph = document.createElement("p");
        paragraph.textContent = text;
        if (window.wikkit?.say) window.wikkit.say(paragraph.outerHTML);
        else document.getElementById("content-save-status").textContent = text;
    }

    function updateOverlay() {
        if (!selected?.isConnected || !overlay) return;
        const rect = selected.getBoundingClientRect();
        Object.assign(overlay.style, {
            left: `${rect.left}px`, top: `${rect.top}px`,
            width: `${rect.width}px`, height: `${rect.height}px`,
        });
    }

    function deselect() {
        overlay?.remove();
        overlay = null;
        selected = null;
        updatePlacementControls();
    }

    function updatePlacementControls() {
        const placement = selected?.dataset.placement || "center";
        for (const [button, controlMode] of placementControls) {
            button.disabled = !selected?.isConnected;
            button.setAttribute("aria-pressed", String(Boolean(selected?.isConnected && placement === controlMode)));
        }
    }

    function editorFor(element) {
        return element.closest(".content[contenteditable='true'][data-section]");
    }

    function canPlace(graphic, editor) {
        const section = editor.dataset.section;
        if (section === "additional information") return graphic.dataset.type === "qrcode";
        if (graphic.dataset.type === "qrcode") return false;
        if (["materials and methods", "results"].includes(section)) return true;
        return graphic.dataset.type === "math"
            && ["abstract", "introduction", "conclusion"].includes(section);
    }

    window.pastePosterGraphic = (editor, range, html) => {
        const documentCopy = new DOMParser().parseFromString(html, "text/html");
        const graphic = documentCopy.body.querySelector(".graphic[data-presto-pid]");
        if (!graphic) return false;
        if (graphic.dataset.prestoPid !== layout.dataset.pid
            || !/^[1-9]\d{0,9}$/.test(graphic.dataset.sid || "")
            || !["svg", "png", "jpg", "jpeg", "gif", "tables", "math", "qrcode"].includes(graphic.dataset.type)
            || !canPlace(graphic, editor)) {
            throw new Error("That graphic cannot be pasted into this poster section.");
        }
        if (graphic.dataset.type === "qrcode" && editor.querySelector('.graphic[data-type="qrcode"]')) {
            throw new Error("This section already contains a QR code.");
        }
        if (!window.posterGraphicSectionAvailable(editor)) return true;
        const copy = document.createElement("span");
        copy.className = "graphic";
        copy.contentEditable = "false";
        copy.draggable = true;
        copy.dataset.sid = graphic.dataset.sid;
        copy.dataset.type = graphic.dataset.type;
        copy.dataset.placement = "center";
        const width = Number(graphic.dataset.width);
        const height = Number(graphic.dataset.height);
        copy.dataset.width = String(Number.isInteger(width) && width >= 1 && width <= 10000 ? width : 240);
        copy.style.width = `${copy.dataset.width}px`;
        if (Number.isInteger(height) && height >= 1 && height <= 10000) {
            copy.dataset.height = String(height);
            copy.style.height = `${height}px`;
        }
        if (copy.dataset.type === "math") {
            if (graphic.hasAttribute("data-math-font-size")) {
                const fontSize = graphic.dataset.mathFontSize;
                if (!/^(?:0|[1-9]\d{0,4})(?:\.\d{1,6})?$/.test(fontSize)
                    || Number(fontSize) <= 0 || Number(fontSize) > 10000) {
                    throw new Error("That math graphic has an invalid size.");
                }
                window.setPosterMathGraphicFontSize(copy, Number(fontSize));
            }
            for (const expression of graphic.querySelectorAll(".graphic-math")) {
                const math = document.createElement("span");
                math.className = "graphic-math";
                math.textContent = expression.textContent;
                copy.append(math);
            }
        } else {
            const image = document.createElement("img");
            image.src = `/layout/source?sid=${copy.dataset.sid}`;
            image.alt = graphic.querySelector("img")?.alt || "Poster graphic";
            image.draggable = false;
            copy.append(image);
        }
        if (!editor.isConnected || !editor.contains(range.startContainer) || !editor.contains(range.endContainer)) {
            throw new Error("Select the destination before pasting the graphic.");
        }
        editor.focus({preventScroll: true});
        const selection = getSelection();
        selection.removeAllRanges();
        selection.addRange(range);
        if (!document.execCommand("insertHTML", false, copy.outerHTML)) {
            throw new Error("Your browser could not paste this graphic.");
        }
        editor.dispatchEvent(new Event("input", {bubbles: true}));
        window.mathJaxSource?.typeset(editor);
        return true;
    };

    for (const eventName of ["copy", "cut"]) {
        document.addEventListener(eventName, event => {
            if (!selected?.isConnected || !event.clipboardData || !editorFor(selected)) return;
            const selection = getSelection();
            if (!selection.rangeCount) return;
            const range = selection.getRangeAt(0);
            const expected = document.createRange();
            expected.selectNode(selected);
            if (range.compareBoundaryPoints(Range.START_TO_START, expected) !== 0
                || range.compareBoundaryPoints(Range.END_TO_END, expected) !== 0) return;
            const holder = document.createElement("div");
            holder.innerHTML = window.mathJaxSource?.serialize(selected) ?? selected.innerHTML;
            const clone = selected.cloneNode(false);
            clone.dataset.prestoPid = layout.dataset.pid;
            clone.append(...holder.childNodes);
            event.clipboardData.setData("text/html", clone.outerHTML);
            event.clipboardData.setData("text/plain", selected.querySelector("img")?.alt || "Poster graphic");
            event.preventDefault();
            if (eventName === "cut") {
                const editor = editorFor(selected);
                selected.remove();
                deselect();
                editor.dispatchEvent(new Event("input", {bubbles: true}));
            }
        });
    }

    layout.addEventListener("paste", event => {
        const editor = event.target instanceof Element ? editorFor(event.target) : null;
        const selection = getSelection();
        const html = event.clipboardData?.getData("text/html");
        if (!editor || !html || !selection.rangeCount
            || !html.includes("data-presto-pid")) return;
        event.preventDefault();
        try {
            window.pastePosterGraphic(editor, selection.getRangeAt(0).cloneRange(), html);
        } catch (error) {
            say(error.message);
        }
    });

    function select(graphic) {
        window.cancelPosterGraphicGrowth?.(graphic);
        if (selected === graphic) {
            deselect();
            return;
        }
        deselect();
        const editor = editorFor(graphic);
        if (!editor) return;
        selected = graphic;
        updatePlacementControls();
        editor.focus({preventScroll: true});
        const range = document.createRange();
        range.selectNode(graphic);
        const selection = getSelection();
        selection.removeAllRanges();
        selection.addRange(range);
        overlay = document.createElement("div");
        overlay.className = "graphic-controls";
        const move = document.createElement("button");
        move.type = "button";
        move.className = "graphic-move";
        move.textContent = "Move";
        move.setAttribute("aria-label", "Move graphic");
        move.addEventListener("pointerdown", event => begin(event, "move"));
        overlay.append(move);
        for (const direction of directions) {
            const handle = document.createElement("button");
            handle.type = "button";
            handle.className = `graphic-handle graphic-handle-${direction}`;
            handle.setAttribute("aria-label", `Resize graphic ${direction}`);
            handle.addEventListener("pointerdown", event => begin(event, direction));
            overlay.append(handle);
        }
        document.body.append(overlay);
        updateOverlay();
    }

    function resized() {
        const image = selected.querySelector("img");
        if (!image?.naturalWidth || !image.naturalHeight) return;
        const canvasScale = canvas.getBoundingClientRect().width / canvas.offsetWidth;
        if (!canvasScale) return;
        const rect = selected.getBoundingClientRect();
        const dpi = Math.min(image.naturalWidth * 96 * canvasScale / rect.width,
            image.naturalHeight * 96 * canvasScale / rect.height);
        if (dpi >= safeDpi) return;
        selected.classList.remove("graphic-low-resolution");
        void selected.offsetWidth;
        selected.classList.add("graphic-low-resolution");
        selected.addEventListener("animationend", () => selected?.classList.remove("graphic-low-resolution"), {once: true});
        say(`${document.body.dataset.userName || "Your"}${document.body.dataset.userName ? ", your" : ""} graphic is likely to be blurry to most viewers.`);
    }

    function drop(event, graphic) {
        const destination = document.elementFromPoint(event.clientX, event.clientY)
            ?.closest(".content[contenteditable='true'][data-section]");
        if (!destination || !layout.contains(destination)) return;
        if (!canPlace(graphic, destination)) {
            say("That graphic cannot be placed in this poster section.");
            return;
        }
        const original = editorFor(graphic);
        if (destination !== original
            && !window.posterGraphicSectionAvailable(destination)) return;
        const bounds = destination.getBoundingClientRect();
        const x = (event.clientX - bounds.left) / bounds.width;
        const y = (event.clientY - bounds.top) / bounds.height;
        const horizontal = x < 0.28 ? "left" : x > 0.72 ? "right" : "center";
        const vertical = y < 0.18 ? "top" : y > 0.82 ? "bottom" : "middle";
        graphic.dataset.placement = horizontal;
        if (vertical === "top") destination.prepend(graphic);
        else if (vertical === "bottom") destination.append(graphic);
        else {
            const range = document.caretRangeFromPoint(event.clientX, event.clientY);
            if (range && destination.contains(range.startContainer)
                && !graphic.contains(range.startContainer)) {
                range.collapse(true);
                range.insertNode(graphic);
            } else if (original !== destination) {
                destination.append(graphic);
            }
        }
        if (original && original !== destination) original.dispatchEvent(new Event("input", {bubbles: true}));
        destination.dispatchEvent(new Event("input", {bubbles: true}));
    }

    function begin(event, direction) {
        if (event.button !== 0 || !selected || operation) return;
        event.preventDefault();
        const graphic = selected;
        const rect = graphic.getBoundingClientRect();
        const width = graphic.offsetWidth;
        const height = graphic.offsetHeight;
        if (!width || !height || !rect.width || !rect.height) return;
        const math = graphic.dataset.type === "math" ? graphic.querySelector(".graphic-math") : null;
        const mathFontSize = math ? parseFloat(getComputedStyle(math).fontSize) : null;
        if (math && (!Number.isFinite(mathFontSize) || mathFontSize <= 0 || mathFontSize > 10000)) {
            say("The math graphic could not be resized.");
            return;
        }
        const originalMathFontSize = graphic.dataset.mathFontSize;
        const originalFontStyle = graphic.style.fontSize;
        const container = graphic.closest(".section") || editorFor(graphic);
        if (!container?.offsetWidth || !container.offsetHeight) return;
        const containerRect = container.getBoundingClientRect();
        const containerScaleX = containerRect.width / container.offsetWidth;
        const containerScaleY = containerRect.height / container.offsetHeight;
        const containerStyle = getComputedStyle(container);
        const originalWidth = graphic.style.width;
        // Measure the CSS width limit and auto margins at the largest permitted width.
        graphic.style.width = "10000px";
        const graphicStyle = getComputedStyle(graphic);
        const widestWidth = graphic.offsetWidth;
        const horizontalMargins = parseFloat(graphicStyle.marginLeft) + parseFloat(graphicStyle.marginRight);
        graphic.style.width = originalWidth;
        const maxWidth = Math.max(0, Math.min(widestWidth, container.clientWidth
            - parseFloat(containerStyle.paddingLeft) - parseFloat(containerStyle.paddingRight)
            - horizontalMargins));
        const contentBottom = containerRect.top + container.clientTop * containerScaleY
            + (container.clientHeight - parseFloat(containerStyle.paddingBottom)) * containerScaleY;
        const maxHeight = Math.max(0, (contentBottom - rect.top) / containerScaleY
            - parseFloat(graphicStyle.marginBottom));
        const maxScale = Math.max(0, Math.min(10000 / width, 10000 / height,
            maxWidth / width, maxHeight / height, math ? 10000 / mathFontSize : Infinity));
        const minScale = Math.min(Math.max(16 / width, 16 / height,
            math ? 0.000001 / mathFontSize : 0), maxScale);
        operation = {pointer: event.pointerId, direction, x: event.clientX, y: event.clientY,
            width, height, scaleX: rect.width / width, scaleY: rect.height / height,
            minScale, maxScale};
        const move = moveEvent => {
            if (!operation || moveEvent.pointerId !== operation.pointer || direction === "move") return;
            const dx = (moveEvent.clientX - operation.x) / operation.scaleX;
            const dy = (moveEvent.clientY - operation.y) / operation.scaleY;
            const widthScale = direction.includes("e") ? 1 + dx / width
                : direction.includes("w") ? 1 - dx / width : null;
            const heightScale = direction.includes("s") ? 1 + dy / height
                : direction.includes("n") ? 1 - dy / height : null;
            const requestedScale = widthScale == null ? heightScale
                : heightScale == null ? widthScale : (widthScale + heightScale) / 2;
            const factor = Math.max(operation.minScale, Math.min(operation.maxScale, requestedScale));
            document.dispatchEvent(new Event("poster-layout-changing"));
            graphic.dataset.width = String(Math.round(width * factor));
            graphic.dataset.height = String(Math.round(height * factor));
            graphic.style.width = `${graphic.dataset.width}px`;
            graphic.style.height = `${graphic.dataset.height}px`;
            if (math) window.setPosterMathGraphicFontSize(graphic,
                Math.max(0.000001, Math.min(10000,
                    mathFontSize * Number(graphic.dataset.width) / width)));
            updateOverlay();
        };
        const end = endEvent => {
            if (!operation || endEvent.pointerId !== operation.pointer) return;
            window.removeEventListener("pointermove", move);
            window.removeEventListener("pointerup", end);
            window.removeEventListener("pointercancel", end);
            operation = null;
            if (endEvent.type === "pointercancel") {
                graphic.dataset.width = String(width);
                graphic.dataset.height = String(height);
                graphic.style.width = `${width}px`;
                graphic.style.height = `${height}px`;
                if (math) {
                    if (originalMathFontSize === undefined) delete graphic.dataset.mathFontSize;
                    else graphic.dataset.mathFontSize = originalMathFontSize;
                    graphic.style.fontSize = originalFontStyle;
                }
                updateOverlay();
                return;
            }
            if (direction === "move") drop(endEvent, graphic);
            else {
                editorFor(graphic)?.dispatchEvent(new Event("input", {bubbles: true}));
                resized();
            }
            updateOverlay();
        };
        window.addEventListener("pointermove", move);
        window.addEventListener("pointerup", end);
        window.addEventListener("pointercancel", end);
    }

    layout.addEventListener("dragstart", event => {
        const graphic = event.target instanceof Element ? event.target.closest(".graphic[data-sid]") : null;
        if (!graphic || !editorFor(graphic)) return;
        window.cancelPosterGraphicGrowth?.(graphic);
        draggedGraphic = graphic;
        deselect();
        dragPreview?.remove();
        dragPreview = document.createElement("div");
        Object.assign(dragPreview.style, {
            position: "fixed", left: "-10000px", top: "0", width: "120px", height: "90px",
            display: "flex", alignItems: "center", justifyContent: "center",
            overflow: "hidden", boxSizing: "border-box", padding: "4px", background: "white",
            pointerEvents: "none",
        });
        dragPreview.setAttribute("aria-hidden", "true");
        const previewGraphic = graphic.cloneNode(true);
        previewGraphic.removeAttribute("class");
        Object.assign(previewGraphic.style, {
            display: "flex", alignItems: "center", justifyContent: "center",
            width: "100%", height: "100%", maxWidth: "none", margin: "0", overflow: "hidden",
        });
        const previewImage = previewGraphic.querySelector("img");
        if (previewImage) {
            previewImage.draggable = false;
            Object.assign(previewImage.style, {
                width: "100%", height: "100%", maxWidth: "100%", maxHeight: "100%",
                objectFit: "contain", margin: "0",
            });
        }
        const previewMath = previewGraphic.querySelector(".graphic-math, mjx-container");
        let mathContent = null;
        if (previewMath) {
            mathContent = document.createElement("span");
            Object.assign(mathContent.style, {
                display: "inline-block", flex: "0 0 auto", width: "max-content", height: "max-content",
                maxWidth: "none", maxHeight: "none", transformOrigin: "center",
            });
            mathContent.append(...previewGraphic.childNodes);
            previewGraphic.append(mathContent);
        }
        dragPreview.append(previewGraphic);
        document.body.append(dragPreview);
        if (mathContent) {
            const {width, height} = mathContent.getBoundingClientRect();
            const scale = Math.min(1, (dragPreview.clientWidth - 8) / width,
                (dragPreview.clientHeight - 8) / height);
            mathContent.style.transform = `scale(${scale})`;
        }
        event.dataTransfer.setDragImage(dragPreview, 0, 0);
        event.dataTransfer.effectAllowed = "move";
        event.dataTransfer.setData("text/plain", graphic.querySelector("img")?.alt || "Poster graphic");
    });
    document.addEventListener("dragover", event => {
        if (!draggedGraphic) return;
        event.preventDefault();
        event.dataTransfer.dropEffect = "move";
    });
    document.addEventListener("drop", event => {
        if (!draggedGraphic) return;
        event.preventDefault();
        drop(event, draggedGraphic);
    });
    document.addEventListener("dragend", () => {
        draggedGraphic = null;
        dragPreview?.remove();
        dragPreview = null;
    });

    layout.addEventListener("click", event => {
        const graphic = event.target instanceof Element ? event.target.closest(".graphic[data-sid]") : null;
        if (graphic && layout.contains(graphic)) {
            event.preventDefault();
            select(graphic);
        } else if (selected) {
            deselect();
        }
    });
    for (const [button, placement] of placementControls) {
        button.addEventListener("click", () => {
            if (!selected?.isConnected) {
                deselect();
                return;
            }
            selected.dataset.placement = placement;
            editorFor(selected)?.dispatchEvent(new Event("input", {bubbles: true}));
            updatePlacementControls();
            updateOverlay();
        });
    }
    updatePlacementControls();
    window.addEventListener("resize", updateOverlay);
    document.addEventListener("scroll", updateOverlay, true);
    document.addEventListener("poster-layout-updated", updateOverlay);
})();
