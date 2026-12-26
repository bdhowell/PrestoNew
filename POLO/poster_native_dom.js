/* Scratch-only adapter. Native layout-resize.js is the geometry authority.
 * The generic bridge supplies measurement, never geometry application here. */
(() => {
    'use strict';
    const layout = document.getElementById('layout');
    const canvas = document.getElementById('poster-canvas');
    const content = document.getElementById('poster-content');
    const header = document.getElementById('poster-header');
    const fonts = {body_font:'sections',title_font:'title',author_font:'authors'};
    let state;
    const copy = value => structuredClone(value);
    const physicalScale = () => new DOMMatrixReadOnly(getComputedStyle(content).transform).a;
    const keyFor = (section, wrapper) => wrapper.dataset.optimizerId || wrapper.id ||
        wrapper.querySelector('img,svg')?.dataset.optimizerId || wrapper.querySelector('img,svg')?.id ||
        (wrapper.dataset.sid ? `${section.id}/sid:${wrapper.dataset.sid}` :
            wrapper.matches('.additional-information-qr') ? `${section.id}/qr` : null);
    function checkPreview() {
        if (document.body.dataset.optimizerPreview !== 'true' || document.body.dataset.printRender !== 'true') {
            throw Error('Native optimization requires a dedicated print-render preview.');
        }
    }
    async function discover() {
        checkPreview();
        await window.posterGeometryReady;
        await window.posterSizingReady;
        if (!window.posterNativeSizing) throw Error('Install patched layout-resize.js before rendering preview.');
        if (!JSON.parse(layout.dataset.initialGeometry || 'null')) throw Error('A persisted initial geometry is required.');
        const scale = physicalScale();
        if (!(scale > 0)) throw Error('Invalid physical poster scale');
        const description = await window.posterOptimizerDOM.discover();
        const posterBounds = canvas.getBoundingClientRect();
        if (!(posterBounds.width > 0 && posterBounds.height > 0)) throw Error('Invalid physical poster dimensions');
        const native = window.posterNativeSizing.describe();
        const elements = new Map();
        for (const section of layout.querySelectorAll('.section')) {
            for (const wrapper of section.querySelectorAll('.graphic,.additional-information-qr')) {
                if (wrapper.parentElement.closest('.graphic,.additional-information-qr')) continue;
                const key = keyFor(section, wrapper);
                if (!key || elements.has(key)) throw Error('Missing or duplicate graphic identity in '+section.id);
                const im = wrapper.querySelector('img');
                const math = wrapper.dataset.type === 'math';
                if (math && !wrapper.querySelector('mjx-container, .MathJax, svg')) {
                    throw Error('Math graphic must be typeset before optimizing: '+key);
                }
                const width = Number(wrapper.dataset.width) || wrapper.getBoundingClientRect().width;
                const height = Number(wrapper.dataset.height) || wrapper.getBoundingClientRect().height;
                const entry = {key, section:section.id, wrapper, math, width, height,
                    type:wrapper.dataset.type || '',
                    fixed:math || wrapper.matches('.additional-information-qr') || wrapper.dataset.type === 'qrcode',
                    naturalWidth:im?.naturalWidth || null, naturalHeight:im?.naturalHeight || null};
                elements.set(key, entry);
            }
        }
        const graphics = description.images.map(im => {
            const e = elements.get(im.id);
            if (!e) throw Error('Graphic identity mismatch: '+im.id);
            return {...im, width:im.width*scale, native_width:e.width,
                fixed:e.fixed, type:e.type, natural_width:e.naturalWidth,
                natural_height:e.naturalHeight};
        });
        for (const e of elements.values()) if (e.math) graphics.push({id:e.key,section:e.section,
            width:e.wrapper.getBoundingClientRect().width*scale,native_width:e.width, fixed:true,type:'math'});
        const fontElements={body_font:layout,title_font:document.getElementById('title'),author_font:document.getElementById('authors')};
        const fontInfo = Object.fromEntries(Object.entries(fonts).map(([k,name])=>{
            const v = parseFloat(getComputedStyle(fontElements[k]).getPropertyValue(`--${name}-font-scale`)) || 1;
            return [k,{percent:Math.round(v*100),base:description.font_bases[k]*scale}];
        }));
        state = {scale, native, elements, graphics, fontInfo, authorWidths:new Map(), last:null};
        return {sections:description.sections, signature:description.signature, native, graphics,
            fonts:fontInfo, scale, poster_width:posterBounds.width, poster_height:posterBounds.height,
            safe_dpi:Number(layout.dataset.graphicsSafeDpi)||null};
    }
    function apply(values) {
        checkPreview();
        if (!state) throw Error('Call discover first.');
        const {native,graphics,elements,authorWidths} = state;
        const sizing = copy(native.sizing);
        sizing.splits ??= {}; sizing.sections ??= {};
        const violations = {};
        for (const name of ['left','right','bottom']) if (`gutter/${name}` in values) sizing[name]=values[`gutter/${name}`];
        for (const split of native.splits) {
            const value=values['split/'+split.id];
            if (value === undefined) continue;
            if (split.legacy) sizing[split.id]=value;
            else sizing.splits[split.id]=value;
        }
        for (const row of native.rows) {
            if (!( `row/${row.id}/0` in values)) continue;
            const cuts=[0,...row.shares.slice(0,-1).map((_,i)=>values[`row/${row.id}/${i}`]),1];
            const shares=cuts.slice(1).map((v,i)=>v-cuts[i]);
            violations['row/'+row.id]=shares.reduce((sum,x)=>sum+Math.max(0,.2-x),0);
            const safe=shares.map(x=>Math.max(.001,x));
            const total=safe.reduce((a,b)=>a+b,0);
            sizing.sections[row.id]=safe.map(x=>x/total);
        }
        const fontSizing={};
        for (const [key,name] of Object.entries(fonts)) {
            const value=values[key]/100;
            fontSizing[name]=value;
            canvas.style.setProperty(`--${name}-font-scale`,String(value));
        }
        const title=document.getElementById('title'), authors=document.getElementById('authors');
        title.style.width='100%';
        const authorKey=`${fontSizing.title}/${fontSizing.authors}`;
        if (authorWidths.has(authorKey)) authors.style.width=authorWidths.get(authorKey);
        else {
            authors.style.width='100%';
            if (authors.querySelector('.poster-author')) window.balancePosterAuthors(authors);
            authorWidths.set(authorKey,authors.style.width);
        }
        const updates=[];
        for (const im of graphics) if (!im.fixed) {
            const e=elements.get(im.id), width=Math.round(values['image/'+im.id]);
            const height=Math.max(1,Math.round(width/im.ratio));
            Object.assign(e.wrapper.dataset,{width:String(width),height:String(height)});
            Object.assign(e.wrapper.style,{width:`${width}px`,height:`${height}px`});
            updates.push({section:im.section,id:im.id,sid:e.wrapper.dataset.sid||null,
                width,height,placement:e.wrapper.dataset.placement||null,type:e.type});
        }
        window.posterNativeSizing.apply(sizing);
        state.last={sizing,font_sizing:fontSizing,graphics:updates};
        return violations;
    }
    async function evaluate(values) {
        const violations=apply(values);
        await document.fonts.ready;
        const m=window.posterOptimizerDOM.measure(violations);
        for(const s of Object.values(m.sections)) for(const id of Object.keys(s.image_scales)) s.image_scales[id]*=state.scale;
        for(const e of state.elements.values()) if(e.math) {
            m.sections[e.section].image_scales[e.key]=e.wrapper.getBoundingClientRect().width*state.scale;
        }
        return m;
    }
    window.posterNativeOptimizer={discover,evaluate,exportLayout:()=>copy(state.last)};
})();
