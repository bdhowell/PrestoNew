window.posterSizingReady = (async () => {
    "use strict";

    if (window.posterGeometryReady) await window.posterGeometryReady;
    const layout = document.querySelector(".layout.three-column, .layout.two-column");
    if (!layout) return;
    const panes = [...layout.querySelectorAll(":scope > .pane:not(.horizontal)")];
    if (panes.length !== (layout.classList.contains("two-column") ? 2 : 3)) return;

    const sizing = JSON.parse(layout.dataset.resizeSettings);
    const status = document.getElementById("content-save-status");
    const bottom = layout.querySelector(":scope > .pane.horizontal");
    const initialColumns = getComputedStyle(layout).gridTemplateColumns.split(" ").map(Number.parseFloat);
    const columnTotal = initialColumns.reduce((sum, width) => sum + width, 0);
    const columnShares = initialColumns.map(width => width / columnTotal);
    const initialRows = getComputedStyle(layout).gridTemplateRows.split(" ").map(Number.parseFloat);
    const topShare = bottom ? initialRows[0] / (initialRows[0] + initialRows[1]) : null;
    const overlay = document.createElement("div");
    overlay.className = "resize-overlay";
    layout.append(overlay);
    const handles = [];
    const splitHandles = [];
    const rows = [];
    let dragging = null;
    let handlesVisible = false;
    let pending = false;
    let saving = false;
    let dirty = false;
    let failed = false;
    let timer = null;

    const clamp = (value, minimum, maximum) => Math.max(minimum, Math.min(maximum, value));
    const bounds = element => element.getBoundingClientRect();
    const scale = () => bounds(layout).width / layout.offsetWidth;
    const children = element => Array.from(element.children)
        .filter(child => child.matches(".section, .section-parent"));
    const legacySplit = id => id === "introduction" || id === "conclusions";

    function notify(error) {
        console.error("Could not save poster sizing", error);
        status.textContent = `${error.message} Resize again to retry.`;
    }

    async function save() {
        if (saving || !dirty) return;
        saving = true;
        dirty = false;
        failed = false;
        const value = JSON.stringify(sizing);
        status.textContent = "Saving layout sizing...";
        try {
            const response = await fetch("/layout/sizing", {
                method: "POST",
                credentials: "same-origin",
                keepalive: true,
                headers: {"Content-Type": "application/json"},
                body: JSON.stringify({
                    pid: Number(layout.dataset.pid), template: layout.dataset.template,
                    sizing: JSON.parse(value),
                }),
            });
            const result = await response.json();
            if (!response.ok || result.ok !== true) {
                throw new Error(result.detail || "Your layout sizing could not be saved.");
            }
            document.dispatchEvent(new Event("poster-layout-updated"));
            if (!dirty) status.textContent = "Layout sizing saved.";
        } catch (error) {
            failed = true;
            notify(error);
            // Retain the latest positions without an unbounded automatic retry loop.
            saving = false;
            if (dirty) save();
            return;
        }
        saving = false;
        if (dirty) save();
    }

    window.posterResizeHasUnsavedChanges = () => dirty || saving || failed;

    function changed() {
        document.dispatchEvent(new Event("poster-layout-changing"));
        window.cancelFitQueue?.();
        apply();
        dirty = true;
        clearTimeout(timer);
        if (!dragging) timer = setTimeout(save, 300);
    }

    function setShares(row, shares) {
        const style = getComputedStyle(row.element);
        const total = row.element.clientWidth - Number.parseFloat(style.paddingLeft)
            - Number.parseFloat(style.paddingRight)
            - (Number.parseFloat(style.columnGap) || 0) * (row.items.length - 1);
        row.items.forEach((item, index) => {
            item.style.flex = `0 0 ${total * shares[index]}px`;
            item.style.minWidth = `${layout.clientWidth * 0.2}px`;
        });
    }

    function apply() {
        const style = getComputedStyle(layout);
        const gap = Number.parseFloat(style.columnGap);
        const offsets = panes.length === 2
            ? [sizing.left, -sizing.left]
            : [sizing.left, -sizing.left - sizing.right, sizing.right];
        layout.style.gridTemplateColumns = columnShares.map((share, index) =>
            `calc((100% - ${(panes.length - 1) * gap}px) * ${share} + ${offsets[index] * 100}%)`).join(" ");
        if (bottom) {
            const rowGap = Number.parseFloat(style.rowGap);
            layout.style.gridTemplateRows =
                `calc((100% - ${rowGap}px) * ${topShare} - ${sizing.bottom * 100}%) `
                + `calc((100% - ${rowGap}px) * ${1 - topShare} + ${sizing.bottom * 100}%)`;
        }
        for (const handle of splitHandles) {
            const share = legacySplit(handle.id) ? sizing[handle.id] : sizing.splits?.[handle.id];
            if (share == null) continue;
            const parent = handle.first.parentElement;
            const style = getComputedStyle(parent);
            const siblings = children(parent);
            const others = siblings.filter(section =>
                section !== handle.first && section !== handle.second);
            const total = parent.clientHeight - Number.parseFloat(style.paddingTop)
                - Number.parseFloat(style.paddingBottom)
                - (Number.parseFloat(style.rowGap) || 0) * (siblings.length - 1)
                - others.reduce((sum, section) => sum + section.offsetHeight, 0);
            handle.first.style.flex = `0 0 ${total * share}px`;
            handle.second.style.flex = `0 0 ${total * (1 - share)}px`;
            for (const section of [handle.first, handle.second]) {
                section.style.minHeight = "0";
            }
        }
        for (const row of rows) {
            const shares = sizing.sections[row.element.id];
            if (shares) {
                // Keep the 20%-of-layout minimum after a font or layout-size change.
                const rowStyle = getComputedStyle(row.element);
                const total = row.element.clientWidth - Number.parseFloat(rowStyle.paddingLeft)
                    - Number.parseFloat(rowStyle.paddingRight)
                    - (Number.parseFloat(rowStyle.columnGap) || 0) * (row.items.length - 1);
                const minimum = Math.min(1 / shares.length,
                    layout.clientWidth * 0.2 / Math.max(1, total));
                const excess = shares.reduce((sum, share) => sum + Math.max(0, share - minimum), 0);
                const available = 1 - minimum * shares.length;
                const adjusted = shares.map(share =>
                    minimum + (excess > 0 ? Math.max(0, share - minimum) * available / excess : available / shares.length));
                setShares(row, adjusted);
            }
        }
        position();
    }

    function setHandlesVisible(visible) {
        handlesVisible = visible;
        for (const handle of handles) {
            handle.separator.hidden = !visible;
            handle.toggle.setAttribute("aria-expanded", String(visible));
        }
    }

    function showOnlyHandle(activeHandle) {
        handlesVisible = false;
        for (const handle of handles) {
            const visible = handle === activeHandle;
            handle.separator.hidden = !visible;
            handle.toggle.setAttribute("aria-expanded", String(visible));
        }
    }

    function addHandle(id, axis, label, first, second, kind, row = null, index = null,
        firstGroup = [first]) {
        const gutter = document.createElement("div");
        gutter.className = `resize-gutter resize-${axis}`;
        gutter.dataset.resize = id;
        const toggle = document.createElement("button");
        toggle.type = "button";
        toggle.className = "resize-toggle";
        toggle.setAttribute("aria-label", `Resize ${label.toLowerCase()}`);
        toggle.setAttribute("aria-expanded", "false");
        toggle.title = "Show or hide resize handles. Use arrow keys to resize; Home/End set limits.";
        const separator = document.createElement("div");
        separator.id = `resize-${id}`;
        separator.className = "resize-handle";
        separator.hidden = true;
        separator.tabIndex = 0;
        separator.setAttribute("role", "separator");
        separator.setAttribute("aria-orientation", axis === "x" ? "vertical" : "horizontal");
        separator.setAttribute("aria-label", label);
        separator.setAttribute("aria-controls", [...firstGroup, second].map(item => item.id).join(" "));
        separator.title = "Drag or use arrow keys to resize. Home/End set limits; Escape hides.";
        gutter.append(toggle, separator);
        overlay.append(gutter);
        const handle = {id, axis, first, second, firstGroup, kind, row, index, gutter, toggle, separator};
        handles.push(handle);
        function startDrag(event) {
            if (event.button !== 0 || dragging) return;
            const firstBounds = bounds(first);
            const secondBounds = bounds(second);
            dragging = {
                handle, pointer: event.pointerId,
                start: event[axis === "x" ? "clientX" : "clientY"],
                layoutSize: bounds(layout)[axis === "x" ? "width" : "height"],
                value: current(handle),
                pair: axis === "x" ? firstBounds.width + secondBounds.width
                    : firstBounds.height + secondBounds.height,
                moved: false,
            };
            showOnlyHandle(handle);
            clearTimeout(timer);
            event.currentTarget.setPointerCapture(event.pointerId);
            separator.focus();
            event.preventDefault();
        }
        function moveDrag(event) {
            if (!dragging || dragging.handle !== handle || dragging.pointer !== event.pointerId) return;
            const delta = event[axis === "x" ? "clientX" : "clientY"] - dragging.start;
            if (!dragging.moved && Math.abs(delta) < 2) return;
            dragging.moved = true;
            move(handle, dragging.value, delta, dragging.layoutSize, dragging.pair);
        }
        function finish(event) {
            if (!dragging || dragging.handle !== handle || dragging.pointer !== event.pointerId) return;
            const moved = dragging.moved;
            const target = event.currentTarget;
            dragging = null;
            if (target.hasPointerCapture(event.pointerId)) target.releasePointerCapture(event.pointerId);
            if (document.activeElement === separator) toggle.focus();
            setHandlesVisible(false);
            if (moved || dirty) {
                clearTimeout(timer);
                save();
            }
        }
        separator.addEventListener("pointerdown", startDrag);
        separator.addEventListener("pointermove", moveDrag);
        for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) {
            separator.addEventListener(type, finish);
        }
        function resizeByKeyboard(event) {
            if (event.key === "Escape") {
                setHandlesVisible(false);
                event.preventDefault();
                return;
            }
            const negative = axis === "x" ? "ArrowLeft" : "ArrowUp";
            const positive = axis === "x" ? "ArrowRight" : "ArrowDown";
            if (![negative, positive, "Home", "End"].includes(event.key)) return;
            const direction = event.key === negative ? -1 : 1;
            const size = bounds(layout)[axis === "x" ? "width" : "height"];
            const pair = axis === "x" ? bounds(first).width + bounds(second).width
                : bounds(first).height + bounds(second).height;
            const reversed = handle.id === "right" || handle.kind === "bottom";
            const limit = (event.key === "Home" ? -Infinity : Infinity) * (reversed ? -1 : 1);
            move(handle, current(handle),
                ["Home", "End"].includes(event.key) ? limit
                    : direction * (event.shiftKey ? 10 : 1), size, pair);
            event.preventDefault();
        }
        toggle.addEventListener("keydown", resizeByKeyboard);
        separator.addEventListener("keydown", resizeByKeyboard);
        toggle.addEventListener("click", () => setHandlesVisible(!handlesVisible));
        return handle;
    }

    function current(handle) {
        if (handle.kind === "columns" || handle.kind === "bottom") return sizing[handle.id];
        if (handle.kind === "split") {
            return bounds(handle.first).height / (bounds(handle.first).height + bounds(handle.second).height);
        }
        return handle.row.items.map(item => bounds(item).width);
    }

    function move(handle, value, delta, size, pair) {
        if (handle.kind === "columns") {
            const other = handle.id === "left" ? "right" : "left";
            let offset = clamp(value + (handle.id === "left" ? delta : -delta) / size, 0, 0.15);
            if (Math.abs(offset - sizing[other]) * bounds(layout).width <= 6) offset = sizing[other];
            sizing[handle.id] = offset;
        } else if (handle.kind === "bottom") {
            sizing.bottom = clamp(value - delta / size, 0, 0.15);
        } else if (handle.kind === "split") {
            const share = clamp(value + delta / pair, 0.25, 0.75);
            if (legacySplit(handle.id)) sizing[handle.id] = share;
            else (sizing.splits ??= {})[handle.id] = share;
        } else {
            const widths = value.slice();
            const minimum = bounds(layout).width * 0.2;
            const first = handle.index;
            const total = widths[first] + widths[first + 1];
            widths[first] = clamp(widths[first] + delta, minimum, total - minimum);
            widths[first + 1] = total - widths[first];
            const rowTotal = widths.reduce((sum, width) => sum + width, 0);
            sizing.sections[handle.row.element.id] = widths.map(width => width / rowTotal);
        }
        changed();
    }

    for (let index = 0; index < panes.length - 1; index++) {
        const id = index === 0 ? "left" : "right";
        addHandle(id, "x", `${id === "left" ? "Left" : "Right"} column width`,
            panes[index], panes[index + 1], "columns");
    }
    if (bottom) {
        addHandle("bottom", "y", "Bottom pane height", panes[0], bottom, "bottom",
            null, null, panes);
    }
    if (bottom?.classList.contains("horizontal")) {
        const containers = [bottom, ...bottom.querySelectorAll(".section-parent")];
        for (const element of containers) {
            if (getComputedStyle(element).flexDirection !== "row") continue;
            const items = children(element);
            if (items.length < 2) continue;
            const row = {element, items};
            rows.push(row);
            for (let index = 0; index < items.length - 1; index++) {
                addHandle(`${element.id}-${index}`, "x", `${items[index].id} section width`,
                    items[index], items[index + 1], "sections", row, index);
            }
        }
    }
    for (const pane of panes) {
        if (getComputedStyle(pane).flexDirection !== "column") continue;
        const items = children(pane);
        for (let index = 0; index < items.length - 1; index++) {
            const first = items[index];
            const second = items[index + 1];
            const name = element => {
                const section = element.matches(".section-parent") ? children(element)[0] : element;
                return section.id === "methods" ? "Materials and Methods" : section.id.replaceAll("-", " ");
            };
            const firstName = name(first);
            const label = `${firstName[0].toUpperCase()}${firstName.slice(1)} and ${name(second)} height`;
            splitHandles.push(addHandle(first.id, "y", label, first, second, "split"));
        }
    }
    function position() {
        const layoutBounds = bounds(layout);
        const zoom = scale();
        overlay.style.setProperty("--resize-handle-size", `${Math.max(16, 8 / zoom)}px`);
        for (const handle of handles) {
            const firstBounds = handle.firstGroup.map(bounds);
            const first = {
                left: Math.min(...firstBounds.map(rect => rect.left)),
                right: Math.max(...firstBounds.map(rect => rect.right)),
                top: Math.min(...firstBounds.map(rect => rect.top)),
                bottom: Math.max(...firstBounds.map(rect => rect.bottom)),
            };
            const second = bounds(handle.second);
            let left, top, width, height;
            if (handle.axis === "x") {
                left = first.right;
                top = Math.max(first.top, second.top);
                width = second.left - first.right;
                height = Math.min(first.bottom, second.bottom) - top;
                if (width < 4 * zoom) {
                    left -= 4 * zoom;
                    width = 8 * zoom;
                }
            } else {
                left = Math.max(first.left, second.left);
                top = first.bottom;
                width = Math.min(first.right, second.right) - left;
                height = second.top - first.bottom;
            }
            Object.assign(handle.gutter.style, {
                left: `${(left - layoutBounds.left) / zoom}px`,
                top: `${(top - layoutBounds.top) / zoom}px`,
                width: `${width / zoom}px`, height: `${height / zoom}px`,
            });
            const value = current(handle);
            const column = handle.kind === "columns" || handle.kind === "bottom";
            handle.separator.setAttribute("aria-valuemin", String(column ? 0
                : handle.kind === "split" ? 25 : 20));
            handle.separator.setAttribute("aria-valuemax", String(column ? 15
                : handle.kind === "split" ? 75
                    : (value[handle.index] + value[handle.index + 1]) / layoutBounds.width * 100 - 20));
            handle.separator.setAttribute("aria-valuenow", (column ? value * 100
                : handle.kind === "split" ? value * 100
                    : value[handle.index] / layoutBounds.width * 100).toFixed(2));
            if (column) {
                handle.separator.setAttribute("aria-valuetext",
                    `${(value * 100).toFixed(2)}% ${handle.kind === "bottom" ? "upwards" : "inwards"} from the initial position`);
            }
        }
    }

    // Scratch-render API: never exposed on a normal editor page. The server must
    // render a dedicated preview with data-optimizer-preview="true" and printRender.
    if (document.body.dataset.optimizerPreview === "true"
        && document.body.dataset.printRender === "true") {
        apply();
        const baseline = structuredClone(sizing);
        const nodes = [...layout.querySelectorAll(".section, .section-parent")];
        const styles = nodes.map(node => [node, node.style.flex, node.style.minWidth, node.style.minHeight]);
        window.posterNativeSizing = {
            describe() {
                return {
                    sizing: structuredClone(baseline),
                    columns: panes.length,
                    bottom: Boolean(bottom),
                    splits: splitHandles.filter(h => children(h.first.parentElement).length === 2)
                        .map(h => ({id: h.id, legacy: legacySplit(h.id), initial: current(h)})),
                    rows: rows.map(row => {
                        const widths = row.items.map(item => bounds(item).width);
                        const total = widths.reduce((a,b) => a+b,0);
                        return {id: row.element.id, shares: widths.map(w => w / total)};
                    }),
                };
            },
            apply(candidate) {
                // Restore the original declarations before evaluating every full vector.
                for (const [node, flex, minWidth, minHeight] of styles) {
                    Object.assign(node.style, {flex, minWidth, minHeight});
                }
                for (const key of Object.keys(sizing)) delete sizing[key];
                Object.assign(sizing, structuredClone(candidate));
                apply();
            },
        };
    }

    if (document.body.dataset.printRender === "true" || document.body.dataset.purchased === "true"
        || document.body.dataset.readOnly === "true") {
        apply();
        overlay.remove();
        return;
    }

    const observer = new ResizeObserver(() => {
        if (pending) return;
        pending = true;
        requestAnimationFrame(() => {
            pending = false;
            apply();
        });
    });
    observer.observe(layout);
    for (const handle of handles) {
        observer.observe(handle.first);
        observer.observe(handle.second);
    }
    apply();
})();
