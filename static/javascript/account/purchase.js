(() => {
    "use strict";

    const button = document.getElementById("buy-poster");
    const status = document.getElementById("purchase-status");
    button.addEventListener("click", async () => {
        if (button.disabled) return;
        button.disabled = true;
        status.textContent = "";
        try {
            const response = await fetch("/account/purchase", {
                method: "POST",
                headers: {"Content-Type": "application/json"},
                body: JSON.stringify({pid: Number(button.dataset.pid)}),
            });
            const result = await response.json();
            if (!response.ok || result.ok !== true || result.redirect !== "/layout/edit") {
                throw new Error(result.detail || "Your poster could not be purchased. Please try again.");
            }
            window.location.assign(result.redirect);
        } catch (error) {
            console.error("Poster purchase failed", error);
            status.textContent = error.message;
            window.wikkit.say("<p>Your poster could not be purchased. Please try again.</p>");
            button.disabled = false;
        }
    });
})();
