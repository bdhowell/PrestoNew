"""Browser integration tests with supplied templates and synthetic generated content.
Set POSTER_TEMPLATE_DIR if originals are elsewhere. Requires Playwright/Chromium.
"""
import os
import shutil
import unittest
from pathlib import Path

from poster_optimizer import Options
from poster_template_optimizer import SizeRange, TemplateSettings, TemplateEvaluator, TemplatePosterSession

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ROOT = Path(os.environ.get('POSTER_TEMPLATE_DIR', PROJECT_ROOT / 'templates' / 'layouts'))
CSS_ROOT = PROJECT_ROOT / 'static' / 'css'

FONT = SizeRange(20, 28, 32, 2, .5)
TITLE = SizeRange(40, 58, 76, 4, 1)
AUTHOR = SizeRange(20, 28, 40, 2, .5)
IMAGE = SizeRange(90, 180, 350, 25, 5)
SVG = 'data:image/svg+xml,%3Csvg xmlns="http://www.w3.org/2000/svg" width="200" height="100"%3E%3Crect width="200" height="100" fill="blue"/%3E%3C/svg%3E'
# Build a surrogate for missing layouthead/layoutfoot and generated sections.
def fixture(template):
    import re
    from html import escape
    markup = re.sub(r'{%.*?%}', '', (ROOT / f'{template}.html').read_text())
    def populate(match):
        attrs, spec = match.group(1), match.group(2)
        def section(name):
            image = f'<div class="graphic" data-placement="left" data-optimizer-id="chart" style="width:180px"><img src=\'{SVG}\'></div>' if name=='results' else ''
            return f'<div class="section" id="{name}"><div class="header">{escape(name.title())}</div><div class="content section-content">{image}<p>Scientific content with multiple words and a few lines of explanation. Repeated words for a realistic wrapping test.</p></div></div>'
        blocks=[]
        for token in spec.split(','):
            names=token.split('|')
            blocks.append(section(names[0]) if len(names)==1 else '<div class="section-parent">'+''.join(map(section,names))+'</div>')
        return f'<div {attrs}>'+''.join(blocks)+'</div>'
    markup = re.sub(r'<div ([^>]*data-sections="([^"]+)"[^>]*)></div>', populate, markup)
    styles='\n'.join((CSS_ROOT / x).read_text() for x in ('layout.css','graphics.css',f'layouts/{template}.css'))
    return f'''<!doctype html><html><head><style>{styles}
    #poster-canvas {{ width:1800px;height:1600px;transform:scale(.5); --gutter: 24px;
    --body-font-face:Arial;--heading-font-face:Arial;--border-width:1px;--border-color:black;--background-color:white; }}
    </style></head><body><div id="poster-canvas"><div id="poster-content" data-fixed-geometry="true"><div id="poster-header" class="poster-header"><div class="logo-title"><div class="title">A scientific poster</div></div><div class="authors">Author One, Author Two</div></div>{markup}</div></div></body></html>'''


@unittest.skipIf(sync_playwright is None, 'Playwright not installed')
class TemplateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start()
        exe = os.environ.get('CHROMIUM_PATH') or shutil.which('chromium')
        try:
            cls.browser=cls.pw.chromium.launch(executable_path=exe, args=['--no-sandbox'])
        except Exception as exc:
            cls.pw.stop()
            raise unittest.SkipTest(f'Chromium unavailable: {exc}')

    @classmethod
    def tearDownClass(cls):
        cls.browser.close(); cls.pw.stop()

    def setUp(self):
        self.page=self.browser.new_page(viewport={'width':2000,'height':1800})
        self.settings=TemplateSettings(FONT,TITLE,AUTHOR,{'chart':IMAGE}, minimum_occupancy=None)

    def tearDown(self):
        self.page.close()

    def test_all_four_templates(self):
        for name in ('arena','central','alternate','vertical'):
            with self.subTest(name=name):
                self.page.set_content(fixture(name))
                adapter=TemplateEvaluator(self.page)
                p=adapter.build_problem(self.settings)
                values={x.name:x.initial for x in p.parameters}
                m=adapter(values)
                self.assertEqual(set(m.sections),{s.id for s in p.sections})
                self.assertEqual(m.violations['grid_partition'],0, m.violations)
                self.assertTrue(all(v==0 for k,v in m.violations.items() if k.startswith('partition/')),m.violations)
                self.assertAlmostEqual(m.sections['results'].image_scales['chart'],180,delta=1)
                self.assertEqual(self.page.locator('#poster-canvas').evaluate('(e)=>getComputedStyle(e).transform'),'none')
                self.assertEqual(len([g for g in adapter.description['groups'] if g['mode']=='rows']),int(name!='central'))
                # Repeat after different values to check deterministic evaluation.
                changed=dict(values);changed['image/chart']=120
                adapter(changed)
                self.assertEqual(m,adapter(values))
                adapter.reset()
                self.assertNotEqual(self.page.locator('#poster-canvas').evaluate('(e)=>getComputedStyle(e).transform'),'none')

    def test_detects_overflow_and_bad_legibility(self):
        self.page.set_content(fixture('central'))
        self.page.locator('#results p').evaluate('(e)=>e.textContent="longword ".repeat(5000)')
        adapter=TemplateEvaluator(self.page); p=adapter.build_problem(self.settings)
        values={x.name:x.initial for x in p.parameters}; values['image/chart']=40
        m=adapter(values)
        self.assertGreater(m.sections['results'].overflow_y,0)
        self.assertLess(m.sections['results'].image_scales['chart'],90)

    def test_requires_legibility_limits(self):
        self.page.set_content(fixture('central'))
        with self.assertRaisesRegex(ValueError,'legibility'):
            TemplateEvaluator(self.page).build_problem(TemplateSettings(FONT,TITLE,AUTHOR))

    def test_update_refreshes_and_publishes(self):
        published=[]; patches=[]
        s=TemplatePosterSession(self.page,refresh_preview=lambda:self.page.set_content(fixture('alternate')),
                                publish=lambda v:published.append(dict(v)),publish_patch=patches.append,options=Options(max_evaluations=200))
        r=s.on_poster_updated(self.settings)
        self.assertTrue(r.feasible,r.violations)
        self.assertEqual(len(published),1)
        self.assertEqual(len(patches),1)
        self.assertTrue(any(x['selector']=='#layout' for x in patches[0]['styles']))
        self.assertTrue(all('transform' not in x['properties'] for x in patches[0]['styles']))
        self.assertEqual(s.on_poster_updated(self.settings).feasible,True)
        self.assertEqual(len(published),2)

if __name__=='__main__': unittest.main()
