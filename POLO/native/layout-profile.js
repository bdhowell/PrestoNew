(() => {
    "use strict";

    const layout = document.getElementById("layout");
    if (!layout) return;
    if (["true", "yes"].includes(new URLSearchParams(window.location.search).get("suppress"))) return;

    const pid = Number(layout.dataset.pid);
    const interval = Number(layout.dataset.profileValidationInterval);
    const status = document.getElementById("content-save-status");
    const attentionClass = "layout-profile-attention";
    const overflowClass = "layout-profile-overflow";
    const contextTargetClass = "layout-profile-context-target";
    const labels = {
        abstract: "Abstract",
        acknowledgements: "Acknowledgements",
        conclusion: "Conclusion",
        introduction: "Introduction",
        information: "Additional Information",
        methods: "Materials and Methods",
        results: "Results",
        plans: "(Additional Information QR code)",
        citations: "Literature Cited",
        title: "Title",
    };
    let timer = null;
    let revision = 0;
    let activeSection = null;
    let contextMenu = null;
    let contentTimer = null;
    let latestProfile = null;
    let loadOverflow = null;
    let previousOverflow = new Set();
    const editedSections = new Set();

    if (!Number.isSafeInteger(pid) || pid <= 0
        || !Number.isSafeInteger(interval) || interval < 0) {
        console.error("Could not initialize poster layout profiling", {
            pid: layout.dataset.pid,
            interval: layout.dataset.profileValidationInterval,
        });
        if (status) status.textContent = "Your layout could not be checked. Please reload to try again.";
        return;
    }

    function showMessage(lines) {
        const message = document.createElement("div");
        const intro = document.createElement("p");
        intro.textContent = "A little wizardly note: a few sections may need your attention.";
        message.append(intro);

        const list = document.createElement("ul");
        for (const line of lines) {
            const item = document.createElement("li");
            item.textContent = line;
            list.append(item);
        }
        message.append(list);
        const hint = document.createElement("p");
        hint.textContent = "Right-click (or Command-click on a Mac) a highlighted section for section-specific actions.";
        message.append(hint);

//         says += """
// <p>
// I can shorten, lengthen, or adjust the fit of any section of your poster.
// I can change the tone of any section to better suit your message. 
// I can also help you add images to sections of your poster—although I recommend you limit them to <em>Results</em>, and maybe <em>Methods and Materials</em>.
// </p>
// """

        if (typeof window.wikkit?.say === "function") {
            window.wikkit.say(message.innerHTML);
        } else if (status) {
            status.textContent = message.textContent;
        }
    }

    function sectionElement(name) {
        return document.getElementById(name === "conclusion" ? "conclusions" : name);
    }

    function sectionName(section) {
        return section.id === "conclusions" ? "conclusion" : section.id;
    }

    function closeContextMenu() {
        contextMenu?.remove();
        contextMenu = null;
        activeSection?.classList.remove(contextTargetClass);
        activeSection = null;
        document.documentElement.classList.remove("layout-context-menu-open");
    }

    function positionContextMenu(menu, x, y) {
        menu.style.left = `${x}px`;
        menu.style.top = `${y}px`;
        const bounds = menu.getBoundingClientRect();
        menu.style.left = `${Math.max(8, Math.min(x, innerWidth - bounds.width - 8))}px`;
        menu.style.top = `${Math.max(8, Math.min(y, innerHeight - bounds.height - 8))}px`;
    }

    function openContextMenu(section, x, y) {
        closeContextMenu();
        const editor = section.querySelector(".content[contenteditable='true']");
        const manual = section.hasAttribute("data-manual-adjustment");
        const menu = document.createElement("div");
        menu.id = "layout-context-menu";
        menu.setAttribute("role", "menu");
        menu.setAttribute("aria-label", `${labels[section.id] || section.id} actions`);

        for (const [action, label, available] of [
            ["auto-fit", "Auto-fit", manual || Boolean(editor && window.autoFitPoster)],
            ["resize-graphics", manual ? "Resize graphics" : "Resize graphics (not available yet)", manual],
            ["adjust-text", "Adjust text content", manual || Boolean(editor)],
        ]) {
            const button = document.createElement("button");
            button.type = "button";
            button.dataset.contextAction = action;
            button.setAttribute("role", "menuitem");
            button.textContent = label;
            button.disabled = !available;
            menu.append(button);
        }

        menu.addEventListener("click", event => {
            const button = event.target.closest("button[data-context-action]");
            if (!button || button.disabled) return;
            closeContextMenu();
            if (manual) {
                window.explainManualPosterAdjustment(section);
                return;
            }
            if (button.dataset.contextAction === "adjust-text" && editor?.isConnected) {
                editor.scrollIntoView({block: "nearest"});
                editor.focus({preventScroll: true});
            } else if (button.dataset.contextAction === "auto-fit") {
                window.autoFitPoster([editor.dataset.section]);
            }
        });
        document.body.append(menu);
        contextMenu = menu;
        activeSection = section;
        section.classList.add(contextTargetClass);
        document.documentElement.classList.add("layout-context-menu-open");
        positionContextMenu(menu, x, y);
        menu.querySelector("button:not(:disabled)")?.focus();
    }

    function applyProfile(profile, {saved = false} = {}) {
        if (!profile || !profile.sections || !Array.isArray(profile.overflowing_sections)
            || !Array.isArray(profile.underflowing_sections)
            || !Array.isArray(profile.oversized_graphics)) {
            throw new Error("The profiler returned invalid section measurements.");
        }

        if (saved) latestProfile = profile;
        const liveOverflow = new Set(profile.overflowing_sections);
        const liveUnderflow = new Set(profile.underflowing_sections);
        for (const section of layout.querySelectorAll(".section")) {
            if (section.clientHeight <= 0) continue;
            const name = sectionName(section);
            liveOverflow.delete(name);
            if (section.scrollHeight > section.clientHeight) liveOverflow.add(name);
        }
        for (const section of editedSections) {
            if (!layout.contains(section) || section.clientHeight <= 0) continue;
            const name = sectionName(section);
            liveUnderflow.delete(name);
        }
        const overflowing = liveOverflow;
        const underflowing = liveUnderflow;
        const oversized = new Set();
        for (const graphic of profile.oversized_graphics) {
            if (typeof graphic.section !== "string") {
                throw new Error("The profiler returned an invalid graphic measurement.");
            }
            oversized.add(graphic.section);
        }

        const attention = new Set([...overflowing, ...underflowing, ...oversized]);
        const outlined = new Set();
        const overflowOutlined = new Set();
        const feedback = [];
        for (const name of attention) {
            const section = sectionElement(name);
            if (!section?.classList.contains("section") || !layout.contains(section)) continue;
            outlined.add(section);
            if (overflowing.has(name) || oversized.has(name)) overflowOutlined.add(section);
            const shouldReport = loadOverflow === null ? saved
                : !loadOverflow.has(name) && !previousOverflow.has(name);
            if (overflowing.has(name) && shouldReport) {
                const label = labels[name] || name;
                feedback.push(`${label} is overflowing; try shortening its text or resizing a graphic.`);
            }
        }

        for (const section of layout.querySelectorAll(".section")) {
            const name = sectionName(section);
            const bounds = section.getBoundingClientRect();
            const scaleX = bounds.width / section.offsetWidth || 1;
            const scaleY = bounds.height / section.offsetHeight || 1;
            const graphics = section.querySelectorAll(".graphic");
            for (const [index, element] of graphics.entries()) {
                const measured = profile.sections[name]?.graphics?.[index];
                const oversizedGraphic = measured?.oversized || profile.oversized_graphics.some(
                    graphic => graphic.section === name && graphic.id && graphic.id === element.id,
                );
                const rect = element.getBoundingClientRect();
                const left = (rect.left - bounds.left) / scaleX - section.clientLeft + section.scrollLeft;
                const top = (rect.top - bounds.top) / scaleY - section.clientTop + section.scrollTop;
                const outside = section.clientHeight > 0 && section.clientWidth > 0
                    && (left < -0.75 || top < -0.75
                        || left + rect.width / scaleX > section.clientWidth + 0.75
                        || top + rect.height / scaleY > section.clientHeight + 0.75);
                if (oversizedGraphic || outside) {
                    outlined.add(section);
                    outlined.add(element);
                    overflowOutlined.add(section);
                    overflowOutlined.add(element);
                }
            }
        }

        closeContextMenu();
        for (const element of layout.querySelectorAll(`.${attentionClass}, .${overflowClass}, .${contextTargetClass}`)) {
            element.classList.toggle(attentionClass, outlined.has(element));
            element.classList.toggle(overflowClass, overflowOutlined.has(element));
            element.classList.remove(contextTargetClass);
        }
        for (const element of outlined) element.classList.add(attentionClass);
        for (const element of overflowOutlined) element.classList.add(overflowClass);
        if (saved && loadOverflow === null) loadOverflow = overflowing;
        previousOverflow = overflowing;
        if (feedback.length) showMessage(feedback);
    }

    async function profile(currentRevision) {
        try {
            await window.waitPosterOptimization?.();
            await window.waitFitCancellation?.();
            if (currentRevision !== revision) return;
            const response = await fetch(`/magic/${pid}/profile`, {
                credentials: "same-origin",
                cache: "no-store",
            });
            let result;
            try {
                result = await response.json();
            } catch {
                throw new Error("The profiler returned an invalid response.");
            }
            if (!response.ok) {
                throw new Error(result.detail || "Your layout could not be profiled.");
            }
            if (currentRevision === revision) {
                applyProfile(result, {saved: true});
                await window.queueFitProfile?.(result);
            }
        } catch (error) {
            console.error("Could not profile the edited poster layout", error);
            if (currentRevision === revision) {
                if (typeof window.wikkit?.say === "function") {
                    window.wikkit.say("<p>I couldn&rsquo;t check the layout just now. Please try again after your next edit.</p>");
                } else if (status) {
                    status.textContent = "Your layout could not be checked. Please try again after your next edit.";
                }
            }
        }
    }

    function problemSection(target) {
        const section = target instanceof Element ? target.closest(".section") : null;
        return section?.classList.contains(attentionClass) ? section : null;
    }

    document.addEventListener("pointerdown", event => {
        if (contextMenu && !contextMenu.contains(event.target)) closeContextMenu();
    });

    document.addEventListener("pointerdown", event => {
        const section = problemSection(event.target);
        if (!section) return;
        const modifiedClick = event.button === 0 && (event.metaKey || event.ctrlKey);
        if (event.button !== 2 && !modifiedClick) return;
        section.classList.add(contextTargetClass);
        if (modifiedClick) {
            event.preventDefault();
            openContextMenu(section, event.clientX, event.clientY);
        }
    });

    document.addEventListener("contextmenu", event => {
        const section = problemSection(event.target);
        if (!section) return;
        event.preventDefault();
        openContextMenu(section, event.clientX, event.clientY);
    });

    document.addEventListener("keydown", event => {
        if (event.key !== "Escape" || !contextMenu) return;
        closeContextMenu();
        event.preventDefault();
    });
    window.addEventListener("resize", closeContextMenu);
    document.getElementById("poster-container")?.addEventListener("scroll", closeContextMenu);

    function scheduleProfile(event) {
        window.cancelFitQueue?.({preserveApplied: Boolean(event?.detail?.preserveFitRequests)});
        const currentRevision = ++revision;
        clearTimeout(timer);
        timer = setTimeout(() => profile(currentRevision), interval);
    }

    function profileOnLoad() {
        Promise.resolve(window.posterGeometryReady).then(() => {
            if (revision === 0) scheduleProfile();
        }).catch(error => {
            console.error("Could not profile the initial poster layout", error);
            if (status) {
                status.textContent = "Your layout could not be checked. Please reload to try again.";
            }
        });
    }

    document.addEventListener("poster-layout-updated", scheduleProfile);
    layout.addEventListener("input", event => {
        const editor = event.target instanceof Element
            ? event.target.closest("[contenteditable='true'], [contenteditable='plaintext-only']") : null;
        const section = editor?.closest(".section");
        if (!section) return;
        window.cancelFitQueue?.();
        editedSections.add(section);
        ++revision;
        clearTimeout(timer);
        clearTimeout(contentTimer);
        contentTimer = setTimeout(() => {
            applyProfile(latestProfile || {
                sections: {},
                overflowing_sections: [],
                underflowing_sections: [],
                oversized_graphics: [],
            });
        }, interval);
    });
    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", profileOnLoad, {once: true});
    } else {
        profileOnLoad();
    }
})();
