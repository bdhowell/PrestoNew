(() => {
    "use strict";

    const root = document.getElementById("review") || document.getElementById("layout");
    const status = document.getElementById("content-save-status");
    const pid = Number(root?.dataset.pid);
    const editors = [...document.querySelectorAll("[data-section-alias]")];
    const states = new Map(editors.map(element => [element, {
        saved: element.textContent.trim(), dirty: false, saving: null, timer: null,
    }]));

    function report(message) {
        if (status) status.textContent = message;
    }

    async function save(element) {
        const state = states.get(element);
        while (state.saving) {
            if (!await state.saving) return false;
        }
        if (!state.dirty) return true;
        const alias = element.textContent.trim();
        if (!alias || alias.length > 200) {
            element.setAttribute("aria-invalid", "true");
            report("Section names must contain 1 to 200 characters.");
            return false;
        }
        element.removeAttribute("aria-invalid");
        if (alias === state.saved) {
            state.dirty = false;
            return true;
        }
        state.saving = (async () => {
            try {
                const response = await fetch("/layout/section-alias", {
                    method: "POST", credentials: "same-origin",
                    headers: {"Content-Type": "application/json"},
                    body: JSON.stringify({pid, section: element.dataset.sectionAlias, alias}),
                });
                const result = await response.json();
                if (!response.ok || result.ok !== true || result.alias !== alias) {
                    throw new Error(result.detail || "The section name could not be saved.");
                }
                state.saved = alias;
                state.dirty = element.textContent.trim() !== alias;
                report(state.dirty ? "Saving changes..." : "Changes saved.");
                document.dispatchEvent(new Event("poster-layout-updated"));
                return true;
            } catch (error) {
                console.error("Could not save poster section name", element.dataset.sectionAlias, error);
                report("Section name could not be saved. Please try again.");
                return false;
            }
        })();
        const saved = await state.saving;
        state.saving = null;
        if (saved && state.dirty) return save(element);
        return saved;
    }

    for (const element of editors) {
        element.addEventListener("keydown", event => {
            if (event.key === "Enter" && !event.isComposing) {
                event.preventDefault();
                element.blur();
            }
        });
        element.addEventListener("input", () => {
            const state = states.get(element);
            state.dirty = true;
            const value = element.textContent.trim();
            const link = element.closest("section[id]")
                && document.querySelector(`nav[aria-label="Poster sections"] a[href="#${element.closest("section[id]").id}"]`);
            if (link && value) link.textContent = value;
            clearTimeout(state.timer);
            state.timer = setTimeout(() => {
                state.timer = null;
                save(element);
            }, 300);
            report("Saving changes...");
        });
        element.addEventListener("blur", () => {
            const state = states.get(element);
            clearTimeout(state.timer);
            state.timer = null;
            save(element);
        });
    }

    window.sectionAliases = {
        async flush() {
            let pending;
            do {
                for (const [element, state] of states) {
                    clearTimeout(state.timer);
                    state.timer = null;
                    if (!await save(element)) {
                        element.focus();
                        throw new Error(element.getAttribute("aria-invalid") === "true"
                            ? "Section names must contain 1 to 200 characters."
                            : "Your section name could not be saved. Please try again.");
                    }
                }
                pending = [...states.values()].some(state =>
                    state.dirty || state.saving || state.timer);
            } while (pending);
        },
    };
    window.addEventListener("beforeunload", event => {
        if ([...states.values()].some(state => state.dirty || state.saving)) {
            event.preventDefault();
            event.returnValue = "";
        }
    });
})();
