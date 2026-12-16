/* DOM bridge for arena, central, alternate and vertical. Run on a dedicated preview. */
(() => {
  'use strict';
  const $ = (s, p = document) => p.querySelector(s);
  const $$ = (s, p = document) => [...p.querySelectorAll(s)];
  const css = getComputedStyle;
  const px = x => parseFloat(x) || 0;
  const clamp = x => Math.max(0, Math.min(1, x));
  let model, undo = new Map(), lastValues;
  function set(e, name, value) {
    if (!undo.has(e)) undo.set(e, new Map());
    const m = undo.get(e);
    if (!m.has(name)) m.set(name, [e.style.getPropertyValue(name), e.style.getPropertyPriority(name)]);
    e.style.setProperty(name, value, 'important');
  }
  function reset() {
    for (const [e, m] of undo) for (const [k, [v, p]] of m) {
      if (v) e.style.setProperty(k, v, p); else e.style.removeProperty(k);
    }
    undo.clear();
  }
  function rect(e) {
    const r = e.getBoundingClientRect();
    return {l:r.left,t:r.top,r:r.right,b:r.bottom};
  }
  function size(r, axis) { return axis === 'x' ? r.r-r.l : r.b-r.t; }
  function visible(e) { return e.getClientRects().length && css(e).visibility !== 'hidden'; }
  function inner(e, padding = true) {
    const r = rect(e), c = css(e);
    // Preview canvas is untransformed. Border-box to inner content box.
    return {l:r.l+px(c.borderLeftWidth)+(padding?px(c.paddingLeft):0),
      r:(e.matches('.section') ? r.l+e.clientLeft+e.clientWidth : r.r-px(c.borderRightWidth))-(padding?px(c.paddingRight):0),
      t:r.t+px(c.borderTopWidth)+(padding?px(c.paddingTop):0),
      b:(e.matches('.section') ? r.t+e.clientTop+e.clientHeight : r.b-px(c.borderBottomWidth))-(padding?px(c.paddingBottom):0)};
  }
  function children(e) { return [...e.children].filter(x => x.matches('.section,.section-parent') && visible(x)); }
  function identity(e) {
    return e.matches('.section') ? e.id : $$(':scope > .section',e).map(x=>x.id).join('|');
  }
  function splitGroup(key, parent, nodes, axis, mode) {
    const lengths = nodes.map(e=>size(rect(e),axis));
    const total = lengths.reduce((a,b)=>a+b,0);
    if (!(total>0)) throw Error('Unmeasurable group: '+key);
    let sum=0;
    return {key,parent,nodes,axis,mode,initial:lengths.slice(0,-1).map(w=>(sum+=w)/total)};
  }
  async function ready() {
    await document.fonts.ready;
    const images = $$('img', $('#poster-content')).filter(visible);
    await Promise.all(images.map(async im => {
      if (im.loading==='lazy') im.loading='eager';
      try { await im.decode(); } catch { throw Error('Image failed to decode: '+(im.id || im.currentSrc || im.src)); }
    }));
  }
  function imageBox(im) {
    const r=inner(im), w=Math.max(0,r.r-r.l), h=Math.max(0,r.b-r.t);
    if (im.tagName !== 'IMG') return r;
    const fit=css(im).objectFit, ratio=im.naturalWidth/im.naturalHeight;
    if (!(ratio>0)) return {l:r.l,r:r.l,t:r.t,b:r.t};
    if (fit==='fill') return r;
    if (fit!=='contain' && fit!=='scale-down') throw Error('Unsupported image object-fit: '+fit);
    let dw=Math.min(w,h*ratio), dh=dw/ratio;
    if(fit==='scale-down' && dw>im.naturalWidth){dw=im.naturalWidth;dh=im.naturalHeight;}
    // Supplied stylesheet uses default centered object-position.
    const pos=css(im).objectPosition;
    if(pos!=='50% 50%') throw Error('Unsupported object-position: '+pos);
    return {l:r.l+(w-dw)/2,r:r.l+(w+dw)/2,t:r.t+(h-dh)/2,b:r.t+(h+dh)/2};
  }
  async function discover() {
    reset();
    const canvas=$('#poster-canvas'), root=$('#poster-content'), layout=$('#layout'), header=$('#poster-header');
    if(!canvas||!root||!layout||!header) throw Error('Missing poster canvas, content, layout or header');
    // Screen zoom must not be interpreted as physical print scale.
    set(canvas,'transform','none');
    set(root,'transform','none');
    await ready();
    const panes=$$(':scope > .pane',layout).filter(visible), main=panes.filter(e=>!e.classList.contains('horizontal'));
    const bottom=panes.filter(e=>e.classList.contains('horizontal'));
    if(main.length<1||main.length>3||bottom.length>1) throw Error('Unsupported pane topology');
    const sections=$$('.section',layout).filter(visible);
    if(!sections.length||sections.some(e=>!e.id)||new Set(sections.map(e=>e.id)).size!==sections.length) throw Error('Visible sections require unique IDs');
    const signature=main.map(e=>e.id).join(',')+';'+bottom.map(e=>e.id).join(',')+';'+layout.className+';'+panes.map(e=>e.dataset.sections).join(';');
    const groups=[];
    if(main.length>1) groups.push(splitGroup(signature+'/columns',layout,main,'x','columns'));
    if(bottom.length) groups.push(splitGroup(signature+'/rows',layout,[main[0],bottom[0]],'y','rows'));
    function visit(parent) {
      const nodes=children(parent), axis=css(parent).flexDirection.startsWith('row')?'x':'y';
      if(nodes.length>1) groups.push(splitGroup(signature+'/'+parent.closest('.pane').id+'/'+nodes.map(identity).join(',')+'/'+axis,parent,nodes,axis,'flex'));
      for(const e of nodes) if(e.matches('.section-parent')) visit(e);
    }
    panes.forEach(visit);
    const images=[];
    for(const section of sections) {
      // Only outer graphics with a single rendered raster/SVG are resized.
      for(const wrapper of $$('.graphic,.additional-information-qr',section)) {
        if(wrapper.parentElement.closest('.graphic,.additional-information-qr')) continue;
        if(wrapper.dataset.type==='math') continue;
        const media=$$('img,svg',wrapper).filter(e=>!e.closest('svg')||e.closest('svg')===e);
        if(media.length!==1) throw Error('Expected one img or svg in graphic in '+section.id);
        const im=media[0];
        const id=wrapper.dataset.optimizerId||wrapper.id||im.dataset.optimizerId||im.id||
          (wrapper.dataset.sid ? section.id+'/sid:'+wrapper.dataset.sid :
           wrapper.matches('.additional-information-qr') ? section.id+'/qr' : null);
        if(!id||images.some(x=>x.id===id)) throw Error('Every graphic/QR needs a unique stable identity (duplicate data-sid in one section requires data-optimizer-id)');
        const b=imageBox(im), w=size(b,'x'),h=size(b,'y');
        if(!(w>0&&h>0)) throw Error('Graphic has no measurable area: '+id);
        const ratio=im.tagName==='IMG'?im.naturalWidth/im.naturalHeight:(im.viewBox?.baseVal?.width/im.viewBox?.baseVal?.height || w/h);
        images.push({id,section:section.id,wrapper,im,width:w,ratio,fixed:wrapper.matches('.additional-information-qr')});
      }
      // Do not silently omit an unregistered content image.
      for(const im of $$('img',section)) if(visible(im)&&!im.closest('.graphic,.additional-information-qr')) throw Error('Unwrapped image in '+section.id+'; register in .graphic');
    }
    const fontElements={body_font:layout,title_font:$('.title',header),author_font:$('.authors',header)};
    if(!fontElements.title_font||!fontElements.author_font) throw Error('Missing title or author element');
    const fontVars={body_font:'--sections-font-scale',title_font:'--title-font-scale',author_font:'--authors-font-scale'};
    const fontBases=Object.fromEntries(Object.entries(fontElements).map(([k,e])=>{
      const scale=px(css(e).getPropertyValue(fontVars[k]))||1;
      return [k,px(css(e).fontSize)/scale];
    }));
    model={canvas,root,layout,header,panes,main,bottom,sections,groups,images,fontElements,signature,fontVars,fontBases};
    return {signature,sections:sections.map(e=>e.id),groups:groups.map(g=>({key:g.key,mode:g.mode,initial:g.initial})),
      images:images.map(({id,section,width,ratio,fixed})=>({id,section,width,ratio,fixed})),
      font_bases:fontBases, fonts:Object.fromEntries(Object.entries(fontElements).map(([k,e])=>[k,px(css(e).fontSize)]))};
  }
  function shares(g, values, violations) {
    const cuts=[0,...g.initial.map((_,i)=>values[g.key+'/'+i]),1];
    const widths=cuts.slice(1).map((v,i)=>v-cuts[i]);
    violations['boundary/'+g.key]=widths.reduce((a,v)=>a+Math.max(0,0.025-v),0);
    const safe=widths.map(w=>Math.max(.025,w)), total=safe.reduce((a,b)=>a+b,0);
    return safe.map(w=>w/total);
  }
  function overflow(e, bounds, boxes=[]) {
    const w=Math.max(1,size(bounds,'x')),h=Math.max(1,size(bounds,'y'));
    let dx=Math.max(0,e.scrollWidth-e.clientWidth),dy=Math.max(0,e.scrollHeight-e.clientHeight);
    for(const b of boxes){dx=Math.max(dx,bounds.l-b.l,b.r-bounds.r);dy=Math.max(dy,bounds.t-b.t,b.b-bounds.b);}
    // CSSOM client/scroll metrics are rounded; allow one CSS pixel.
    return [Math.max(0,dx-1)/w,Math.max(0,dy-1)/h];
  }
  function textBoxes(e) {
    const out=[], walker=document.createTreeWalker(e,NodeFilter.SHOW_TEXT);
    while(walker.nextNode()) {
      const n=walker.currentNode,p=n.parentElement;
      if(!n.textContent.trim()||!visible(p)||p.closest('.graphic,.additional-information-qr,script,style'))continue;
      const range=document.createRange();range.selectNodeContents(n);
      const c=css(p), lh=px(c.lineHeight)||px(c.fontSize)*1.2;
      for(const r of range.getClientRects()) if(r.width&&r.height){const pad=Math.max(0,lh-r.height)/2;out.push({l:r.left,r:r.right,t:r.top-pad,b:r.bottom+pad});}
    }
    return out;
  }
  // Approximate line length in characters from rendered text fragments. Only
  // penalize overly long lines; short paragraphs and narrow information cells
  // are not automatically bad. Text wrapping is already measured by Chromium.
  function lineQuality(e) {
    const paragraphs=$$('.content p,.section-content p,.content li,.section-content li',e).filter(visible);
    let score=0,count=0;
    for(const p of paragraphs){
      const lines=new Map(), font=px(css(p).fontSize);
      if(!font)continue;
      for(const b of textBoxes(p)){
        const key=Math.round((b.t+b.b)/2/(font*.3));
        lines.set(key,(lines.get(key)||0)+size(b,'x'));
      }
      for(const width of lines.values()){
        const approxChars=width/(font*.5);
        score+=clamp(1-Math.max(0,approxChars-85)/85);count++;
      }
    }
    return count?score/count:1;
  }
  function unionArea(boxes,bounds) {
    const a=boxes.map(b=>({l:Math.max(b.l,bounds.l),r:Math.min(b.r,bounds.r),t:Math.max(b.t,bounds.t),b:Math.min(b.b,bounds.b)})).filter(b=>b.r>b.l&&b.b>b.t);
    const xs=[...new Set(a.flatMap(b=>[b.l,b.r]))].sort((a,b)=>a-b);let area=0;
    for(let i=1;i<xs.length;i++){const l=xs[i-1],r=xs[i];const spans=a.filter(b=>b.l<r&&b.r>l).map(b=>[b.t,b.b]).sort((a,b)=>a[0]-b[0]);let end=-Infinity,total=0;for(const [t,b] of spans){total+=Math.max(0,b-Math.max(t,end));end=Math.max(end,b);}area+=(r-l)*total;}
    return area;
  }
  function partition(parent,nodes,axis,gap,violations,key) {
    const bounds=inner(parent), sorted=nodes.map(rect).sort((a,b)=>axis==='x'?a.l-b.l:a.t-b.t);
    const start=axis==='x'?'l':'t',end=axis==='x'?'r':'b',otherStart=axis==='x'?'t':'l',otherEnd=axis==='x'?'b':'r';
    let error=Math.abs(sorted[0][start]-bounds[start])+Math.abs(sorted.at(-1)[end]-bounds[end]);
    for(let i=1;i<sorted.length;i++)error+=Math.abs(sorted[i][start]-sorted[i-1][end]-gap);
    for(const r of sorted)error+=Math.abs(r[otherStart]-bounds[otherStart])+Math.abs(r[otherEnd]-bounds[otherEnd]);
    violations['partition/'+key]=Math.max(0,error-(2+2*nodes.length))/Math.max(1,size(bounds,axis));
  }
  async function apply(values) {
    if(!model)throw Error('Call discover first');
    lastValues={...values};
    const {root,layout,header,groups,images,fontElements,sections}=model, violations={};
    set(root,'overflow','hidden');set(layout,'flex','1 1 0px');set(layout,'height','0px');set(layout,'min-height','0');
    set(layout,'grid-auto-rows','minmax(0,1fr)');
    set(header,'flex','none');set(header,'min-height','0');
    for(const [k,v] of Object.entries(model.fontVars))set(model.canvas,v,String(values[k]/model.fontBases[k]));
    for(const e of [...model.panes,...$$('.section-parent',layout),...sections]){
      set(e,'min-width','0');set(e,'min-height','0');
      if(!e.matches('.section'))set(e,'overflow','hidden');
      if(e.matches('.pane,.section-parent'))set(e,'align-items','stretch');
    }
    // One row if there is no footer. Existing gaps stay untouched.
    if(!model.bottom.length)set(layout,'grid-template-rows','minmax(0,1fr)');
    if(model.main.length===1)set(layout,'grid-template-columns','minmax(0,1fr)');
    // Single-child flex containers still need to fill their allocated pane.
    for(const parent of [...model.panes,...$$('.section-parent',layout)]){
      const nodes=children(parent);if(nodes.length===1)set(nodes[0],'flex','1 1 0px');
    }
    for(const g of groups){
      const s=shares(g,values,violations);
      if(g.mode==='columns'||g.mode==='rows')set(layout,'grid-template-'+g.mode,s.map(x=>`minmax(0,${x}fr)`).join(' '));
      else {
        const c=css(g.parent), gap=px(g.axis==='x'?c.columnGap:c.rowGap);
        const available=size(inner(g.parent),g.axis)-gap*(g.nodes.length-1);
        violations['space/'+g.key]=Math.max(0,-available)/Math.max(1,size(rect(g.parent),g.axis));
        g.nodes.forEach((e,i)=>{set(e,'flex',`0 0 ${Math.max(0,available*s[i])}px`);set(e,'box-sizing','border-box');});
      }
    }
    for(const g of images)if(!g.fixed){
      const width=values['image/'+g.id];
      set(g.wrapper,'width',width+'px');set(g.wrapper,'height','auto');
      set(g.im,'width','100%');set(g.im,'height','auto');set(g.im,'aspect-ratio',String(g.ratio));
    }
    await document.fonts.ready;
    return violations;
  }
  function measure(violations={}) {
    const {root,layout,header,groups,images,sections,main,bottom}=model;
    const out={};
    for(const e of sections){
      e.scrollTop=0;e.scrollLeft=0;
      const bounds=inner(e), text=textBoxes(e), graphics=images.filter(g=>g.section===e.id), img=graphics.map(g=>imageBox(g.im));
      const fixed=$$('.graphic[data-type="math"]',e).filter(visible).map(rect);
      const extra=$$('table,pre,svg',e).filter(x=>visible(x)&&!x.closest('.graphic,.additional-information-qr')).map(rect);
      const boxes=[...text,...img,...fixed,...extra];
      const wrappers=$$('.graphic,.additional-information-qr',e).filter(visible).map(rect);
      const [ox,oy]=overflow(e,inner(e,false),[...boxes,...wrappers]);
      const area=Math.max(1,size(bounds,'x')*size(bounds,'y'));
      const residuals={};
      graphics.forEach((g,i)=>{const w=size(img[i],'x'),h=size(img[i],'y');residuals['aspect/'+g.id]=h>0?Math.max(0,Math.abs(w-h*g.ratio)-1)/Math.max(1,w):1;});
      out[e.id]={occupancy:clamp(unionArea(boxes,bounds)/area),overflow_x:ox,overflow_y:oy,
        image_scales:Object.fromEntries(graphics.map((g,i)=>[g.id,size(img[i],'x')])),text_quality:text.length?lineQuality(e):null,composition_quality:1,violations:residuals};
    }
    const rb=inner(root), lb=rect(layout), hb=rect(header), c=css(root);
    const [hx,hy]=overflow(header,inner(header,false),[...textBoxes(header),...$$('img',header).filter(visible).map(rect)]);
    violations.header_overflow=hx+hy;
    for(const e of Object.values(model.fontElements).filter(e=>e!==layout)){
      const [x,y]=overflow(e,inner(e,false),textBoxes(e));
      violations.header_overflow+=x+y;
    }
    violations.body_overflow=Math.max(0,lb.b-rb.b,lb.r-rb.r,rb.l-lb.l,rb.t-hb.t,hb.b+px(c.rowGap)-lb.t-1)/Math.max(1,size(rb,'y'));
    const lc=css(layout), l=inner(layout);
    const edgeError=Math.abs(lb.l-rb.l-px(lc.marginLeft))+Math.abs(rb.r-lb.r-px(lc.marginRight))+
      Math.abs(rb.b-lb.b-px(lc.marginBottom))+Math.abs(lb.t-hb.b-px(c.rowGap));
    violations.body_partition=Math.max(0,edgeError-4)/Math.max(1,size(rb,'x')+size(rb,'y'));
    // Check column partition inside first row, independent of footer.
    const mainRects=main.map(rect), rowTop=mainRects[0].t,rowBottom=mainRects[0].b;
    let err=Math.abs(mainRects[0].l-l.l)+Math.abs(mainRects.at(-1).r-l.r)+Math.abs(rowTop-l.t);
    mainRects.forEach((r,i)=>{err+=Math.abs(r.t-rowTop)+Math.abs(r.b-rowBottom);if(i)err+=Math.abs(r.l-mainRects[i-1].r-px(lc.columnGap));});
    if(bottom.length){const b=rect(bottom[0]);err+=Math.abs(b.l-l.l)+Math.abs(b.r-l.r)+Math.abs(b.t-rowBottom-px(lc.rowGap))+Math.abs(b.b-l.b);}else err+=Math.abs(rowBottom-l.b);
    violations.grid_partition=Math.max(0,err-4-main.length*2)/Math.max(1,size(l,'x')+size(l,'y'));
    for(const parent of [...model.panes,...$$('.section-parent',layout)]){
      const nodes=children(parent);if(!nodes.length)continue;
      const c=css(parent),axis=c.flexDirection.startsWith('row')?'x':'y';
      partition(parent,nodes,axis,px(axis==='x'?c.columnGap:c.rowGap),violations,parent.closest('.pane').id+'/'+nodes.map(identity).join(','));
    }
    return {sections:out,violations,header_quality:1,aesthetic_penalty:0};
  }
  function selector(e) {
    if(e.id)return '#'+CSS.escape(e.id);
    if(!e.parentElement)throw Error('Cannot identify detached node');
    return selector(e.parentElement)+' > :nth-child('+([...e.parentElement.children].indexOf(e)+1)+')';
  }
  function exportLayout() {
    // Export geometry, never the preview-only zoom/overflow overrides. Selectors
    // without IDs are valid only for the same rendered configuration snapshot.
    const styles=[];
    for(const [e, m] of undo){
      const properties={};
      for(const k of m.keys()) if(k!=='transform'&&k!=='overflow')properties[k]=e.style.getPropertyValue(k);
      if(Object.keys(properties).length)styles.push({selector:selector(e),properties});
    }
    const geometry={columns:[1],rows:[1],groups:[]};
    for(const g of model.groups){
      const fractions=shares(g,lastValues,{});
      if(g.mode==='flex')geometry.groups.push({parent:selector(g.parent),axis:g.axis,children:g.nodes.map(selector),fractions});
      else geometry[g.mode]=fractions;
    }
    const fonts=Object.fromEntries(Object.entries(model.fontVars).map(([k,v])=>[v,lastValues[k]/model.fontBases[k]]));
    const graphics=model.images.filter(g=>!g.fixed).map(g=>{
      const b=imageBox(g.im);return {id:g.id,section:g.section,sid:g.wrapper.dataset.sid||null,
        selector:selector(g.wrapper),width:size(b,'x'),height:size(b,'y'),placement:g.wrapper.dataset.placement||null};
    });
    return {signature:model.signature,styles,geometry,fonts,graphics};
  }
  window.posterOptimizerDOM={discover,reset,apply,measure,exportLayout,evaluate:async v=>measure(await apply(v))};
})();
