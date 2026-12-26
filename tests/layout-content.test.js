const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const {test} = require("node:test");
const vm = require("node:vm");

const source = readFileSync(new URL("../static/javascript/layout-content.js", `file://${__filename}`), "utf8");

async function settle() {
    for (let i = 0; i < 20; i++) await Promise.resolve();
}

function deferred() {
    let resolve;
    const promise = new Promise(done => { resolve = done; });
    return {promise, resolve};
}

function harness({pendingFit = false, suppress = false, feasible = true, unsavedSizing = false,
    userName = "Friend", announcement = Promise.resolve()} = {}) {
    const events = {};
    const windowEvents = {};
    const timers = new Map();
    const saves = [];
    const fits = [];
    const requests = [];
    const errors = [];
    const messages = [];
    const status = {textContent: ""};
    const body = {inert: false, dataset: {userName}};
    const poster = {inert: false};
    const toolbarControl = {inert: false};
    const previouslyInertControl = {inert: true};
    const graphicControls = {inert: false};
    const chat = {inert: false};
    let click;
    let reloads = 0;
    const button = {
        disabled: false,
        addEventListener: (name, handler) => { if (name === "click") click = handler; },
    };
    const section = {querySelector: () => editor, hasAttribute: () => false};
    const editor = {
        dataset: {section: "methods"},
        innerHTML: "Original text",
        addEventListener: (name, handler) => { events[name] = handler; },
        closest: () => section,
    };
    const layout = {dataset: {pid: "1"}};
    const window = {
        addEventListener: (name, handler) => { windowEvents[name] = handler; },
        location: {search: suppress ? "?suppress=true" : "", reload: () => { reloads++; }},
        posterResizeHasUnsavedChanges: () => unsavedSizing,
        wikkit: {say: message => { messages.push(message); return announcement; }},
    };
    let timerId = 0;
    vm.runInNewContext(source, {
        window,
        document: {
            body,
            createElement: () => ({
                textContent: "",
                get innerHTML() {
                    return this.textContent.replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;");
                },
            }),
            getElementById: id => id === "layout" ? layout
                : id === "auto-fit" ? button
                : id === "methods" ? section : id === "content-save-status" ? status : null,
            querySelectorAll: selector => selector === ".content[contenteditable='true'][data-section]"
                ? [editor]
                : selector === "#poster-container, #editor-controls > :not(#content-save-status), "
                    + "#graphics-dialog, #graphics-preview, #font-dialog, #theme-dialog, .graphic-controls"
                    ? [poster, toolbarControl, previouslyInertControl, graphicControls] : [],
            dispatchEvent() {},
        },
        Event,
        URLSearchParams,
        AbortController,
        console: {error: (...args) => errors.push(args)},
        setTimeout: handler => {
            timers.set(++timerId, handler);
            return timerId;
        },
        clearTimeout: id => timers.delete(id),
        fetch: async (url, options) => {
            const body = JSON.parse(options.body);
            requests.push({url, body});
            if (url === "/layout/content") {
                const response = deferred();
                saves.push({body, ...response});
                return response.promise;
            }
            if (pendingFit && url === "/magic/1/auto-fit") {
                const response = deferred();
                fits.push(response);
                return response.promise;
            }
            if (url === "/magic/1/optimize") {
                return {ok: true, json: async () => ({ok: true, feasible, saved: feasible})};
            }
            return {ok: true, json: async () => url.endsWith("/start")
                ? {ok: true, run_id: "run-1"}
                : {ok: true, conflicts: {}, command: {payload: {revisions: {}}}}};
        },
    });
    return {
        window, saves, fits, requests, errors, timers, body, button, status, messages,
        poster, toolbarControl, previouslyInertControl, graphicControls, chat,
        clickAutoFit: () => click?.(),
        get reloads() { return reloads; },
        beforeUnload() {
            const event = {
                defaultPrevented: false,
                preventDefault() { this.defaultPrevented = true; },
            };
            windowEvents.beforeunload?.(event);
            return event;
        },
        input(value) {
            editor.innerHTML = value;
            events.input();
        },
        grow(value) {
            editor.innerHTML = value;
            events["poster-graphic-growing"]();
        },
        saveResponse(index, ok = true) {
            saves[index].resolve({
                ok,
                json: async () => ok ? {ok: true, content: saves[index].body.content}
                    : {ok: false, detail: "Text save failed"},
            });
        },
    };
}

test("Auto-fit button saves text then optimizes once and reloads canonical layout", async () => {
    const h = harness();
    h.input("Edited text");
    const optimization = h.clickAutoFit();
    h.clickAutoFit();
    assert.equal(h.body.inert, false);
    assert.equal(h.poster.inert, true);
    assert.equal(h.toolbarControl.inert, true);
    assert.equal(h.graphicControls.inert, true);
    assert.equal(h.chat.inert, false);
    assert.equal(h.button.disabled, true);
    assert.equal(h.beforeUnload().defaultPrevented, true);
    await settle();
    h.saveResponse(0);
    await optimization;
    assert.deepEqual(h.requests.map(request => request.url), ["/layout/content", "/magic/1/optimize"]);
    assert.equal(h.reloads, 1);
    assert.equal(h.poster.inert, false);
    assert.equal(h.toolbarControl.inert, false);
    assert.equal(h.previouslyInertControl.inert, true);
    assert.equal(h.graphicControls.inert, false);
    assert.equal(h.button.disabled, false);
});

test("infeasible Auto-fit does not reload and restores editing", async () => {
    const h = harness({feasible: false});
    await h.clickAutoFit();
    assert.equal(h.reloads, 0);
    assert.match(h.status.textContent, /No feasible optimized layout/);
    assert.equal(h.errors.length, 1);
    assert.equal(h.poster.inert, false);
    assert.equal(h.toolbarControl.inert, false);
    assert.equal(h.previouslyInertControl.inert, true);
    assert.equal(h.graphicControls.inert, false);
    assert.equal(h.beforeUnload().defaultPrevented, false);
});

test("toolbar announces its distinct personalized spell before calling autofit", async () => {
    const announcement = deferred();
    const h = harness({userName: "Alex <Morgan>", announcement: announcement.promise});
    const optimization = h.clickAutoFit();
    await settle();
    assert.equal(h.body.inert, false);
    assert.equal(h.chat.inert, false);
    assert.equal(h.poster.inert, true);
    assert.equal(h.status.textContent, "Optimizing poster layout...");
    assert.equal(h.messages.length, 1);
    assert.match(h.messages[0], /Alex &lt;Morgan&gt;, I&rsquo;m casting a spell: <strong>Imagio cantio perspicuitas<\/strong>/);
    assert.match(h.messages[0], /effective and engaging/);
    assert.match(h.messages[0], /several minutes, so please be patient/);
    assert.match(h.messages[0], /don&rsquo;t close the browser window while I work/);
    assert.doesNotMatch(h.messages[0], /Imagio Ipsum altiore/);
    assert.equal(h.requests.filter(request => request.url.endsWith("/optimize")).length, 0);
    announcement.resolve();
    await optimization;
    assert.equal(h.requests.filter(request => request.url.endsWith("/optimize")).length, 1);
});

test("Auto-fit refuses unsaved sizing and preserves applied text when cancelling the queue", async () => {
    const h = harness({pendingFit: true, unsavedSizing: true});
    await h.window.queueFitProfile({overflowing_sections: ["methods"]});
    await settle();
    await h.clickAutoFit();
    assert.equal(h.requests.filter(request => request.url.endsWith("/optimize")).length, 0);
    const cancels = h.requests.filter(request => request.url.endsWith("/cancel"));
    assert.equal(cancels.length, 1);
    assert.equal(cancels[0].body.cancel_only, true);
    assert.equal(h.reloads, 0);
    assert.match(h.status.textContent, /Wait for layout and font changes/);
    assert.equal(h.messages.filter(message => message.includes("Imagio")).length, 0);
    h.fits[0].resolve({ok: true, json: async () => ({ok: true, sizings: {}})});
    await settle();
});

test("background auto-fit does not prompt when leaving a saved poster", async () => {
    const h = harness({pendingFit: true});
    assert.equal(h.beforeUnload().defaultPrevented, false);
    await h.window.queueFitProfile({overflowing_sections: ["methods"]});
    await settle();
    assert.equal(h.fits.length, 1);
    assert.equal(h.beforeUnload().defaultPrevented, false);
    h.fits[0].resolve({ok: true, json: async () => ({ok: true, sizings: {}})});
    await settle();
});

test("leaving prompts for unsaved and in-flight text but not after saving", async () => {
    const h = harness();
    h.input("Edited text");
    assert.equal(h.beforeUnload().defaultPrevented, true);
    const saving = h.window.flushPosterContent();
    assert.equal(h.beforeUnload().defaultPrevented, true);
    h.saveResponse(0);
    await saving;
    assert.equal(h.beforeUnload().defaultPrevented, false);
});

test("graphic growth marks the current size dirty for flushing", async () => {
    const h = harness();
    h.grow('<span data-width="101"></span>');
    assert.equal(h.beforeUnload().defaultPrevented, true);
    const saving = h.window.flushPosterContent();
    assert.equal(h.saves[0].body.content, '<span data-width="101"></span>');
    h.saveResponse(0);
    await saving;
    assert.equal(h.beforeUnload().defaultPrevented, false);
});

test("leaving still prompts after a text save fails", async () => {
    const h = harness();
    h.input("Edited text");
    const saving = h.window.flushPosterContent();
    const rejected = assert.rejects(saving, /Save your text changes/);
    h.saveResponse(0, false);
    await rejected;
    assert.equal(h.beforeUnload().defaultPrevented, true);
});

test("unsaved text is protected when auto-fit is suppressed", () => {
    const h = harness({suppress: true});
    assert.equal(h.beforeUnload().defaultPrevented, false);
    h.input("Edited text");
    assert.equal(h.beforeUnload().defaultPrevented, true);
});

test("flushing waits for a follow-up save started by an in-flight save", async () => {
    const h = harness();
    h.input("First edit");
    const firstFlush = h.window.flushPosterContent();
    h.input("Second edit");
    const secondFlush = h.window.flushPosterContent();
    h.saveResponse(0);
    await settle();
    assert.equal(h.saves.length, 2);
    assert.equal(h.saves[1].body.content, "Second edit");
    let finished = false;
    secondFlush.then(() => { finished = true; });
    await settle();
    assert.equal(finished, false);
    h.saveResponse(1);
    await Promise.all([firstFlush, secondFlush]);
    assert.deepEqual(h.errors, []);
});

test("failed cancellation remains observable but does not poison later cancellation and profiling", async () => {
    const h = harness();
    const profile = {overflowing_sections: ["methods"]};
    await h.window.queueFitProfile(profile);
    await settle();
    h.input("Edited text");
    const failed = h.window.cancelFitQueue();
    const rejected = assert.rejects(failed, /Save your text changes/);
    await settle();
    h.saveResponse(0, false);
    await rejected;
    await assert.rejects(h.window.waitFitCancellation(), /Save your text changes/);
    assert.equal(h.errors.length, 2);

    const retry = h.window.flushPosterContent();
    h.saveResponse(1);
    await retry;
    await h.window.cancelFitQueue();
    await h.window.waitFitCancellation();
    await h.window.queueFitProfile(profile);
    assert.equal(h.requests.filter(request => request.url.endsWith("/start")).length, 2);
    assert.equal(h.errors.length, 2);
});
