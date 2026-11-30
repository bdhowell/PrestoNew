(() => {
    "use strict";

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
