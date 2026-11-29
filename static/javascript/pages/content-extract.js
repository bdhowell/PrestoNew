(() => {
    "use strict";

    const status = document.querySelector("#extraction-status");
    const retry = document.querySelector("#retry-extraction");
    const pending = JSON.parse(document.querySelector("#extraction-files").textContent);
    let running = false;
    let leaving = false;
    let controller = null;

    function removeRetryButtons() {
        document.querySelectorAll("#chatlog button[data-extraction-retry]").forEach(button => button.remove());
    }

    removeRetryButtons();

    async function post(url) {
        const response = await fetch(url, {
            method: "POST", credentials: "same-origin",
            headers: {"Content-Type": "application/json"},
            body: "{}", signal: controller.signal,
        });
        const reply = await response.json();
        if (reply.say) {
            await window.wikkit.say(reply.say);
        }
        if (!response.ok && !reply.say) {
            throw new Error(reply.detail ?? "I&rsquo;m sorry, your content could not be read.");
        }
        return reply;
    }

    async function extract() {
        if (running) {
            return;
        }
        running = true;
        try {
            while (!leaving) {
                controller = new AbortController();
                const timer = setInterval(() => {
                    const name = document.createElement("span");
                    name.textContent = document.body.dataset.userName || "Friend";
                    window.wikkit.say(`<p>${name.innerHTML}, I&rsquo;m still reading through your content. Thanks for your patience.</p>`);
                }, 20000);
                try {
                    while (pending.length) {
                        const file = pending[0];
                        status.textContent = `Reading ${file.filename} (${pending.length} remaining)...`;
                        await post(`/content/extract/${file.sid}`);
                        pending.shift();
                    }
                    status.textContent = "Checking your extracted content...";
                    const reply = await post("/content/extracted");
                    if (reply.ok && reply.redirect) {
                        status.textContent = "Your content has been read.";
                        location.assign(preserveTemplateOrigin(reply.redirect));
                    } else {
                        status.textContent = "More source content is needed. Return to uploads to add files.";
                    }
                    return;
                } catch (error) {
                    if (leaving || error.name === "AbortError") {
                        return;
                    }
                    console.error("Source extraction failed", error);
                    status.textContent = error.message;
                } finally {
                    clearInterval(timer);
                }

                let answer;
                do {
                    const name = document.createElement("span");
                    name.textContent = document.body.dataset.userName || "Friend";
                    let waiting = true;
                    const announcement = window.wikkit.say(
                        `<p>${name.innerHTML}, I&rsquo;m sorry but I had a problem extracting your content. `
                        + 'Please click the button below to try again. <br><button data-sends="try again" '
                        + 'data-extraction-retry>Try Again</button></p>',
                    );
                    const response = window.wikkit.requestResponse().then(value => {
                        waiting = false;
                        return value;
                    }, error => {
                        waiting = false;
                        throw error;
                    });
                    [, answer] = await Promise.all([
                        announcement.then(() => {
                            if (waiting && !leaving) {
                                retry.hidden = false;
                                retry.disabled = false;
                            }
                        }),
                        response,
                    ]);
                    retry.hidden = true;
                    retry.disabled = true;
                    removeRetryButtons();
                } while (!leaving && answer.trim().toLowerCase() !== "try again");
                if (leaving) {
                    return;
                }
            }
        } catch (error) {
            if (!leaving) {
                console.error("Could not request an extraction retry", error);
                status.textContent = "Wikkit could not request a retry. Please reload this page.";
            }
        } finally {
            retry.hidden = true;
            retry.disabled = true;
            removeRetryButtons();
            running = false;
        }
    }

    retry.addEventListener("click", () => {
        document.querySelector("#chatlog button[data-extraction-retry]:not(:disabled)")?.click();
    });
    window.addEventListener("pagehide", () => {
        leaving = true;
        controller?.abort();
        removeRetryButtons();
    }, {capture: true});
    extract();
})();
