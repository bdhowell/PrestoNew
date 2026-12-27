# Poster optimization v3 — native Wikkit integration

This package supersedes the v2 integration. The Python optimization algorithm is retained (with optional quantization to match persisted values); the new native adapter **reuses the application's existing layout-geometry.js and layout-resize.js** instead of applying independent Grid and Flexbox geometry. The original v2 generic adapter remains for regression tests and standalone use. Do not install both editor event bridges.

## Application integration

The application now exposes `autoposter.autofit(pid, uid=uid)` as the server-side
entry point. `autoposter.autoposter(pid, uid=uid)` inserts selected graphics and
optimizes the same preview, so inserted content is not lost on a fresh render.
The adapter is importable as `POLO.poster_native_optimizer`; standalone imports
remain supported.

Async Playwright remains on its owning event loop. POLO's synchronous search
runs in a worker, forwarding evaluations to that loop. The renderer explicitly
marks an isolated read-only print preview and exposes native sizing only there.
Ordinary profiles and live editors do not receive the optimization bridge.

Default limits use the native 75-125% font range, 60% minimum occupancy,
vision-validated minimum physical graphic widths, and unchanged fixed
QR/equation sizes. Missing assets and illegible sources fail explicitly.
Default budgets are 350 evaluations and a 120-second preview deadline; a second
in-process optimization of the same poster is rejected.

Feasible results include `saved: true`. Infeasible results have `saved: false`,
`patch: null`, and constraint violations. Before committing, `PosterStore`
locks the poster and its input records, rechecks editability and purchase state,
and compares a fingerprint of poster settings, canonical sections, authors and
source records. Settings, initial geometry and sanitized graphic content are
written in one transaction. Stale jobs fail with HTTP 409 and save nothing.
Untouched canonical section text is retained rather than serialized from the
rendered DOM.

Evaluate leads to `/content/optimize` (or directly to `/layout/edit` when
`BRIANS_ADVANCED_FEATURES` is `false`), whose streaming `POST /content/optimize/{pid}` calls
`autoposter()` before opening `/layout/edit`.
The optional async `on_event` callback reports actual preview, graphic-selection,
legibility, search and save milestones; `autoposter()` also reports final
feasibility, save status, violations, evaluations and termination without exposing
the native patch. Its boolean return value is unchanged. Wikkit's major-spell
announcement, remaining steps and failure details appear on this dedicated page.
Both retry and manual editing remain available after failure.
The toolbar Auto-fit button calls `autofit()` through
`POST /magic/{pid}/optimize`, locks local editing during the search, and reloads
on a successful save to adopt private sizing/font state. Section-specific
text fitting remains separate. Errors and infeasible results are displayed
without reloading. The optional automatic editor-event bridge below is not
enabled; ordinary edits do not trigger optimization. The original standalone fixture tests
require assets not included in this folder. Application integration coverage is
in `tests/test_autoposter.py`, with transaction tests in `tests/test_posters.py`.

## What the new files do

| File | Purpose |
|---|---|
| `poster_optimizer.py` | Priority-weighted, feasibility-first, adaptive pattern search; optional coordinate quantization. |
| `poster_native_optimizer.py` | Native parameter discovery, physical-size limits, native output settings, Python entry point. |
| `poster_native_dom.js` | Applies typography and graphic dimensions and calls the existing native resize engine in an isolated preview. |
| `poster_dom.js` | Chromium measurement engine (only discovery and measurement are used by the native adapter). |
| `poster_native_editor.js` | Debounced committed-update trigger; invalidates stale jobs; exposes `waitPosterOptimization`. |
| `poster_template_optimizer.py` | Shared `SizeRange` and default priorities; legacy generic adapter. |
| `native/` | Proposed replacement JavaScript and optional layouthead change, plus original geometry/authors/theme CSS for tests. |
| `templates/` | Original template fixtures and anonymization-free supplied rendered poster fragment (sample image is a substitute). |
| `test_*.py` | Core, generic adapter, native adapter, event, and settings-replay regression tests. |

## 1. Application-owned geometry

The authoritative `data-initial-geometry` remains unchanged. `layout-resize.js` owns the interpretation of the `data-resize-settings` object. The optimizer searches these values using the same closure and `apply()` function as your editor:

- `left`, `right`, `bottom`: existing offsets, in [0, .15]. A two-column layout has no independently optimized right offset. The bottom offset exists only for templates with a bottom pane. These are offsets relative to the original layout size, not fractions of available grid tracks. In the current editor, increasing a left/right offset gives space to a side column at the expense of the central/results pane. The optimizer cannot enlarge that pane beyond the original baseline using those offsets. Expanding the native allowed range would require changing editor and backend validation.
- `introduction` / `conclusions`: existing legacy split fields, in [.25, .75]. `splits[id]`: other supported vertical pairs, including `results`. Pairs with more than two children are not searched, and out-of-range initial shares are preserved rather than written as invalid overrides.
- `sections[parent_id]`: horizontal group shares. The optimizer searches cumulative cuts and writes normalized positive shares. The original 20%-of-layout minimum is applied by the native engine. An infeasible narrow group is reported by DOM partition/overflow checks; the search cannot bypass it. The native row calculation was corrected to use available row width (rather than previous rendered child widths) and to avoid negative proportional allocations when the minimum is infeasible.

`native/layout-resize.js` exposes `posterNativeSizing` **only** when both `data-optimizer-preview="true"` and `data-print-render="true"` are present. It uses the existing native `apply()` without saving or canceling Auto-fit. Each candidate restores baseline flex/min-size declarations before applying the complete settings. This reduces search-order dependence. No candidate is applied to the user's live page.

## 2. Physical typography and graphics

The real font properties are `--sections-font-scale`, `--title-font-scale` and `--authors-font-scale`. The optimizer converts physical font bounds into integer slider percentages, respecting the existing 75–125% limits. It preserves `--poster-font-scale` and `--poster-font-tweak`. It uses the existing `balancePosterAuthors` routine with a deterministic width, caching its result per title/author font combination. This matches the normal geometry initialization on a fresh render, rather than the path-dependent manual slider's previous-height hint.

There are two distinct transforms: screen zoom on the canvas and physical fit on poster content. Only the latter affects print size. The measurement engine removes both transforms for layout measurements, then converts the measured graphic widths using the saved physical fit scale. At 96 CSS pixels per printed inch, pass limits in physical CSS pixels; for points use `points * 96 / 72`, for inches use `inches * 96`. Do not derive a minimum legible size from the user's existing display zoom.

Graphic identity is normally `section-id/sid:source-id` (e.g. `results/sid:2534` in the sample). Raster/SVG graphics retain their existing placement and are written as integer `data-width` and `data-height` plus matching inline CSS dimensions, preserving intrinsic aspect ratio to integer precision. The actual object-fit image rectangle, not the requested width, is tested for legibility. Fixed QR codes and already-typeset MathJax graphics have explicit minimum/preferred widths too, but are not resized by this native implementation. MathJax resizing is not yet verified against the application's serialization/typesetting code; the module will reject an untypeset math graphic. Use a separate policy for equation and QR legibility.

The safe raster DPI threshold in `data-graphics-safe-dpi` is a warning in the current editor. Set `enforce_raster_dpi=True` to make it an additional raster-size upper bound. This is distinct from minimum image legibility. A source too low-resolution for its required minimum triggers a configuration error. SVGs are not limited by raster DPI.

## 3. Install the front-end changes

Review the changes under `native/` against your source tree before deployment. The proposed changed files are:

- `layout-resize.js`: preview bridge, row-share calculation correction, immediate invalidation event and unsaved-state query.
- `layout-font-sizing.js`: immediate invalidation event and unsaved-state query.
- `layout-graphic-controls.js`: immediate invalidation during a graphic resize.
- `layout-theme.js`: invalidate pending optimization when beginning a theme or font-set save.
- `layout-profile.js`: wait for layout optimization before fetching the next profile or queuing text-fit suggestions.
- `layout-content.js`: existing manual Auto-fit waits for optimization to settle; no content rewrite algorithm changes.
- `layouthead.html`: load `poster_native_editor.js` in editable mode and mark an explicitly requested optimizer preview. Do not mark ordinary live pages with the preview flag.

`native/layout-geometry.js`, `native/layout-authors.js`, and `native/themes.css` are unchanged test dependencies. The four HTML templates, layout/graphics CSS, editor, zoom and graphic insertion scripts are not otherwise modified. In particular, retain your own current `layoutfoot.html`. Copy `poster_native_editor.js` to your static JavaScript directory. Loading it is not sufficient to enable automatic optimization; the application must install it with the transport callbacks in section 5.

## 4. Server-side optimization

Use a freshly loaded, authorized, fully rendered, dedicated print-preview page per authoritative configuration snapshot (reuse a browser, not the mutated preview DOM). Pass `optimizer_preview=True` and `read_only=True` into your template rendering, and make sure the server supplies all actual theme CSS, fonts, source images, MathJax, and persisted initial geometry. `layout-geometry.js` and the patched `layout-resize.js` must initialize in the preview; the adapter awaits both readiness promises and font/image decoding. Read-only and print-render flags prevent ordinary editor persistence/overlays, but do not replace server authorization. Never navigate a Playwright worker to an arbitrary URL supplied by a user.

The sync Playwright page and its browser must be used on their owning thread. Do not call synchronous Playwright directly from an async event loop. A dedicated worker or thread owning its own browser is appropriate; serialize work per poster and enforce a server deadline/evaluation budget.

Example (numbers below are illustrative only; use validated limits for the particular poster and source graphics):

```python
from poster_native_optimizer import NativeSettings, optimize_native_poster
from poster_template_optimizer import SizeRange
from poster_optimizer import Options

settings = NativeSettings(
    body_font=SizeRange(24, 32, 40, 2, 1),
    title_font=SizeRange(64, 90, 110, 4, 1),
    author_font=SizeRange(30, 40, 50, 2, 1),
    images={
        'results/sid:2534': SizeRange(400, 650, 950, 50, 8),
    },
    priorities={
        'results': 1, 'conclusions': 2, 'methods': 3,
        'introduction': 4, 'citations': 5,
        'acknowledgements': 6, 'information': 7,
    },
    minimum_occupancy=.60,
    # Set None per section if the 60% occupancy rule should be a preference.
    # occupancy_overrides={'citations': None, 'information': None},
)

# preview_page is already rendered from a captured server snapshot.
result = optimize_native_poster(
    preview_page, settings,
    options=Options(max_evaluations=350, max_coupled_pairs=24),
)
```

For inspection before specifying limits, instantiate `NativeEvaluator(preview_page)`, call `discover()`, then reuse that same evaluator via `build_problem(settings)` and `PosterOptimizer.optimize(problem)`. Do not construct another evaluator on the already mutated scratch page. `discover()` reports `fonts` with base physical font sizes and current percentages, graphics with actual physical widths, physical poster dimensions as `poster_width` and `poster_height`, and native group definitions. The convenience entry point runs against a fresh page and restores the winning candidate before exporting the patch. A fresh persisted layout is itself the warm start; no stale cross-configuration warm-state cache is required.

The priority order between Results and Information is illustrative; replace it with your actual unique priorities. Missing graphic legibility limits cause an explicit error. If no candidate meets the minimum occupancy, nonoverflow, and legibility constraints, `result['feasible']` is false, `patch` is null and `violations` identifies the failures. This is a heuristic; no result is proof that feasibility is impossible. The occupancy measurement is an approximation based on rendered line/image rectangles, not a validated aesthetic metric.

### Output schema

```python
{
    'feasible': True,
    'score': 0.81,  # illustrative
    'violations': {},
    'section_utilities': {...},
    'priority_weights': {...},
    'evaluations': 350,
    'termination': 'evaluation_limit',
    'patch': {
        'sizing': {
            'left': 0.02, 'right': 0.0, 'bottom': 0.04,
            'introduction': 0.48, 'conclusions': None,
            'splits': {'results': 0.69},
            'sections': {'citations-acknowledgements-parent': [0.54, 0.46]},
        },
        'font_sizing': {'sections': 0.96, 'title': 1.03, 'authors': 1.0},
        'graphics': [{'section': 'results', 'id': 'results/sid:2534',
                      'sid': '2534', 'width': 637, 'height': 895,
                      'placement': 'center', 'type': 'png'}],
    },
}
```

The optimizer does not rewrite source text or modify assignments or image placement. Preserve the initial geometry and any untouched resize keys. The backend should match graphic identity to the canonical section content (the editor's `data-section` can differ from the section element ID, e.g. `conclusions` vs `conclusion`). Modify only the approved integer dimensions and matching inline styles; run the same content validation/sanitization as `/layout/content`. Do not trust arbitrary client-generated HTML, URLs or styles. Note that `section` in the patch is the DOM section ID, **not necessarily** the canonical database name.

## 5. Connect the existing update workflow

The new event hook uses the exact existing `poster-layout-updated` event dispatched by the successful content, sizing, font, theme and QR save functions. Raw text input and `poster-graphic-growing` invalidate immediately; geometry/font/graphic/theme edits use `poster-layout-changing`. This prevents stale trial results from being published after another change. Events are debounced and jobs serialized. Display zoom alone is not a trigger. An initial optimization is enabled by default. `suppress=true`, print, purchased and read-only pages are excluded. `waitPosterOptimization()` allows the current profile/Auto-fit workflow to proceed after optimization settles; an optimizer publication is tagged `origin: 'optimizer'` and does not initiate another search.

```javascript
const hook = installNativePosterOptimization({
    delay: 450,
    initial: true,
    optimize: async ({pid, revision, reason, signal}) => {
        // App-defined read-only API: capture a persisted snapshot token, render
        // it in Playwright and return Python's result plus that token.
        return await requestPosterOptimization({pid, revision, reason, signal});
    },
    commit: async (result, context) => {
        if (!context.isCurrent()) return;
        // App-defined transaction: compare authoritative snapshot token and
        // persist all three settings groups atomically, then reconcile editor
        // state. A JS revision alone is NOT an authoritative version check.
        await commitOptimizedPoster(result, context);
    },
    onResult: result => {
        if (!result.feasible) {
            console.warn('No feasible layout found', result.violations);
        }
    },
    onError: error => console.error('Poster optimization failed', error),
});
```

The two callback functions in this example are intentional integration points, not functions supplied by this package. The uploaded frontend files reveal routes `/layout/geometry`, `/layout/sizing`, `/layout/font-sizing`, `/layout/content`, `/magic/{pid}/profile` and `/magic/{pid}/auto-fit...`. They do **not** reveal their Python implementations, validation, data schema, transaction semantics, or version identifiers. Do not issue a sequence of separate requests and call the result atomic. Prefer a server-side transaction over existing validated persistence functions:

1. Snapshot canonical text, source graphics, priorities, dimensions, topology, template, geometry, resize settings, font settings, and theme under an authoritative revision/version token.
2. Run optimization read-only against that snapshot. Abort obsolete work if practical. Return no patch for infeasible results.
3. In a single transaction, recheck ownership/editability (never update purchased/read-only posters) and compare the token with the latest state. Reject a stale result with a conflict response. Validate every setting and graphic dimension, and apply all changes or none.
4. Reconcile the live editor's private closure state with canonical saved settings and content before accepting further edits. Existing `layout-resize.js`, `layout-font-sizing.js` and `layout-content.js` have private in-memory state. Writing CSS or `dataset` alone is not sufficient. Until an atomic live-adoption hook is implemented, the simplest correctness-first integration is a controlled reload after a successful commit, with a server-side revision marker to prevent repeated initial optimization and with no unsaved local changes. A full live-adoption integration is deliberately not claimed here.
5. Publish `poster-layout-updated` tagged with origin optimizer (the bridge does this if the page remains mounted) so the profile reflects final geometry without reoptimization. Profile and text-fit behavior otherwise remain separate; do not cancel or revert explicitly applied text because the optimizer resized the poster.

Protect against both cross-tab/server conflicts and the client edit race during commit. `context.isCurrent()` checks local generation; it cannot enforce database atomicity or roll back an in-flight request. The commit callback needs a short interaction lock or safe reconciliation if local editing continues during the transaction. Navigation/purchase/download must also flush/wait on your integration's commit flow. Existing API save queues and cancellation behavior are preserved, but production HTTP concurrency was not tested here.

## 6. Run tests

```sh
python -m pip install playwright
python -m playwright install chromium
python -m unittest -v
```

If using system Chromium, set `CHROMIUM_PATH` if it is not on PATH. Tests need no production network or database access. The sample fixture uses the supplied section markup, the actual supplied `themes.css`, and a replacement graphic and locally available fonts; real source media, actual author font rendering and MathJax are not fully reproduced. Minimum occupancy was disabled and font sizes fixed in the native sample test to isolate geometry and allow the 180-evaluation search to be reproducible. This fixture reached feasibility; it does not prove that the production poster is physically legible or optimally designed. The other tests cover all four template structures, repeatability, physical scale, native settings replay, stale-result suppression and the original optimization core. See `TEST_RESULTS.txt`.

## 7. Remaining inputs for complete production integration

No more front-end layout files are needed for the principal optimization path. The main blockers are now backend code and actual preview assets: the Python handlers and persistence helpers for the existing routes, the server renderer used for PDF/print/profile generation, and your canonical graphic legibility evaluation/size limits. The `section-alias.js` and MathJax serialization implementation would also be useful for verifying live adoption and special graphic cases. The package is not a drop-in production installation without those pieces.
