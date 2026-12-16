/* Load after layout-editor.js, only on editable posters. No invented HTTP API.
 * Application supplies optimize({pid,revision,reason}) and commit(result,context).
 * commit must atomically verify revision and persist via existing editor APIs.
 */
(() => {
  'use strict';
  window.installPosterOptimization = function ({optimize, commit, onResult=()=>{}, onError=console.error, delay=450}) {
    const layout=document.querySelector('#layout'), root=document.querySelector('#poster-content');
    if(!layout||!root||document.body.dataset.purchased==='true'||layout.dataset.purchased==='true'||document.body.dataset.readOnly==='true')return null;
    if(typeof optimize!=='function'||typeof commit!=='function')throw new TypeError('optimize and commit callbacks required');
    let revision=0, pending=null, timer, running=false, disposed=false;
    const pid=layout.dataset.pid;
    function schedule(){clearTimeout(timer);timer=setTimeout(run,delay);}
    function notify(reason='external'){
      if(disposed)return;
      pending={pid,revision:++revision,reason};schedule();
    }
    async function run(){
      if(disposed||running||!pending)return;
      const job=pending;pending=null;running=true;
      const isCurrent=()=>!disposed&&revision===job.revision;
      try{
        if(typeof window.flushPosterContent!=='function')throw Error('Poster save hook unavailable');
        await window.flushPosterContent();
        if(!isCurrent())return;
        const result=await optimize(job);
        if(!isCurrent())return;
        if(result.feasible){
          await commit(result,{...job,isCurrent});
        }
        if(isCurrent())onResult(result);
      }catch(error){if(isCurrent())onError(error);}
      finally{running=false;if(pending&&!disposed)schedule();}
    }
    function input(e){if(e.target.closest?.('[contenteditable="true"],[contenteditable="plaintext-only"]')){
      // Invalidate immediately; defer layout changes until editing settles.
      // Do not suppress real input even while an asynchronous commit is active.
      if(disposed)return;pending={pid,revision:++revision,reason:'content'};schedule();
    }}
    function updated(e){if(e.detail?.origin!=='optimizer')notify(e.detail?.reason||'external');}
    root.addEventListener('input',input);
    document.addEventListener('poster:updated',updated);
    return {notify, get revision(){return revision;},dispose(){disposed=true;clearTimeout(timer);root.removeEventListener('input',input);document.removeEventListener('poster:updated',updated);}};
  };
})();
