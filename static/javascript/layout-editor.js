(() => {
    "use strict";

    const toolbar = document.getElementById("editor-controls");
    if (!toolbar) return;

    const purchased = document.body.dataset.purchased === "true";
    const share = document.getElementById("share");
    if (share) {
        share.addEventListener("click", async () => {
            try {
                if (window.flushPosterContent) await window.flushPosterContent();
                const pid = document.getElementById("layout").dataset.pid;
                window.location.assign(`/posters/sharing?pid=${encodeURIComponent(pid)}`);
            } catch (error) {
                console.error("Could not open poster sharing", error);
                window.wikkit.say("<p>Your poster changes could not be saved. Please try again.</p>");
            }
        });
    }
    const sources = document.getElementById("sources");
    if (sources) {
        sources.addEventListener("click", async () => {
            try {
                if (window.flushPosterContent) await window.flushPosterContent();
                window.location.assign("/content/review");
            } catch (error) {
                console.error("Could not open poster sections", error);
                window.wikkit.say("<p>Your poster changes could not be saved. Please try again.</p>");
            }
        });
    }

    const dimensions = document.getElementById("dimensions");
    if (dimensions) {
        dimensions.addEventListener("click", async () => {
            dimensions.disabled = true;
            try {
                if (typeof window.flushPosterContent !== "function") {
                    throw new Error("Poster changes could not be saved. Please try again.");
                }
                await window.flushPosterContent();
                window.location.assign("/layout/dimensions?from=editor");
            } catch (error) {
                console.error("Could not open poster dimensions", error);
                window.wikkit.say("<p>Your poster changes could not be saved. Please try again.</p>");
                dimensions.disabled = false;
            }
        });
    }

    const download = document.getElementById("download");
    if (download) {
        let confirming = false;
        download.addEventListener("click", async () => {
            if (confirming) return;
            confirming = true;
            try {
                const poster = document.getElementById("layout");
                if (purchased) {
                    await window.downloadPosterPdf(Number(poster.dataset.pid));
                    return;
                }
                const name = (document.body.dataset.userName || "there").replace(
                    /[&<>"']/g,
                    character => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"})[character],
                );
                window.wikkit.say(
                    `<p>${name}, are you ready to purchase your poster? ` +
                    "After purchasing, you can download a printable PDF but you won't be able to make changes.</p>" +
                    '<p class="centered"><button data-sends="ready">I\'m Ready to Download</button> ' +
                    '<button data-sends="cancel">My Poster Isn\'t Finished</button></p>',
                );
                const response = await window.wikkit.requestResponse();
                if (response === "ready") {
                    if (typeof window.flushPosterContent !== "function") {
                        throw new Error("Poster changes could not be saved. Please try again.");
                    }
                    await window.flushPosterContent();
                    window.location.assign("/account/download");
                    return;
                }
                window.wikkit.say("<p>All right. Keep working on your poster, and let me know when it&rsquo;s ready.</p>");
            } catch (error) {
                if (error.redirect) {
                    window.location.assign(error.redirect);
                    return;
                }
                console.error("Could not download poster", error);
                window.wikkit.say(error.say || "<p>I couldn&rsquo;t complete that request. Please try again.</p>");
            } finally {
                confirming = false;
            }
        });
    }

    if (purchased) {
        if (document.body.dataset.purchaseDownload === "true") {
            document.addEventListener("DOMContentLoaded", async () => {
                const name = document.createElement("span");
                name.textContent = document.body.dataset.userName;
                window.wikkit.say(`<p>Thank you, ${name.innerHTML}, for purchasing your poster!</p>`);
                try {
                    await window.downloadPosterPdf(Number(document.getElementById("layout").dataset.pid));
                } catch (error) {
                    if (error.redirect) {
                        window.location.assign(error.redirect);
                        return;
                    }
                    console.error("Purchased poster download failed", error);
                    window.wikkit.say(error.say || "<p>Your purchase is saved, but the PDF could not be downloaded. Please try Download again.</p>");
                }
            }, {once: true});
        }
        return;
    }

    const controlGroups = ["extended", "appearance"]
        .map(id => [document.getElementById(id), document.getElementById(`${id}-controls`)])
        .filter(([button, controls]) => button && controls);

    for (const [button, controls] of controlGroups) {
        button.addEventListener("click", () => {
            const opening = controls.hidden;
            for (const [otherButton, otherControls] of controlGroups) {
                const visible = otherControls === controls && opening;
                otherControls.hidden = !visible;
                otherButton.setAttribute("aria-expanded", String(visible));
            }
        });
    }
    const commands = {
        bold: "bold",
        italic: "italic",
        underline: "underline",
        strikethrough: "strikeThrough",
        superscript: "superscript",
        subscript: "subscript",
        ullist: "insertUnorderedList",
        ollist: "insertOrderedList",
        code: null,
        plaintext: "removeFormat",
    };
    const clipboardActions = ["cut", "copy", "paste"];
    const buttons = [...Object.keys(commands), ...clipboardActions]
        .map(id => document.getElementById(id));
    let savedRange = null;
    let activeEditor = null;
    let placeholder = null;
    let insertingCode = false;

    window.posterEditorSelection = () => ({
        editor: activeEditor,
        range: savedRange?.cloneRange() || null,
    });

    function editorFor(range) {
        const element = range.commonAncestorContainer.nodeType === Node.ELEMENT_NODE
            ? range.commonAncestorContainer : range.commonAncestorContainer.parentElement;
        const editor = element.closest(".content[contenteditable='true']");
        return editor && editor.contains(range.startContainer)
            && editor.contains(range.endContainer) ? editor : null;
    }

    function codeFor(range) {
        const element = range.commonAncestorContainer.nodeType === Node.ELEMENT_NODE
            ? range.commonAncestorContainer : range.commonAncestorContainer.parentElement;
        const code = element.closest("code");
        return code && activeEditor.contains(code) ? code : null;
    }

    function update() {
        const selection = window.getSelection();
        const range = selection.rangeCount ? selection.getRangeAt(0) : null;
        const editor = range && editorFor(range);
        const inToolbar = toolbar.contains(document.activeElement);
        if (editor && (editor.contains(document.activeElement) || inToolbar)) {
            activeEditor = editor;
            savedRange = range.cloneRange();
        } else if (!inToolbar) {
            activeEditor = null;
            savedRange = null;
        }
        for (const button of buttons) {
            button.disabled = !savedRange
                || (["plaintext", "cut", "copy"].includes(button.id) && savedRange.collapsed);
            if (button.id !== "plaintext" && !clipboardActions.includes(button.id)) {
                const pressed = savedRange && (button.id === "code"
                    ? Boolean(codeFor(savedRange)) : document.queryCommandState(commands[button.id]));
                button.setAttribute("aria-pressed", String(Boolean(pressed)));
            }
        }
    }

    function html(node) {
        const container = document.createElement("div");
        container.append(node);
        return container.innerHTML;
    }

    function unwrapCodes(fragment) {
        for (const code of fragment.querySelectorAll("code")) {
            code.replaceWith(...code.childNodes);
        }
    }

    function clipboardHTML(value) {
        const document = new DOMParser().parseFromString(value, "text/html");
        const allowed = new Set([
            "P", "BR", "H2", "H3", "STRONG", "B", "EM", "I", "U", "S", "STRIKE",
            "CODE", "UL", "OL", "LI", "SUB", "SUP", "A",
        ]);
        for (const element of [...document.body.querySelectorAll("*")].reverse()) {
            if (element.tagName === "SPAN") {
                const style = element.style;
                const formats = [
                    ["b", style.fontWeight === "bold" || Number(style.fontWeight) >= 600],
                    ["i", style.fontStyle === "italic"],
                    ["u", style.textDecorationLine.includes("underline")],
                    ["strike", style.textDecorationLine.includes("line-through")],
                    ["sup", style.verticalAlign === "super"],
                    ["sub", style.verticalAlign === "sub"],
                ];
                for (const [tag, enabled] of formats) {
                    if (!enabled) continue;
                    const wrapper = document.createElement(tag);
                    wrapper.append(...element.childNodes);
                    element.append(wrapper);
                }
            }
            if (["SCRIPT", "STYLE", "IFRAME", "OBJECT", "EMBED", "TEMPLATE"].includes(element.tagName)) {
                element.remove();
                continue;
            }
            if (element.tagName === "DIV") {
                const paragraph = document.createElement("p");
                paragraph.append(...element.childNodes);
                element.replaceWith(paragraph);
                continue;
            }
            if (!allowed.has(element.tagName)) {
                element.replaceWith(...element.childNodes);
                continue;
            }
            for (const attribute of [...element.attributes]) {
                const link = element.tagName === "A" && attribute.name === "href";
                const start = element.tagName === "OL" && attribute.name === "start";
                if ((!link && !start) || (link && !/^(https?:|mailto:)/i.test(attribute.value.trim()))) {
                    element.removeAttribute(attribute.name);
                }
            }
        }
        return document.body.innerHTML;
    }

    async function paste(editor, range) {
        const originalHTML = editor.innerHTML;
        if (!navigator.clipboard) {
            throw new Error("Clipboard access is unavailable. Use your keyboard shortcut to paste.");
        }
        let value = "";
        let command = "insertText";
        let richHTML = null;
        if (navigator.clipboard.read) {
            const items = await navigator.clipboard.read();
            const rich = items.find(item => item.types.includes("text/html"));
            const plain = items.find(item => item.types.includes("text/plain"));
            if (rich) {
                richHTML = await (await rich.getType("text/html")).text();
                value = clipboardHTML(richHTML);
                command = "insertHTML";
            } else if (plain) {
                value = await (await plain.getType("text/plain")).text();
            } else {
                throw new Error("The clipboard does not contain supported text.");
            }
        } else {
            value = await navigator.clipboard.readText();
        }
        // A permission prompt can outlive the original selection or editor.
        if (!editor.isConnected || editor.innerHTML !== originalHTML
            || editorFor(range) !== editor || activeEditor !== editor
            || !savedRange || ["startContainer", "startOffset", "endContainer", "endOffset"]
                .some(key => savedRange[key] !== range[key])) {
            throw new Error("The selection changed. Select where to paste and try again.");
        }
        if (richHTML && window.pastePosterGraphic?.(editor, range, richHTML)) return;
        editor.focus({preventScroll: true});
        const selection = window.getSelection();
        selection.removeAllRanges();
        selection.addRange(range);
        if (value && !document.execCommand(command, false, value)) {
            throw new Error("Paste is not supported by this browser. Use your keyboard shortcut.");
        }
        if (value) editor.dispatchEvent(new Event("input", {bubbles: true}));
    }

    function toggleCode(range) {
        const code = codeFor(range);
        const selected = range.cloneContents();
        unwrapCodes(selected);
        const marker = document.createElement("span");
        marker.id = "editor-selection-marker";
        marker.append(selected);
        if (code) {
            let ancestor = range.commonAncestorContainer.nodeType === Node.ELEMENT_NODE
                ? range.commonAncestorContainer : range.commonAncestorContainer.parentElement;
            while (ancestor !== code) {
                const wrapper = ancestor.cloneNode(false);
                wrapper.append(...marker.childNodes);
                marker.append(wrapper);
                ancestor = ancestor.parentElement;
            }
        }
        if (range.collapsed) marker.textContent = "\u200b";

        let replacement;
        if (code) {
            // Split the enclosing code so a partial toggle leaves its neighbors intact.
            const before = document.createRange();
            before.selectNodeContents(code);
            before.setEnd(range.startContainer, range.startOffset);
            const after = document.createRange();
            after.selectNodeContents(code);
            after.setStart(range.endContainer, range.endOffset);
            const fragment = document.createDocumentFragment();
            for (const part of [before.cloneContents(), marker, after.cloneContents()]) {
                if (part === marker) {
                    fragment.append(part);
                } else if (part.textContent || part.querySelector("br, img")) {
                    const wrapper = code.cloneNode(false);
                    wrapper.append(part);
                    fragment.append(wrapper);
                }
            }
            replacement = html(fragment);
            range.selectNode(code);
        } else {
            const wrapper = document.createElement("code");
            wrapper.append(marker);
            replacement = html(wrapper);
        }

        const selection = window.getSelection();
        selection.removeAllRanges();
        selection.addRange(range);
        insertingCode = true;
        try {
            if (!document.execCommand("insertHTML", false, replacement)) {
                throw new Error("Code formatting is not supported by this browser.");
            }
        } finally {
            insertingCode = false;
        }
        const inserted = activeEditor.querySelector("#editor-selection-marker");
        const result = document.createRange();
        result.selectNodeContents(inserted);
        if (result.toString() === "\u200b") placeholder = inserted.firstChild;
        const children = [...inserted.childNodes];
        inserted.replaceWith(...children);
        const first = children[0];
        const last = children[children.length - 1];
        if (first.nodeType === Node.TEXT_NODE) result.setStart(first, 0);
        else result.setStartBefore(first);
        if (last.nodeType === Node.TEXT_NODE) result.setEnd(last, last.length);
        else result.setEndAfter(last);
        selection.removeAllRanges();
        selection.addRange(result);
    }

    toolbar.addEventListener("mousedown", event => {
        if (event.target.closest("button")) event.preventDefault();
    });
    toolbar.addEventListener("click", async event => {
        const button = event.target.closest("button");
        if (!button || (!(button.id in commands) && !clipboardActions.includes(button.id))
            || button.disabled || !savedRange) return;
        activeEditor.focus({preventScroll: true});
        const selection = window.getSelection();
        selection.removeAllRanges();
        selection.addRange(savedRange);
        try {
            if (button.id === "paste") {
                await paste(activeEditor, savedRange.cloneRange());
            } else if (button.id === "copy" || button.id === "cut") {
                if (!document.execCommand(button.id)) {
                    throw new Error("Clipboard access was denied. Allow access or use your keyboard shortcut.");
                }
                if (button.id === "cut") {
                    activeEditor.dispatchEvent(new Event("input", {bubbles: true}));
                }
            } else if (button.id === "code") {
                toggleCode(savedRange.cloneRange());
            } else {
                if (!document.execCommand(commands[button.id], false, null)) {
                    throw new Error("This formatting action is not supported by this browser.");
                }
                if (button.id === "plaintext") document.execCommand("unlink", false, null);
            }
            if (!clipboardActions.includes(button.id) && !placeholder) {
                activeEditor.dispatchEvent(new Event("input", {bubbles: true}));
            }
        } catch (error) {
            console.error("Could not edit poster content", error);
            document.getElementById("content-save-status").textContent =
                error.name === "NotAllowedError"
                    ? "Clipboard access was denied. Allow access or use your keyboard shortcut."
                    : error.message;
        }
        update();
    });

    document.addEventListener("keydown", event => {
        if (event.key === "Escape" && !document.querySelector("dialog[open]")) {
            for (const [button, controls] of controlGroups) {
                if (controls.hidden) continue;
                controls.hidden = true;
                button.setAttribute("aria-expanded", "false");
                if (controls.contains(document.activeElement)) button.focus();
                event.preventDefault();
            }
        }
    });

    document.addEventListener("input", event => {
        if (insertingCode) {
            event.stopImmediatePropagation();
            return;
        }
        if (placeholder && placeholder.isConnected) {
            const index = placeholder.data.indexOf("\u200b");
            if (index !== -1) placeholder.deleteData(index, 1);
        }
        placeholder = null;
    }, true);
    document.addEventListener("selectionchange", update);
    document.addEventListener("focusin", update);
    update();
})();
