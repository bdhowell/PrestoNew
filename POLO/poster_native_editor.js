/* Install once in editable posters with application-specific transport callbacks.
 * Existing save events are the trigger. No HTTP endpoints are invented here. */
(() => {
    'use strict';
    window.installNativePosterOptimization = function ({optimize, commit,
        delay=450, initial=true, onResult=()=>{}, onError=console.error}={}) {
        const root=document.getElementById('poster-content'), layout=document.getElementById('layout');
        const data=document.body.dataset;
        if(!root || !layout || data.readOnly==='true' || data.purchased==='true' ||
            layout.dataset.purchased==='true' || data.printRender==='true' ||
            ['true','yes'].includes(new URLSearchParams(location.search).get('suppress'))) return null;
        if(typeof optimize!=='function'||typeof commit!=='function') throw TypeError('optimize and commit callbacks required');
        if(window.waitPosterOptimization) throw Error('Native poster optimization is already installed.');
        let revision=0, pending=null, running=false, disposed=false, timer=null, controller=null;
        const waiters=new Set();
        const pid=Number(layout.dataset.pid);
        const idle=()=>!pending&&!running;
        function settle(){if(idle()||disposed){for(const resolve of waiters)resolve();waiters.clear();}}
        function wait(){return idle()||disposed?Promise.resolve():new Promise(resolve=>waiters.add(resolve));}
        window.waitPosterOptimization=wait;
        function schedule(){clearTimeout(timer);timer=setTimeout(run,delay);}
        function invalidate(){
            if(disposed)return;
            ++revision;pending=null;clearTimeout(timer);controller?.abort();settle();
        }
        function notify(reason='saved'){
            if(disposed)return;
            ++revision;controller?.abort();pending={pid,revision,reason};schedule();
        }
        async function run(){
            if(disposed||running||!pending)return;
            const job=pending;pending=null;running=true;controller=new AbortController();
            const signal=controller.signal;
            const isCurrent=()=>!disposed&&!signal.aborted&&job.revision===revision;
            try{
                await window.posterGeometryReady;await window.posterSizingReady;
                await window.waitFitCancellation?.();
                if(!isCurrent())return;
                if(typeof window.flushPosterContent!=='function')throw Error('Content save hook unavailable');
                await window.flushPosterContent();
                if(!isCurrent()||window.posterResizeHasUnsavedChanges?.()||window.posterFontSizingHasUnsavedChanges?.())return;
                // optimize is read-only. A server snapshot token must accompany a result.
                const result=await optimize({...job,signal});
                if(!isCurrent()||window.posterResizeHasUnsavedChanges?.()||window.posterFontSizingHasUnsavedChanges?.())return;
                if(result.feasible){
                    // commit MUST check isCurrent immediately before the server request,
                    // compare authoritative revision in a transaction, and avoid stale DOM publication.
                    await commit(result,{...job,signal,isCurrent});
                    if(!isCurrent())return;
                    document.dispatchEvent(new CustomEvent('poster-layout-updated',{
                        detail:{origin:'optimizer',preserveFitRequests:true}
                    }));
                }
                if(isCurrent())onResult(result);
            }catch(error){if(isCurrent()&&error.name!=='AbortError')onError(error);}
            finally{running=false;controller=null;if(pending&&!disposed)schedule();settle();}
        }
        function saved(event){if(event.detail?.origin!=='optimizer')notify(event.detail?.reason||'saved');}
        function input(event){if(event.target.closest?.('[contenteditable]'))invalidate();}
        document.addEventListener('poster-layout-updated',saved);
        document.addEventListener('poster-layout-changing',invalidate);
        root.addEventListener('input',input,true);
        // This event is intentionally non-bubbling in layout-graphics.js.
        root.addEventListener('poster-graphic-growing',invalidate,true);
        if(initial)notify('initial');
        return {notify,invalidate,wait,get revision(){return revision;},dispose(){
            disposed=true;pending=null;clearTimeout(timer);controller?.abort();
            document.removeEventListener('poster-layout-updated',saved);
            document.removeEventListener('poster-layout-changing',invalidate);
            root.removeEventListener('input',input,true);
            root.removeEventListener('poster-graphic-growing',invalidate,true);
            if(window.waitPosterOptimization===wait)delete window.waitPosterOptimization;
            settle();
        }};
    };
})();
