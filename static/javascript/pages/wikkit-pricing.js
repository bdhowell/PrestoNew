(() => {
    "use strict";
    const form = document.getElementById("plan-form");
    if (!form) return;
    const status = document.getElementById("plan-status");
    const price = document.getElementById("plan-price");
    const payload = () => ({
        plan: Number(form.querySelector('input[name="plan"]:checked').value),
        coupon: document.getElementById("coupon").value.trim(),
        eligible: document.getElementById("plan-eligible").checked,
    });
    async function request(path, data) {
        const response = await fetch(path, {
            method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify(data),
        });
        const result = await response.json();
        if (!response.ok) throw new Error(result.detail || "Please try again.");
        return result;
    }
    async function quote() {
        const result = await request("/wikkit/pricing/quote", payload());
        price.textContent = `Plan total: $${result.amount}`;
        return result.amount;
    }
    document.getElementById("quote-plan").addEventListener("click", async () => {
        status.textContent = "";
        try {
            await quote();
        } catch (error) {
            price.textContent = "";
            status.textContent = error.message;
        }
    });
    form.addEventListener("change", () => { price.textContent = ""; });
    document.getElementById("coupon").addEventListener("input", () => { price.textContent = ""; });
    form.addEventListener("submit", async event => {
        event.preventDefault();
        const button = form.querySelector('button[type="submit"]');
        button.disabled = true;
        status.textContent = "";
        try {
            const data = payload();
            const result = await request("/wikkit/pricing/quote", data);
            price.textContent = `Plan total: $${result.amount}`;
            if (!window.confirm(`Confirm test checkout for $${result.amount}? No payment will be collected.`)) return;
            const checkout = await request("/wikkit/pricing/checkout", {...data, amount: result.amount});
            window.location.assign(checkout.redirect);
        } catch (error) {
            status.textContent = error.message;
        } finally {
            button.disabled = false;
        }
    });
})();
