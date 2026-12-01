(() => {
    "use strict";

    const form = document.getElementById("sharing-form");
    const status = document.getElementById("sharing-status");
    const lists = Array.from(document.querySelectorAll(".sharing-list"));
    document.getElementById("sharing-cancel")?.addEventListener("click", () => window.history.back());
    let dragged = null;
    let saving = false;

    async function post(url, data) {
        const response = await fetch(url, {
            method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify({pid: Number(form.dataset.pid), ...data}),
        });
        const result = await response.json();
        if (!response.ok || result.ok !== true) {
            const failed = result.failed?.length ? ` Failed: ${result.failed.join(", ")}.` : "";
            throw new Error((result.message || result.detail || "Sharing could not be saved.") + failed);
        }
        return result;
    }

    async function move(item, target) {
        if (saving || item.parentElement === target) return;
        saving = true;
        status.textContent = "Saving sharing privilege...";
        try {
            await post("/posters/sharing", {
                email: item.dataset.email, editor: target.dataset.editor === "true",
            });
            target.append(item);
            const sorted = Array.from(target.children).sort((a, b) =>
                a.dataset.name.toLocaleLowerCase().localeCompare(b.dataset.name.toLocaleLowerCase())
                || a.dataset.email.toLocaleLowerCase().localeCompare(b.dataset.email.toLocaleLowerCase()));
            target.append(...sorted);
            item.querySelector("button").textContent =
                `Move to ${target.dataset.editor === "true" ? "Can view" : "Can also edit"}`;
            status.textContent = "Sharing privilege saved.";
        } catch (error) {
            console.error("Could not change sharing privilege", error);
            status.textContent = error.message;
        } finally {
            saving = false;
        }
    }

    for (const list of lists) {
        list.addEventListener("dragstart", event => {
            const item = event.target.closest("li");
            if (!item || saving) {
                event.preventDefault();
                return;
            }
            dragged = item;
            event.dataTransfer.effectAllowed = "move";
            event.dataTransfer.setData("text/plain", item.dataset.email);
        });
        list.addEventListener("dragend", () => { dragged = null; });
        list.addEventListener("dragover", event => {
            if (dragged && !saving) event.preventDefault();
        });
        list.addEventListener("drop", event => {
            event.preventDefault();
            if (dragged) void move(dragged, list);
        });
        list.addEventListener("click", event => {
            if (!event.target.closest(".sharing-move")) return;
            const item = event.target.closest("li");
            void move(item, lists.find(target => target !== list));
        });
    }

    form.addEventListener("submit", async event => {
        event.preventDefault();
        const button = form.querySelector('button[type="submit"]');
        button.disabled = true;
        status.textContent = "Sending invitations...";
        try {
            const result = await post("/posters/share", {
                emails: form.elements.emails.value,
                message: form.elements.message.value,
                expires: new Date(form.elements.expires.value).toISOString(),
                editor: form.elements.editor.value === "true",
            });
            // Reload the authoritative lists, including newly invited recipients.
            sessionStorage.setItem("poster-sharing-notice", result.message);
            window.location.reload();
        } catch (error) {
            console.error("Could not send sharing invitations", error);
            status.textContent = error.message;
        } finally {
            button.disabled = false;
        }
    });
    const notice = sessionStorage.getItem("poster-sharing-notice");
    if (notice) {
        status.textContent = notice;
        sessionStorage.removeItem("poster-sharing-notice");
    }
})();
