(() => {
    "use strict";

    const poster = JSON.parse(document.querySelector("#optimization-poster").textContent);
    const status = document.querySelector("#optimization-status");
    const remaining = document.querySelector("#optimization-remaining");
    const details = document.querySelector("#optimization-details");
    const outcome = document.querySelector("#optimization-outcome");
    const reasons = document.querySelector("#optimization-reasons");
    const retry = document.querySelector("#retry-optimization");
    const next = document.querySelector("#continue-review");
    const steps = [...document.querySelectorAll("#optimization-steps [data-stage]")];
    let running = false;
    let leaving = false;
    let controller = null;
    let currentStage = null;
    let resultReceived = false;

    function showStep(stage) {
        const index = steps.findIndex(step => step.dataset.stage === stage);
        if (index < 0) throw new Error("The optimizer reported an unknown step.");
        currentStage = stage;
        for (const [position, step] of steps.entries()) {
            step.removeAttribute("aria-current");
            if (position === index) step.setAttribute("aria-current", "step");
        }
        status.textContent = steps[index].textContent;
        const pending = steps.slice(index + 1).map(step => step.textContent);
        remaining.textContent = pending.length ? `Still to come: ${pending.join(" ")}` : "Finishing the final checks and save.";
    }

    function addReason(text) {
        const item = document.createElement("li");
        item.textContent = text;
        reasons.append(item);
    }

    function violationDescription(key, value) {
        const labels = {
            empty_space: "Section occupancy is below the required minimum of 60%",
            overflow_x: "Content extends beyond its available width",
            overflow_y: "Content extends beyond its available height",
            legibility: "A graphic cannot meet its minimum legible size",
        };
        const parts = key.split("/");
        const section = parts[0] === "section" ? `${parts[1].replaceAll("_", " ")}: ` : "";
        return `${section}${labels[parts.at(-1)] || "A layout constraint could not be satisfied"} `
            + `(${key}; residual ${Number(value).toPrecision(3)}).`;
    }

    async function finish(event) {
        resultReceived = true;
        const saved = event.type === "complete" && event.feasible && event.saved;
        status.textContent = saved ? "Your optimized poster is ready." : "Your poster could not be optimized.";
        remaining.textContent = "";
        steps.forEach(step => step.removeAttribute("aria-current"));
        details.hidden = false;
        next.hidden = false;
        retry.hidden = saved;
        outcome.textContent = saved
            ? "A feasible layout was saved. Continue to review and edit your poster."
            : event.type === "error"
                ? "No successful optimization result was confirmed. You can try again or continue to inspect and edit your saved poster."
                : "No optimized layout was saved. You can try again or continue to edit your poster manually.";
        if (event.type === "error") {
            addReason(event.reason || event.detail);
            const step = steps.find(item => item.dataset.stage === (event.stage || currentStage));
            if (step) addReason(`Stopped while attempting to: ${step.textContent}`);
        } else {
            for (const [key, value] of Object.entries(event.violations || {})) {
                addReason(violationDescription(key, value));
            }
            const endings = {
                evaluation_limit: "The layout-evaluation budget was reached",
                iteration_limit: "The search iteration limit was reached",
                step_limit: "No further improvements were found at the allowed adjustment sizes",
                fixed: "No adjustable layout parameters were available",
            };
            addReason(`${event.evaluations} layouts evaluated. ${endings[event.termination] || event.termination}.`);
        }
        await window.wikkit.say(saved
            ? "<p>I&rsquo;ve finished optimizing your poster. Use Continue to Poster to review and edit it.</p>"
            : "<p>I couldn&rsquo;t optimize your poster. The details are below. "
                + "You can use Try Again, or Continue to Poster to edit it manually.</p>");
    }

    async function optimize() {
        if (running) return;
        running = true;
        resultReceived = false;
        retry.disabled = true;
        retry.hidden = true;
        next.hidden = true;
        details.hidden = true;
        reasons.replaceChildren();
        currentStage = null;
        controller = new AbortController();
        let terminal = false;
        try {
            showStep("preview");
            const name = document.createElement("span");
            name.textContent = document.body.dataset.userName || "Friend";
            await window.wikkit.say(
                `<p>${name.innerHTML}, I&rsquo;m casting a major spell: <strong>Imagio Ipsum altiore</strong> `
                + "to ensure your poster is effective and engaging.</p>"
                + "<p>This spell may take several minutes, so please be patient. "
                + "Please don&rsquo;t close the browser window while I work.</p>",
            );
            if (leaving) return;
            const response = await fetch(`/content/optimize/${poster.pid}`, {
                method: "POST", credentials: "same-origin",
                headers: {"Content-Type": "application/json"}, body: "{}",
                signal: controller.signal,
            });
            if (!response.ok) {
                const error = await response.json();
                throw new Error(error.detail || "Your poster could not be prepared for optimization.");
            }
            if (!response.body) throw new Error("Optimization progress is unavailable.");
            const reader = response.body.getReader();
            const decoder = new TextDecoder();
            let buffer = "";
            async function consume(line) {
                if (!line.trim()) return;
                const event = JSON.parse(line);
                if (terminal) throw new Error("Unexpected progress after optimization finished.");
                if (event.type === "progress") showStep(event.stage);
                else if (event.type === "complete" || event.type === "error") {
                    terminal = true;
                    await finish(event);
                }
            }
            while (true) {
                const {done, value} = await reader.read();
                buffer += decoder.decode(value || new Uint8Array(), {stream: !done});
                const lines = buffer.split("\n");
                buffer = lines.pop();
                for (const line of lines) await consume(line);
                if (done) break;
            }
            if (buffer.trim()) await consume(buffer);
            if (!terminal) throw new Error("The connection ended before optimization finished. No result was confirmed.");
        } catch (error) {
            if (!leaving && error.name !== "AbortError") {
                console.error("Poster optimization failed", error);
                await finish({type: "error", reason: error.message, stage: currentStage});
            }
        } finally {
            running = false;
            retry.disabled = false;
        }
    }

    retry.addEventListener("click", () => optimize());
    next.addEventListener("click", () => window.location.assign(preserveTemplateOrigin("/content/review")));
    window.addEventListener("beforeunload", event => {
        if (running && !resultReceived) {
            event.preventDefault();
            event.returnValue = "";
        }
    });
    window.addEventListener("pagehide", () => {
        leaving = true;
        controller?.abort();
    });
    optimize();
})();
