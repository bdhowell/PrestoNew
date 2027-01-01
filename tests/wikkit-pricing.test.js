const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const {test} = require("node:test");
const vm = require("node:vm");

const source = readFileSync(new URL("../static/javascript/pages/wikkit-pricing.js", `file://${__filename}`), "utf8");

function setup(responses, confirmations = [true]) {
    const listeners = {};
    const requests = [];
    const redirects = [];
    const plan = {value: "1", disabled: false};
    const coupon = {value: " SAVE ", disabled: false, addEventListener() {}};
    const eligible = {checked: true, disabled: false};
    const apply = {disabled: false, addEventListener() {}};
    const button = {disabled: false};
    const status = {textContent: ""};
    const price = {textContent: ""};
    const form = {
        elements: {token: {value: "checkout-token"}},
        querySelector(selector) {
            return selector === 'input[name="plan"]:checked' ? plan : button;
        },
        querySelectorAll() { return [plan, coupon, eligible, apply]; },
        addEventListener(name, callback) { listeners[name] = callback; },
    };
    const nodes = {
        "plan-form": form, "plan-status": status, "plan-price": price,
        coupon, "plan-eligible": eligible, "quote-plan": apply,
    };
    let confirms = 0;
    vm.runInNewContext(source, {
        document: {getElementById: id => nodes[id]},
        window: {
            confirm: () => { confirms++; return confirmations.shift(); },
            location: {assign: url => redirects.push(url)},
        },
        fetch: async (path, options) => {
            requests.push({path, data: JSON.parse(options.body)});
            const response = responses.shift();
            if (response instanceof Error) throw response;
            return {
                ok: response.status === 200,
                status: response.status,
                json: async () => response.body,
            };
        },
    });
    return {
        requests, redirects, plan, coupon, eligible, apply, button, status, price,
        get confirms() { return confirms; },
        submit: () => listeners.submit({preventDefault() {}}),
    };
}

test("lost checkout response retries the confirmed coupon payload without another quote", async () => {
    const page = setup([
        {status: 200, body: {amount: "23.96"}},
        new Error("Network error"),
        {status: 200, body: {redirect: "/posters/list"}},
    ]);
    await page.submit();
    assert.match(page.status.textContent, /Retry Purchase/);
    assert.equal(page.button.disabled, false);
    for (const input of [page.plan, page.coupon, page.eligible, page.apply]) assert.equal(input.disabled, true);

    await page.submit();
    assert.deepEqual(page.requests.map(request => request.path), [
        "/wikkit/pricing/quote", "/wikkit/pricing/checkout", "/wikkit/pricing/checkout",
    ]);
    assert.deepEqual(page.requests[1].data, {
        plan: 1, coupon: "SAVE", eligible: true, amount: "23.96", token: "checkout-token",
    });
    assert.deepEqual(page.requests[2].data, page.requests[1].data);
    assert.equal(page.confirms, 1);
    assert.deepEqual(page.redirects, ["/posters/list"]);
});

test("a rejected checkout unlocks the form for correction and a new quote", async () => {
    const page = setup([
        {status: 200, body: {amount: "23.96"}},
        {status: 400, body: {detail: "Confirm eligibility."}},
        {status: 200, body: {amount: "29.95"}},
        {status: 200, body: {redirect: "/posters/list"}},
    ], [true, true]);
    await page.submit();
    assert.equal(page.status.textContent, "Confirm eligibility.");
    for (const input of [page.plan, page.coupon, page.eligible, page.apply]) assert.equal(input.disabled, false);
    page.coupon.value = "";
    await page.submit();
    assert.equal(page.requests[2].path, "/wikkit/pricing/quote");
    assert.equal(page.requests[3].data.amount, "29.95");
    assert.equal(page.requests[3].data.coupon, "");
    assert.equal(page.confirms, 2);
});

test("a server error preserves the confirmed checkout for retry", async () => {
    const page = setup([
        {status: 200, body: {amount: "23.96"}},
        {status: 503, body: {detail: "Please try again."}},
        {status: 200, body: {redirect: "/posters/list"}},
    ]);
    await page.submit();
    assert.match(page.status.textContent, /Retry Purchase/);
    assert.equal(page.coupon.disabled, true);
    await page.submit();
    assert.deepEqual(page.requests[2], page.requests[1]);
    assert.equal(page.confirms, 1);
});

test("canceling confirmation unlocks the form without submitting checkout", async () => {
    const page = setup([{status: 200, body: {amount: "23.96"}}], [false]);
    await page.submit();
    assert.equal(page.requests.length, 1);
    assert.equal(page.button.disabled, false);
    for (const input of [page.plan, page.coupon, page.eligible, page.apply]) assert.equal(input.disabled, false);
});
