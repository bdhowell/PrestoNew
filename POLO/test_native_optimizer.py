"""Native settings replay and real sample markup; no production server calls."""
import unittest
from pathlib import Path

from poster_optimizer import Options, PosterOptimizer
from poster_native_optimizer import NativeEvaluator, NativeSettings, optimize_native_poster
from poster_template_optimizer import SizeRange
import test_template_optimizer as fixture_module
from test_template_optimizer import fixture

ROOT=Path(__file__).parent

class NativeTests(unittest.TestCase):
    setUpClass=classmethod(fixture_module.TemplateTests.setUpClass.__func__)
    tearDownClass=classmethod(fixture_module.TemplateTests.tearDownClass.__func__)
    setUp=fixture_module.TemplateTests.setUp
    tearDown=fixture_module.TemplateTests.tearDown

    def boot(self, markup, *, synth=False, scale=1, patch=None):
        self.page.set_content(markup)
        self.page.evaluate('''({synth,scale})=>{
          document.body.dataset.optimizerPreview='true';document.body.dataset.printRender='true';
          const l=document.getElementById('layout'), h=document.getElementById('poster-header');
          h.querySelector('.title').id='title';h.querySelector('.authors').id='authors';
          if(!document.getElementById('content-save-status')){const e=document.createElement('output');e.id='content-save-status';document.body.append(e);}
          if(synth){
            const groups={vertical:{},horizontal:{}};
            let i=0;for(const e of l.querySelectorAll('.pane,.section-parent')){
              if(!e.id)e.id='group'+i++;const items=[...e.children].filter(x=>x.matches('.section,.section-parent'));
              if(items.length)groups[getComputedStyle(e).flexDirection==='row'?'horizontal':'vertical'][e.id]=items.map(()=>1/items.length);
            }
            l.dataset.initialGeometry=JSON.stringify({scale,header:.1,layout:.8,columns:l.classList.contains('two-column')?[1/3,2/3]:[.25,.5,.25],rows:l.querySelector(':scope>.horizontal')?[.8,.2]:[1],...groups});
            l.dataset.resizeSettings=JSON.stringify({left:0,right:0,bottom:0,introduction:null,conclusions:null,splits:{},sections:{}});
            const g=l.querySelector('.graphic');g.dataset.width='180';g.dataset.height='90';g.dataset.type='svg';g.style.height='90px';
          }
        }''',{'synth':synth,'scale':scale})
        if patch:
            self.page.evaluate("""patch=>{
                const l=document.getElementById('layout'), c=document.getElementById('poster-canvas');
                l.dataset.resizeSettings=JSON.stringify(patch.sizing);
                for(const [key,value] of Object.entries(patch.font_sizing))c.style.setProperty(`--${key}-font-scale`,value);
                for(const g of patch.graphics){const w=document.getElementById(g.section).querySelector('.graphic');
                    Object.assign(w.dataset,{width:String(g.width),height:String(g.height)});
                    Object.assign(w.style,{width:`${g.width}px`,height:`${g.height}px`});}
            }""",patch)
        for js in ('layout-authors.js','layout-geometry.js','layout-resize.js'):
            self.page.add_script_tag(path=str(ROOT.parent/'static'/'javascript'/js))
        self.page.evaluate('()=>window.posterSizingReady')

    def native_settings(self, d, *, fixed_fonts=False):
        def limit(key):
            x=d['fonts'][key]; b=x['base']; cur=b*x['percent']/100
            return SizeRange(cur,cur,cur,1,1) if fixed_fonts else SizeRange(b*.75,b*1.10,b*1.25,b*.04,b*.01)
        return NativeSettings(limit('body_font'),limit('title_font'),limit('author_font'),
            {x['id']:SizeRange(x['width']*.6,x['width'],x['width']*1.4,20,4) for x in d['graphics']},minimum_occupancy=None)

    def test_four_native_layouts_and_repeatability(self):
        for template in ('arena','alternate','central','vertical'):
            with self.subTest(template=template):
                self.boot(fixture(template),synth=True,scale=.8)
                e=NativeEvaluator(self.page); d=e.discover(); settings=self.native_settings(d)
                p=e.build_problem(settings); v={x.name:x.initial for x in p.parameters}; a=e(v)
                self.assertAlmostEqual(a.sections['results'].image_scales['chart'],144,delta=1)
                self.assertEqual(a.violations['grid_partition'],0,a.violations)
                b=dict(v); b['gutter/left']=.04;b['image/chart']=130;e(b)
                self.assertEqual(a,e(v))
                patch=e.export_layout();self.assertEqual(patch['graphics'][0]['width'],180)
                self.assertEqual(patch['sizing']['left'],0)
                self.assertEqual(patch['font_sizing']['sections'],v['body_font']/100)

    @unittest.skipUnless((ROOT/'templates/sample_poster_fragment.html').is_file(),
                         'saved poster sample fixture is not available')
    def test_sample_native_and_payload(self):
        css=ROOT.parent/'static/css'
        styles='\n'.join((css/n).read_text() for n in ('main.css','layout.css','graphics.css','layouts/alternate.css','fonts.css','themes.css'))
        markup=(ROOT/'templates/sample_poster_fragment.html').read_text()
        self.boot('<!doctype html><style>'+styles+'</style><body class="blue editorial corners-square colored-section-headers">'+markup+'</body>')
        e=NativeEvaluator(self.page); d=e.discover(); settings=self.native_settings(d, fixed_fonts=True)
        p=e.build_problem(settings); v={x.name:x.initial for x in p.parameters}; m=e(v)
        self.assertEqual(set(m.sections),{'introduction','methods','results','conclusions','citations','acknowledgements'})
        self.assertEqual(m.violations['grid_partition'],0,m.violations)
        result=PosterOptimizer(Options(max_evaluations=180,max_coupled_pairs=12)).optimize(p)
        e(result.values); patch=e.export_layout()
        self.assertEqual(patch['graphics'][0]['sid'],'2534')
        self.assertIn('results',patch['sizing']['splits'])
        self.assertIn('citations-acknowledgements-parent',patch['sizing']['sections'])
        print('Native sample:',result.feasible,dict(result.violations))

    def test_persisted_native_settings_replay(self):
        markup=fixture('alternate'); self.boot(markup,synth=True,scale=.8)
        e=NativeEvaluator(self.page); d=e.discover(); p=e.build_problem(self.native_settings(d))
        v={x.name:x.initial for x in p.parameters}
        v.update({'gutter/left':.04,'gutter/bottom':.02,'split/results':.65,'image/chart':160,'body_font':95})
        e(v); patch=e.export_layout()
        def dimensions():
            return self.page.evaluate("""()=>Object.fromEntries([...document.querySelectorAll('#layout .pane,#layout .section,#layout .section-parent')].map(e=>[e.id,[e.offsetWidth,e.offsetHeight]]))""")
        expected=dimensions()
        self.boot(markup,synth=True,scale=.8,patch=patch)
        actual=dimensions()
        self.assertEqual(set(expected),set(actual))
        for key in expected:
            for a,b in zip(expected[key],actual[key]): self.assertAlmostEqual(a,b,delta=1,msg=key)
        self.assertEqual(self.page.locator('#results .graphic').get_attribute('data-width'),'160')

    def test_native_update_event_and_stale_commit(self):
        self.page.set_content('<body data-purchased="false"><div id="poster-content"><div id="layout" data-pid="1"><div contenteditable="true">test</div></div></div></body>')
        self.page.add_script_tag(path=str(ROOT/'poster_native_editor.js'))
        out=self.page.evaluate('''async()=>{
          window.flushPosterContent=async()=>{};
          let release,started,commits=[],attempts=[],events=0;
          const start=new Promise(r=>started=r);
          document.addEventListener('poster-layout-updated',e=>{if(e.detail?.origin==='optimizer')events++});
          const hook=installNativePosterOptimization({initial:false,delay:1,
             optimize:async j=>{attempts.push(j.revision);if(attempts.length===1){started();await new Promise(r=>release=r)}return {feasible:true,revision:j.revision}},
             commit:async(result,context)=>{if(context.isCurrent())commits.push(result.revision)}});
          document.dispatchEvent(new Event('poster-layout-updated'));await start;
          document.querySelector('[contenteditable]').dispatchEvent(new Event('input',{bubbles:true}));
          document.dispatchEvent(new Event('poster-layout-updated'));release();
          await hook.wait();hook.dispose();
          document.body.dataset.purchased='true';const disabled=installNativePosterOptimization({})===null;
          return {attempts,commits,events,disabled};
        }''')
        self.assertEqual(out,{'attempts':[1,3],'commits':[3],'events':1,'disabled':True})
