(() => {
    "use strict";
    const form = document.getElementById("plan-form");
    if (!form) return;
    const status = document.getElementById("plan-status");
    const price = document.getElementById("plan-price");
    const checkoutInputs = form.querySelectorAll("input, #quote-plan");
    let confirmedCheckout = null;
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
        if (!response.ok) {
            const error = new Error(result.detail || "Please try again.");
            error.status = response.status;
            throw error;
        }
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
        checkoutInputs.forEach(input => { input.disabled = true; });
        status.textContent = "";
        try {
            if (!confirmedCheckout) {
                const data = payload();
                const result = await request("/wikkit/pricing/quote", data);
                price.textContent = `Plan total: $${result.amount}`;
                if (!window.confirm(`Confirm test checkout for $${result.amount}? No payment will be collected.`)) return;
                confirmedCheckout = {...data, amount: result.amount, token: form.elements.token.value};
            }
            const checkout = await request("/wikkit/pricing/checkout", confirmedCheckout);
            window.location.assign(checkout.redirect);
        } catch (error) {
            if ([400, 401, 409, 422].includes(error.status)) confirmedCheckout = null;
            status.textContent = confirmedCheckout
                ? `${error.message} Retry Purchase to finish the confirmed checkout.`
                : error.message;
        } finally {
            button.disabled = false;
            if (!confirmedCheckout) checkoutInputs.forEach(input => { input.disabled = false; });
        }
    });
})();
