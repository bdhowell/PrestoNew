(() => {
    "use strict";

    const scrollTimers = new WeakMap();
    const scrollAnimations = new WeakMap();
    const mathGraphics = ".graphic-math, .review-graphic-math, mjx-container";

    function scheduleScrollReturn(element) {
        clearTimeout(scrollTimers.get(element));
        scrollTimers.delete(element);
        if (element.scrollLeft === 0 && element.scrollTop === 0) return;

        scrollTimers.set(element, setTimeout(() => {
            scrollTimers.delete(element);
            if (!element.isConnected) return;
            const left = element.scrollLeft;
            const top = element.scrollTop;
            const started = performance.now();
            const animation = {left, top, frame: 0};
            scrollAnimations.set(element, animation);
            function step(now) {
                if (!element.isConnected) {
                    scrollAnimations.delete(element);
                    return;
                }
                // jQuery's swing curve, with a 600ms duration (400ms / (2/3)).
                const progress = Math.min((now - started) / 600, 1);
                const remaining = (1 + Math.cos(Math.PI * progress)) / 2;
                element.scrollTo({
                    left: progress === 1 ? 0 : left * remaining,
                    top: progress === 1 ? 0 : top * remaining,
                    behavior: "instant",
                });
                animation.left = element.scrollLeft;
                animation.top = element.scrollTop;
                if (progress < 1) {
                    animation.frame = requestAnimationFrame(step);
                } else {
                    scrollAnimations.delete(element);
                }
            }
            animation.frame = requestAnimationFrame(step);
        }, 5000));
    }

    function stopScrollReturn(element) {
        const animation = scrollAnimations.get(element);
        if (animation) {
            cancelAnimationFrame(animation.frame);
            scrollAnimations.delete(element);
        }
    }

    document.addEventListener("scroll", event => {
        const element = event.target;
        if (!(element instanceof Element) || !element.matches(mathGraphics)) return;
        const animation = scrollAnimations.get(element);
        if (animation && element.scrollLeft === animation.left && element.scrollTop === animation.top) return;
        stopScrollReturn(element);
        scheduleScrollReturn(element);
    }, {capture: true, passive: true});

    for (const event of ["wheel", "pointerdown", "touchstart", "keydown"]) {
        document.addEventListener(event, event => {
            const element = event.target instanceof Element ? event.target.closest(mathGraphics) : null;
            if (!element || !scrollAnimations.has(element)) return;
            stopScrollReturn(element);
            scheduleScrollReturn(element);
        }, {capture: true, passive: true});
    }

    function replaceMath(root, replace, preserveGraphics = false) {
        for (const wrapper of root.querySelectorAll("[data-mathjax-tex]")) {
            if (preserveGraphics && wrapper.closest('.graphic[data-type="math"]')) continue;
            replace(wrapper, wrapper.dataset.mathjaxTex);
        }
    }

    function prepareMath(element, preserveGraphics = false) {
        if (element.matches("script, style, pre, code, textarea, [data-mathjax-tex]")) return;
        const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT, {
            acceptNode(node) {
                if (!node.parentElement
                    || node.parentElement.closest("script, style, pre, code, textarea, [data-mathjax-tex]")
                    || (preserveGraphics && node.parentElement.closest('.graphic[data-type="math"]'))) {
                    return NodeFilter.FILTER_REJECT;
                }
                return /\\\[.+?\\\]|\\\(.+?\\\)/s.test(node.textContent)
                    ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_REJECT;
            },
        });
        const nodes = [];
        while (walker.nextNode()) nodes.push(walker.currentNode);

        for (const node of nodes) {
            const expression = /\\\[.+?\\\]|\\\(.+?\\\)/gs;
            const fragment = document.createDocumentFragment();
            let offset = 0;
            for (const match of node.textContent.matchAll(expression)) {
                fragment.append(document.createTextNode(node.textContent.slice(offset, match.index)));
                const wrapper = document.createElement("span");
                wrapper.dataset.mathjaxTex = match[0];
                wrapper.style.display = "contents";
                wrapper.textContent = match[0];
                fragment.append(wrapper);
                offset = match.index + match[0].length;
            }
            fragment.append(document.createTextNode(node.textContent.slice(offset)));
            node.replaceWith(fragment);
        }
    }

    let typesetting = Promise.resolve();

    async function typesetAtStableMathSize(element, normalize) {
        const graphics = normalize ? [
            ...(element.matches('.graphic[data-type="math"][data-math-font-size]') ? [element] : []),
            ...element.querySelectorAll('.graphic[data-type="math"][data-math-font-size]'),
        ] : [];
        const properties = ["position", "left", "top", "visibility", "width", "height",
            "fontSize", "maxWidth", "maxHeight", "margin"];
        const saved = graphics.map(graphic => {
            const original = Object.fromEntries(properties.map(name => [name, graphic.style[name]]));
            const size = [graphic.dataset.width, graphic.dataset.height, graphic.dataset.mathFontSize];
            const fontSize = Number(graphic.dataset.mathFontSize);
            const width = Number(graphic.dataset.width);
            if (!Number.isFinite(fontSize) || fontSize <= 0 || !Number.isFinite(width) || width <= 0) {
                throw new Error("The math graphic has an invalid size.");
            }
            return {graphic, original, size, fontSize, width};
        });
        try {
            for (const {graphic, fontSize, width} of saved) {
                Object.assign(graphic.style, {
                    position: "fixed", left: "-100000px", top: "0", visibility: "hidden",
                    width: `${Math.min(100000, width * 32 / fontSize)}px`, height: "auto",
                    fontSize: "32px", maxWidth: "none", maxHeight: "none", margin: "0",
                });
            }
            await window.MathJax.typesetPromise([element]);
        } finally {
            for (const {graphic, original, size} of saved) {
                const current = [graphic.dataset.width, graphic.dataset.height, graphic.dataset.mathFontSize];
                const changed = size.some((value, index) => value !== current[index]);
                for (const name of properties) {
                    if (changed && ["width", "height", "fontSize"].includes(name)) continue;
                    graphic.style[name] = original[name];
                }
            }
        }
    }

    window.mathJaxSource = {
        prepare: prepareMath,
        serialize(element) {
            const copy = element.cloneNode(true);
            replaceMath(copy, (wrapper, tex) => {
                wrapper.replaceWith(copy.ownerDocument.createTextNode(tex));
            });
            return copy.innerHTML;
        },
        restore(element, {preserveGraphics = false} = {}) {
            replaceMath(element, (wrapper, tex) => {
                wrapper.replaceWith(element.ownerDocument.createTextNode(tex));
            }, preserveGraphics);
        },
        typeset(element, {preserveGraphics = false, normalize = true} = {}) {
            const render = () => {
                if (!window.MathJax?.typesetPromise) return Promise.resolve(false);
                typesetting = typesetting.then(() => window.MathJax.startup?.promise).then(() => {
                    const clear = preserveGraphics
                        ? [...element.querySelectorAll("[data-mathjax-tex]")]
                            .filter(wrapper => !wrapper.closest('.graphic[data-type="math"]'))
                        : [element];
                    if (clear.length) window.MathJax.typesetClear(clear);
                    window.mathJaxSource.restore(element, {preserveGraphics});
                    prepareMath(element, preserveGraphics);
                    return typesetAtStableMathSize(element, normalize && !preserveGraphics);
                }).then(() => true).catch(error => {
                    console.error("Could not render LaTeX with MathJax", error);
                    return false;
                });
                return typesetting;
            };
            if (window.MathJax?.typesetPromise) {
                return render();
            }
            return new Promise(resolve => {
                document.addEventListener("mathjax-ready", () => resolve(render()), {once: true});
            });
        },
    };

    window.MathJax = {
        tex: {
            inlineMath: [["\\(", "\\)"]],
            displayMath: [["\\[", "\\]"]],
        },
        startup: {
            typeset: false,
            ready() {
                window.MathJax.startup.defaultReady();
                window.MathJax.startup.promise.then(() => {
                    const typesetPage = () => {
                        typesetting = typesetting.then(() => {
                            prepareMath(document.body);
                            return typesetAtStableMathSize(document.body, true);
                        }).then(() => {
                            document.dispatchEvent(new Event("mathjax-ready"));
                        }).catch(error => {
                            console.error("Could not render page mathematics with MathJax", error);
                        });
                    };
                    if (document.readyState === "loading") {
                        document.addEventListener("DOMContentLoaded", typesetPage, {once: true});
                    } else {
                        typesetPage();
                    }
                }).catch(error => {
                    console.error("Could not initialize MathJax", error);
                });
            },
        },
    };
})();
