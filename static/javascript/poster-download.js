(() => {
    "use strict";

    window.confirmPosterPurchase = async () => {
        const name = (document.body.dataset.userName || "there").replace(
            /[&<>"']/g,
            character => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"})[character],
        );
        window.wikkit.say(
            `<p>${name}, are you ready to purchase your poster? ` +
            "After purchasing, you can download a printable PDF but you won't be able to make changes.</p>" +
            '<p class="centered"><button data-sends="ready">I\'m Ready to Download</button> ' +
            '<button data-sends="cancel">My Poster Isn\'t Finished</button></p>',
        );
        const response = await window.wikkit.requestResponse();
        if (response === "ready") return true;
        window.wikkit.say("<p>All right. Keep working on your poster, and let me know when it&rsquo;s ready.</p>");
        return false;
    };

    window.downloadPosterPdf = async pid => {
        const endpoint = `/account/download?pid=${pid}`;
        const response = await fetch(endpoint, {
            credentials: "same-origin", headers: {Accept: "application/pdf"},
        });
        if (!response.ok) {
            const result = await response.json();
            const error = new Error(result.detail || "Your poster could not be downloaded. Please try again.");
            error.say = result.say;
            if (result.redirect === endpoint) error.redirect = endpoint;
            throw error;
        }
        if (response.headers.get("Content-Type")?.split(";")[0] !== "application/pdf") {
            throw new Error("The server did not return a printable PDF. Please sign in and try again.");
        }
        const url = URL.createObjectURL(await response.blob());
        const download = document.createElement("a");
        download.href = url;
        download.download = `poster-${pid}.pdf`;
        document.body.append(download);
        download.click();
        download.remove();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
    };
})();
