(() => {
    "use strict";

    const dialog = document.querySelector("#conference-results");
    const options = document.querySelector("#conference-results-options");
    const status = document.querySelector("#conference-results-status");
    const ok = document.querySelector("#conference-results-ok");
    const cancel = document.querySelector("#conference-results-cancel");
    const message = document.querySelector(".poster-message");
    let active = false;

    async function post(url, body) {
        const response = await fetch(url, {
            method: "POST",
            credentials: "same-origin",
            headers: { "Content-Type": "application/json", Accept: "application/json" },
            body: JSON.stringify(body),
        });
        const result = await response.json();
        if (!response.ok) throw new Error(result.detail || "The request failed. Please try again.");
        return result;
    }

    function selectConference(items) {
        options.replaceChildren();
        status.textContent = items.length ? "Select a conference or fair." : "No matching conferences or fairs were found.";
        ok.disabled = true;
        items.forEach((item, index) => {
            const label = document.createElement("label");
            const input = document.createElement("input");
            input.type = "radio";
            input.name = "conference-result";
            input.value = String(index);
            input.addEventListener("change", () => { ok.disabled = false; });
            label.append(input, document.createTextNode(
                ` ${item.name} — ${item.location} — ${item.purpose} — ${item.starts === item.ends ? item.starts : `${item.starts} – ${item.ends}`}`,
            ));
            options.appendChild(label);
        });
        return new Promise(resolve => {
            const finish = value => {
                dialog.removeEventListener("close", closed);
                ok.removeEventListener("click", accepted);
                cancel.removeEventListener("click", cancelled);
                if (dialog.open) dialog.close();
                resolve(value);
            };
            const closed = () => finish(null);
            const cancelled = () => finish(null);
            const accepted = () => {
                const selected = options.querySelector("input:checked");
                if (selected) finish(Number(selected.value));
            };
            dialog.addEventListener("close", closed);
            ok.addEventListener("click", accepted);
            cancel.addEventListener("click", cancelled);
            dialog.showModal();
        });
    }

    document.querySelectorAll("[data-set-conference]").forEach(button => {
        button.addEventListener("click", async () => {
            if (active) return;
            active = true;
            button.disabled = true;
            message.textContent = "";
            try {
                await window.wikkit.execute({ does: "show-chat" });
                await window.wikkit.say("<p>Please tell me what you know about your conference or fair, such as its name, location, purpose, or dates.</p>");
                const criteria = await window.wikkit.requestResponse();
                message.textContent = "Searching for conferences and fairs...";
                const pid = button.dataset.setConference;
                const found = await post(`/conferences/poster/${pid}/search`, { criteria });
                message.textContent = "";
                const index = await selectConference(found.conferences);
                if (index === null) return;
                const result = await post(`/conferences/poster/${pid}/select`, { index, search_id: found.search_id });
                button.parentElement.textContent = `Conference: ${result.conference.name}`;
                await window.wikkit.say("<p>Your conference has been set.</p>");
            } catch (error) {
                console.error("Conference selection failed", error);
                message.textContent = error.message;
            } finally {
                active = false;
                button.disabled = false;
            }
        });
    });
})();
