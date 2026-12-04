(() => {
    "use strict";

    const section = document.getElementById("information")
        || document.querySelector(".poster-sections > section:has(> .additional-information-qr)");
    const content = document.getElementById("poster-content") || document.querySelector(".poster-document");
    const warning = document.getElementById("qr-size-warning");
    const qr = section?.querySelector(":scope > .additional-information-qr");

    function update() {
        if (!qr || !content) return;
        const transform = new DOMMatrixReadOnly(getComputedStyle(content).transform);
        const scale = transform.a;
        if (!(scale > 0)) throw new Error("Poster content has an invalid scale.");
        const minimum = 96 / scale;
        const size = `${minimum}px`;
        if (qr.style.getPropertyValue("--qr-min-size") !== size) {
            qr.style.setProperty("--qr-min-size", size);
        }
        if (!warning || !section.clientWidth || !section.clientHeight) return;
        const sectionStyle = getComputedStyle(section);
        const qrStyle = getComputedStyle(qr);
        const columns = sectionStyle.gridTemplateColumns.trim().split(/\s+/).map(parseFloat);
        const rows = sectionStyle.gridTemplateRows.trim().split(/\s+/).map(parseFloat);
        const width = columns[0] - parseFloat(qrStyle.marginLeft) - parseFloat(qrStyle.marginRight);
        const height = rows[1];
        if (!Number.isFinite(width) || !Number.isFinite(height)) {
            warning.textContent = "The QR code size could not be checked. Please reload the poster.";
            throw new Error("Could not measure the QR code container.");
        }
        warning.textContent = width + 0.5 < minimum || height + 0.5 < minimum
            ? "The QR code needs at least 1 inch of space. Enlarge Additional Information to avoid clipping."
            : "";
    }

    window.updatePosterQrSize = update;
    if (!qr || !content) return;
    const resize = new ResizeObserver(update);
    resize.observe(section);
    resize.observe(qr);
    const heading = section.querySelector(":scope > .header, :scope > h2");
    if (heading) resize.observe(heading);
    new MutationObserver(update).observe(content, {attributes: true, attributeFilter: ["style"]});
    new MutationObserver(update).observe(document.body, {attributes: true, attributeFilter: ["class"]});
    document.addEventListener("poster-layout-updated", update);
    update();
})();
