const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { test } = require("node:test");
const vm = require("node:vm");

const common = readFileSync(new URL("../static/javascript/common.js", `file://${__filename}`), "utf8");
const evaluation = readFileSync(new URL("../static/javascript/pages/content-evaluate.js", `file://${__filename}`), "utf8");

function node() {
    return {
        children: [],
        textContent: "",
        get innerHTML() {
            return this.textContent.replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;");
        },
        hidden: false,
        append(...children) { this.children.push(...children); },
        prepend(...children) { this.children.unshift(...children); },
        remove() {},
        replaceChildren(...children) { this.children = children; },
        addEventListener(type, handler) { this[`on${type}`] = handler; },
        setAttribute() {},
        style: {setProperty() {}},
        get childElementCount() { return this.children.length; },
    };
}

async function evaluate(suitableCount, classification = "figure", failContinue = false, failEvaluation = false) {
    const nodes = {
        "#evaluation-poster": {...node(), textContent: '{"pid":1,"next_page":"/content/optimize"}'},
        "#evaluation-status": node(),
        "#graphic-evaluations": node(),
        "#evaluation-progress": node(),
        "#evaluation-progress-meter": node(),
        "#evaluation-remaining": node(),
        "#evaluation-summary": node(),
        "#evaluation-panes": node(),
        "#evaluation-preview": node(),
        "#evaluation-details": node(),
        "#retry-evaluation": node(),
    };
    const events = Array.from({length: suitableCount + 1}, (_, index) => {
        const rating = index < suitableCount ? "significantly" : "none";
        const section = {
            rating, explanation: "", supported_elements: [], limitations: [], suggested_improvements: [],
        };
        return {
            type: "result",
            source: {sid: index, category: "uploaded", filename: `image${index}.png`},
            evaluation: {
                image_analysis: {description: "", classification},
                evaluations: {materials_and_methods: section, results: section},
            },
        };
    });
    events.push({type: "complete"});
    const bytes = new TextEncoder().encode(events.map(event => JSON.stringify(event)).join("\n") + "\n");
    let read = false;
    const messages = [];
    const errors = [];
    let rejectResponse;
    let reloads = 0;
    let requests = 0;
    const context = vm.createContext({
        document: {
            querySelector: selector => nodes[selector], createElement: node,
        },
        window: {
            addEventListener() {},
            location: {reload: () => { reloads++; }},
            wikkit: {
                say: async message => {
                    if (failContinue === "say" && message.includes("<button")) throw new Error("Wikkit unavailable");
                    messages.push(message);
                },
                requestResponse: () => new Promise((resolve, reject) => {
                    if (failContinue === "closed") reject(new Error("Wikkit unavailable"));
                    else rejectResponse = reject;
                }),
            },
        },
        console: {error: (...args) => errors.push(args)},
        fetch: async () => {
            requests++;
            if (failEvaluation && requests === 1) return {ok: false, json: async () => ({detail: "Failed"})};
            read = false;
            return {
                ok: true,
                body: {getReader: () => ({
                    read: async () => {
                        if (read) return {done: true};
                        read = true;
                        return {done: false, value: bytes};
                    },
                })},
            };
        },
        AbortController,
        TextDecoder,
        Uint8Array,
        performance,
        setInterval,
        clearInterval,
    });
    vm.runInContext(common, context);
    vm.runInContext(evaluation, context);
    for (let i = 0; i < 10; i++) await new Promise(resolve => setImmediate(resolve));
    return {nodes, messages, errors, rejectResponse, getReloads: () => reloads, getRequests: () => requests};
}

test("evaluation completion handles suitable counts at and above the word threshold", async () => {
    for (const [count, display] of [[0, "Zero"], [20, "Twenty"], [21, "21"]]) {
        const {nodes, messages, errors} = await evaluate(count);
        assert.deepEqual(errors, []);
        assert.equal(nodes["#retry-evaluation"].hidden, true);
        assert.match(nodes["#evaluation-status"].textContent, /Graphic review complete:/);
        assert.ok(messages.some(message => message.includes(`${display} may be useful for your poster; one are not suitable`)));
    }
});

test("numberToWords returns text for counts above 20 and supports spelling them out", () => {
    const context = vm.createContext({});
    vm.runInContext(common, context);
    assert.equal(context.numberToWords(21), "21");
    assert.equal(context.numberToWords(21, false), "twenty one");
});

test("evaluation offers optimization without announcing the optimization spell", async () => {
    const {messages, errors} = await evaluate(0);
    assert.deepEqual(errors, []);
    const spells = messages.filter(message => message.includes("Imagio"));
    assert.equal(spells.length, 0);
    assert.ok(messages.some(message => message.includes('<button data-sends="ok">Continue</button>')));
});

test("a failed Wikkit continuation offers a page reload", async () => {
    for (const failure of ["say", "closed", "disconnect"]) {
        const {nodes, errors, rejectResponse, getReloads, getRequests} = await evaluate(0, "figure", failure);
        if (failure === "disconnect") {
            rejectResponse(new Error("Connection closed"));
            await new Promise(resolve => setImmediate(resolve));
        }
        assert.equal(nodes["#retry-evaluation"].hidden, false);
        assert.equal(nodes["#retry-evaluation"].textContent, "Reload Page");
        assert.match(nodes["#evaluation-status"].textContent, /Wikkit could not continue.*reload/);
        assert.equal(errors.length, 1);
        nodes["#retry-evaluation"].onclick();
        assert.equal(getReloads(), 1);
        assert.equal(getRequests(), 1);
    }
});

test("an evaluation failure still retries evaluation without reloading", async () => {
    const {nodes, getReloads, getRequests} = await evaluate(0, "figure", false, true);
    assert.equal(nodes["#retry-evaluation"].hidden, false);
    assert.equal(nodes["#retry-evaluation"].textContent, "Try Again");
    nodes["#retry-evaluation"].onclick();
    for (let i = 0; i < 10; i++) await new Promise(resolve => setImmediate(resolve));
    assert.equal(getRequests(), 2);
    assert.equal(getReloads(), 0);
    assert.equal(nodes["#retry-evaluation"].hidden, true);
});

test("an equation below the rating bar is labelled supporting, other graphics not suitable", async () => {
    for (const [classification, text, className] of [
        ["math expression", "A supporting equation, not one of the key ones.", "evaluation-verdict supporting"],
        ["figure", "Not suitable for the poster.", "evaluation-verdict not-suitable"],
    ]) {
        const {nodes, errors} = await evaluate(0, classification);
        assert.deepEqual(errors, []);
        const summary = nodes["#graphic-evaluations"].children[0].children[0];
        const verdict = summary.children.find(child => child.className?.startsWith("evaluation-verdict"));
        assert.equal(verdict.textContent, text);
        assert.equal(verdict.className, className);
    }
});

test("the completion summary counts supporting equations separately", async () => {
    const {nodes, messages, errors} = await evaluate(2, "math expression");
    assert.deepEqual(errors, []);
    assert.equal(nodes["#evaluation-status"].textContent,
        "Graphic review complete: two suitable, one supporting equation, and zero not suitable.");
    assert.ok(messages.some(message => message.includes(
        "Two may be useful for your poster; one is a supporting equation, not among the key ones.</p>")));
    assert.ok(!messages.some(message => message.includes("not suitable because")));
});
