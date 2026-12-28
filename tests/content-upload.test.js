const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const {test} = require("node:test");
const vm = require("node:vm");

const source = readFileSync(new URL("../static/javascript/pages/content-upload.js", `file://${__filename}`), "utf8");

function setup(existing = false) {
    const listeners = {};
    const messages = [];
    const pending = [];
    const input = {
        files: [],
        addEventListener(name, callback) { listeners[name] = callback; },
    };
    const rows = {
        querySelector() { return existing ? {} : null; },
        replaceChildren() {},
    };
    const nodes = {
        "#source-files": input,
        "#upload-status": {before() {}},
        "#items-list tbody": rows,
        "#finish-prompt": {textContent: JSON.stringify("finish prompt")},
    };
    let commands;
    const context = vm.createContext({
        document: {
            querySelector: selector => nodes[selector],
            addEventListener() {},
            createElement: () => ({setAttribute() {}}),
        },
        window: {
            registerWikkitCommands: value => { commands = value.commands; },
            wikkit: {say: message => messages.push(message)},
        },
        fetch: () => new Promise(resolve => pending.push(resolve)),
        console: {error() {}},
    });
    vm.runInContext(source, context);
    return {
        messages, commands,
        upload(...names) {
            input.files = names.map(name => ({name}));
            listeners.change();
        },
        async resolve(ok) {
            pending.shift()({ok, json: async () => ok ? {items: []} : {detail: "failed"}});
            await new Promise(resolve => setImmediate(resolve));
        },
    };
}

test("finish prompt appears once after successful uploads complete, not after failures", async () => {
    const page = setup();
    page.upload("one.pdf", "two.pdf");
    await page.resolve(false);
    assert.deepEqual(page.messages, []);
    await page.resolve(true);
    assert.deepEqual(page.messages, ["finish prompt"]);
    page.upload("three.pdf");
    await page.resolve(true);
    assert.deepEqual(page.messages, ["finish prompt"]);
});

test("existing uploads do not create another prompt on upload", async () => {
    const page = setup(true);
    page.upload("one.pdf");
    await page.resolve(true);
    assert.deepEqual(page.messages, []);
});

test("finishing while a later upload is active reoffers the button after it completes", async () => {
    const page = setup(true);
    page.upload("one.pdf");
    await page.commands["finished-uploading"].does();
    assert.deepEqual(page.messages, []);
    await page.resolve(false);
    assert.deepEqual(page.messages, ["finish prompt"]);
});

test("finishing without any uploaded files does not offer a finish button", async () => {
    const page = setup();
    const finish = page.commands["finished-uploading"].does();
    await page.resolve(false);
    await finish;
    assert.deepEqual(page.messages, []);
});

test("a failed finish check reoffers the button when files exist", async () => {
    const page = setup(true);
    const finish = page.commands["finished-uploading"].does();
    await page.resolve(false);
    await finish;
    assert.deepEqual(page.messages, ["finish prompt"]);
});
