(() => {
    "use strict";

    const message = document.querySelector(".poster-message");
    let downloading = false;

    async function downloadPoster(link) {
        if (downloading) return;
        downloading = true;
        message.textContent = "Preparing your printable PDF...";
        try {
            const endpoint = new URL(link.dataset.downloadUrl || link.href, location.href);
            await window.downloadPosterPdf(endpoint.searchParams.get("pid"));
            const name = document.createElement("span");
            name.textContent = link.dataset.posterName;
            await window.wikkit.say(`<p>I&rsquo;ve downloaded a copy of ${name.innerHTML}.</p>`);
            message.textContent = "";
        } catch (error) {
            if (error.redirect) {
                window.location.assign(error.redirect);
                return;
            }
            console.error("Poster download failed", error);
            if (error.say) {
                await window.wikkit.say(error.say);
                message.textContent = "";
            } else {
                message.textContent = error.message;
            }
        } finally {
            downloading = false;
        }
    }

    for (const link of document.querySelectorAll("[data-download-poster]")) {
        link.addEventListener("click", event => {
            event.preventDefault();
            downloadPoster(link);
        });
    }
    const automatic = document.querySelector("[data-auto-download]");
    if (automatic) {
        const url = new URL(location.href);
        url.searchParams.delete("download");
        history.replaceState(null, "", url);
        downloadPoster(automatic);
    }

    async function post(url, body) {
        const response = await fetch(url, {
            method: "POST",
            credentials: "same-origin",
            headers: { "Content-Type": "application/json", Accept: "application/json" },
            body: JSON.stringify(body),
        });
        const reply = await response.json();
        if (reply.say) {
            await window.wikkit.say(reply.say);
        }
        if (!response.ok) {
            throw new Error(reply.detail ?? "The request failed. Please try again.");
        }
        return reply;
    }

    document.querySelector("[data-new-poster]").addEventListener("click", async (event) => {
        const button = event.currentTarget;
        button.disabled = true;
        message.textContent = "";
        try {
            const reply = await post("/posters/create", {});
            if (reply.ok && reply.redirect) {
                location.assign(reply.redirect);
            }
        } catch (error) {
            console.error("New poster request failed", error);
            message.textContent = error.message;
        } finally {
            button.disabled = false;
        }
    });

    for (const button of document.querySelectorAll("[data-share-poster]")) {
        button.addEventListener("click", () => {
            location.assign(`/posters/sharing?pid=${button.dataset.sharePoster}`);
        });
    }

    let confirmingPosterAction = false;
    function setConfirmationPending(pending) {
        confirmingPosterAction = pending;
        document.querySelectorAll("[data-delete-poster], [data-buy-poster]")
            .forEach(button => { button.disabled = pending; });
    }

    for (const button of document.querySelectorAll("[data-buy-poster]")) {
        button.addEventListener("click", async () => {
            if (confirmingPosterAction) return;
            setConfirmationPending(true);
            try {
                if (await window.confirmPosterPurchase()) {
                    location.assign(`/account/download?pid=${encodeURIComponent(button.dataset.buyPoster)}`);
                }
            } catch (error) {
                console.error("Could not start poster purchase", error);
                window.wikkit.say(error.say || "<p>I couldn&rsquo;t complete that request. Please try again.</p>");
            } finally {
                setConfirmationPending(false);
            }
        });
    }

    for (const button of document.querySelectorAll("[data-delete-poster]")) {
        button.addEventListener("click", async () => {
            if (confirmingPosterAction) return;
            setConfirmationPending(true);
            message.textContent = "";
            try {
                const pid = Number(button.dataset.deletePoster);
                const prompt = await post("/posters/delete", { pid });
                if (prompt.confirmation_required) {
                    const response = await window.wikkit.requestResponse();
                    const reply = await post("/posters/delete", { pid, response });
                    if (reply.deleted) {
                        button.closest("[data-poster-id]").remove();
                        if (!document.querySelector("[data-poster-id]")) {
                            const empty = document.createElement("p");
                            empty.textContent = "No posters to display.";
                            document.querySelector(".poster-items").appendChild(empty);
                        }
                    }
                }
            } catch (error) {
                console.error("Poster deletion failed", error);
                message.textContent = error.message;
            } finally {
                setConfirmationPending(false);
            }
        });
    }

    for (const frame of document.querySelectorAll("iframe[data-thumbnail]")) {
        const fit = () => {
            const poster = frame.contentDocument?.querySelector(".poster-document");
            if (!poster) {
                console.error("Poster thumbnail could not be loaded", frame.src);
                frame.parentElement.textContent = "Preview unavailable";
                return;
            }
            const width = Number(poster.dataset.width);
            const height = Number(poster.dataset.height);
            const scale = Math.min(frame.parentElement.clientWidth / width, frame.parentElement.clientHeight / height);
            frame.style.width = `${width}px`;
            frame.style.height = `${height}px`;
            frame.style.transform = `scale(${scale})`;
            frame.style.left = `${(frame.parentElement.clientWidth - width * scale) / 2}px`;
            frame.style.top = `${(frame.parentElement.clientHeight - height * scale) / 2}px`;
            frame.style.visibility = "visible";
        };
        frame.addEventListener("load", fit);
        new ResizeObserver(() => {
            if (frame.style.visibility === "visible") {
                fit();
            }
        }).observe(frame.parentElement);
        if (frame.contentDocument?.readyState === "complete" && frame.contentDocument.querySelector(".poster-document")) {
            fit();
        }
    }
})();
