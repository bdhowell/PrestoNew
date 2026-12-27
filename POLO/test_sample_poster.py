"""Actual saved poster markup, supplied local CSS; missing image/theme/fonts substituted."""
from pathlib import Path
import unittest
import test_template_optimizer as browser_fixture
from poster_template_optimizer import TemplateEvaluator, TemplateSettings, SizeRange
from poster_optimizer import Options, PosterOptimizer

class SampleTests(unittest.TestCase):
    setUpClass = classmethod(browser_fixture.TemplateTests.setUpClass.__func__)
    tearDownClass = classmethod(browser_fixture.TemplateTests.tearDownClass.__func__)
    setUp = browser_fixture.TemplateTests.setUp
    tearDown = browser_fixture.TemplateTests.tearDown
    @unittest.skipUnless((Path(__file__).parent/'templates/sample_poster_fragment.html').is_file(),
                         'saved poster sample fixture is not available')
    def test_actual_markup(self):
        root=Path(__file__).parent/'templates'
        css=Path(__file__).resolve().parent.parent/'static/css'
        styles='\n'.join((css/x).read_text() for x in ('main.css','layout.css','graphics.css','layouts/alternate.css','fonts.css'))
        markup=(root/'sample_poster_fragment.html').read_text()
        self.page.set_content('<!doctype html><style>'+styles+':root{--background-color:white;--border-width:2px;--border-color:black;--border-radius:0;--text-color:black;--header-font-color:black}</style><body class="editorial">'+markup+'</body>')
        adapter=TemplateEvaluator(self.page)
        d=adapter.discover()
        self.assertEqual(d['images'][0]['id'],'results/sid:2534')
        self.assertAlmostEqual(d['images'][0]['width'],637,delta=1)
        def limits(k):
            b=d['font_bases'][k];return SizeRange(b*.75,b*1.10,b*1.25,b*.04,b*.01)
        settings=TemplateSettings(limits('body_font'),limits('title_font'),limits('author_font'),{'results/sid:2534':SizeRange(400,650,950,50,10)},minimum_occupancy=None)
        p=adapter.build_problem(settings)
        initial={x.name:x.initial for x in p.parameters}
        m=adapter(initial)
        self.assertEqual(set(m.sections),{'introduction','methods','results','conclusions','citations','acknowledgements'})
        self.assertEqual(m.violations['grid_partition'],0)
        result=PosterOptimizer(Options(max_evaluations=180)).optimize(p)
        adapter(result.values)
        patch=adapter.export_layout()
        self.assertEqual(patch['graphics'][0]['sid'],'2534')
        self.assertAlmostEqual(patch['fonts']['--sections-font-scale'],result.values['body_font']/d['font_bases']['body_font'])
        self.assertAlmostEqual(sum(patch['geometry']['columns']),1)
        print('\nSample fixture feasible:',result.feasible,'violations:',dict(result.violations))
        adapter.reset()

    def test_editor_revision_guard(self):
        self.page.set_content('<body data-purchased="false"><div id="poster-content"><div id="layout" data-pid="1"><div contenteditable="true">test</div></div></div></body>')
        self.page.add_script_tag(path=str(Path(__file__).parent/'poster_editor_integration.js'))
        outcome=self.page.evaluate('''async () => {
          window.flushPosterContent=async()=>{};let release,started;const start=new Promise(r=>started=r);let commits=[];
          const h=installPosterOptimization({delay:1,optimize:async j=>{if(j.revision===1){started();await new Promise(r=>release=r);}return {feasible:true,revision:j.revision};},commit:async r=>commits.push(r.revision)});
          h.notify('first');await start;h.notify('second');release();await new Promise(r=>setTimeout(r,100));h.dispose();
          document.body.dataset.purchased='true';const disabled=installPosterOptimization({});return {commits,disabled:disabled===null};
        }''')
        self.assertEqual(outcome,{'commits':[2],'disabled':True})
