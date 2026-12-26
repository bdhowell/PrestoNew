# Scientific Poster Layout Optimization

**Technical design, implementation and integration specification — version 3**  
**Date:** December 16, 2026  
**Implementation package:** `poster_optimization_v3.zip`

## Executive summary

The poster editor optimizes the presentation of a scientific poster by allocating its limited physical space according to section priority. The Results section has the highest priority, and Additional Information the lowest. The optimizer adjusts gutters, supported internal section boundaries, the shared body font, title and author typography, and individual graphic dimensions. It preserves the scientific content, template topology, section assignments, section ordering and graphic placement during each search.

The implemented algorithm is a feasibility-first, priority-weighted adaptive pattern search. It measures actual HTML/CSS rendering with Chromium through Playwright and reuses the application's native geometry and resizing code. An update to the poster triggers another optimization of the new configuration. The optimizer returns a native settings patch only when it finds a feasible layout; otherwise, it reports the remaining constraint violations.

The core search, native rendering adapter and editor event coordinator are implemented and tested. Production integration still requires authorized server-side preview rendering, authoritative snapshot/version checks, atomic persistence and reconciliation of live editor state. The package is not a drop-in production deployment.

## 1. Problem definition

A poster comprises a header (logo, title, authors and affiliations) and a body subdivided into one or more rectangular panes. Each pane contains sections or nested groups of sections. Panes fill the available body area except for gutters and outer margins. The body uses a shared font size, while title and author font sizes are separately adjustable. Graphics preserve their aspect ratios and have individual minimum legible sizes.

### 1.1 Configuration versus optimization variables

| Configuration, held constant during one run | Variables searched during that run |
|---|---|
| Physical poster dimensions and margins | Supported gutter offsets |
| Template topology and pane adjacency | Supported internal section splits and horizontal group shares |
| Section membership, ordering and unique priorities | Shared body font percentage |
| Text, headings and author content | Title and author font percentages |
| Graphic selection, type, placement and aspect ratio | Individual resizable graphic widths (height derived from aspect ratio) |
| Font family, theme and baseline physical fit scale | |
| Legibility limits and optimizer policy | |

Rewriting text, changing section assignment or moving a graphic does **not** introduce new variables into this optimizer. Such operations are external configuration updates. Each creates a new optimization problem, with the current persisted layout serving as the starting point. This separation allows the content editor and existing AI-assisted Auto-fit workflow to remain independent of the geometric optimizer.

### 1.2 Supported templates

| Template | Main columns (default CSS ratios) | Main pane contents, left to right | Full-width lower pane |
|---|---|---|---|
| Arena | 1:2:1 | Introduction + Methods; Results; Conclusions | Citations, Acknowledgements, Information |
| Central | 1:2:1 | Introduction + Methods; Results; Conclusions + grouped Citations/Acknowledgements/Information | None |
| Alternate | 1:2 | Introduction + Methods; Results + Conclusions | Grouped Citations/Acknowledgements |
| Vertical | 1:1:1 | Introduction + Methods; Results; Conclusions + Information | Citations, Acknowledgements |

These are template defaults, not necessarily the persisted baseline dimensions. The generated DOM is authoritative for actual section groups. Commas and pipes in `data-sections` describe the application's section and grouping structure. The optimizer discovers the actual generated groups rather than parsing a second independent template model. CSS Grid controls main pane tracks, while Flexbox controls internal allocations.

For a general rectilinear layout, a slicing tree or a shared-boundary constraint graph could represent the geometry. Neither is needed for the four existing templates; their native grid and flex rules already define the relevant constraints.

### 1.3 Hard constraints

A final candidate must satisfy the configured and measured constraints within numerical tolerance:

- Fixed physical poster dimensions, outer margins and native baseline fit scale.
- Valid positive pane and section dimensions, coverage of allocated space, preserved gutter widths and topology, and no unintended overlap or clipping.
- No horizontal or vertical section content overflow, including content hidden by overflow styles.
- Configured minimum body, title and author font sizes, subject to native editor bounds.
- Minimum physical graphic legibility, with aspect ratio preserved for resizable graphics.
- At least 60% section occupancy by default (at most 40% empty); individual sections may override or disable that requirement.
- Existing native resize limits and integer storage constraints; optional minimum raster DPI.

The browser adapter reports normalized residuals for measured violations. Native bounds restrict the search variables; the measurement layer checks the resulting geometry and content. A higher-priority section may not gain utility by violating a lower-priority section's hard constraints. Not every possible aesthetic or semantic defect is detectable by these checks.

## 2. Optimization model

Let $x$ be the vector of adjustable native layout parameters, $F$ the feasible set, and $U_i(x)$ the utility of section $i$.

### 2.1 Section priorities

Sort sections by unique priority, with rank $r_i=0$ for the highest priority. Use normalized exponential weights:

$$
w_i=\frac{b^{-r_i}}{\sum_j b^{-r_j}}
$$

The default base is $b=2$. Each successive priority receives half the preceding weight before normalization. A base of 1 gives equal weight to all sections; larger bases strengthen priority preferences. The configured intermediate ordering is illustrative until the application's authoritative priorities are supplied:

| Section ID | Priority | Relative weight, seven sections |
|---|---:|---:|
| `results` | 1 | 64 |
| `conclusions` | 2 | 32 |
| `methods` | 3 | 16 |
| `introduction` | 4 | 8 |
| `citations` | 5 | 4 |
| `acknowledgements` | 6 | 2 |
| `information` | 7 | 1 |

Absent sections are not scored. Weighted optimization is preferential, not strict: several lower-priority improvements may outweigh a sufficiently small higher-priority improvement. Strict priority could instead be implemented using sequential lexicographic optimization with tolerances that preserve higher-ranked utilities. That alternative is not implemented in v3.

### 2.2 Section utility

Each section receives a normalized weighted average of its applicable utility components:

$$
U_i=\frac{\sum_{k\in K_i} a_k u_{ik}}{\sum_{k\in K_i}a_k}
$$

| Component | Default weight | Interpretation |
|---|---:|---|
| Text readability | 0.30 | Font size and rendered text quality |
| Graphic presentation | 0.35 | Physical legibility and useful enlargement |
| Content density | 0.20 | Preferred content-to-space ratio |
| Composition | 0.15 | Rendered text/graphic arrangement quality |

The weights are configurable and renormalized when a component does not apply (e.g., a section without graphics). The default text utility assigns 70% to font-size utility and 30% to the browser-derived text-quality estimate. Graphics within a section are averaged using their individual weights. These utility scores are heuristics, not empirically calibrated measures of comprehension or aesthetics.

**Typography.** For a font size $f$, minimum $f_m$ and preferred $f_p$:

$$
T_f=\operatorname{clip}_{[0,1]}\left(\frac{f-f_m}{f_p-f_m}\right)
$$

The utility saturates at the preferred size. If the minimum and preferred sizes coincide, a size at or above that value receives full credit.

**Graphic presentation.** For physical graphic width $s$, minimum legible width $s_m$ and preferred width $s_p$:

$$
I(s)=\begin{cases}
0 & s<s_m\\
\min\left(1,\frac{\ln(s/s_m)}{\ln(s_p/s_m)}\right)&s\ge s_m
\end{cases}
$$

If minimum and preferred widths coincide, meeting the minimum earns full credit. Below-minimum width remains a hard violation, regardless of the utility score. The logarithmic function provides diminishing returns and saturates at the preferred size; enlarging an already comfortably legible graphic is not automatically beneficial. Minimum and preferred sizes must be supplied by the application's graphic legibility analysis for the intended viewing distance (approximately three feet to one meter), rather than inferred from the current displayed size.

**Content density.** Let $d$ be the measured fraction of a section occupied by rendered content. The preferred interval defaults to $[0.65,0.85]$, and full occupancy retains half credit:

$$
D(d)=\begin{cases}
d/l & d<l\\
1 & l\le d\le h\\
1-0.5(d-h)/(1-h)&d>h
\end{cases}
$$

Here $l$ and $h$ are the lower and upper preferred densities. The default hard minimum is separate from this utility. Occupancy is approximated from rendered text-line and graphic rectangles, not merely the bounding box of the entire content block.

### 2.3 Global objective and marginal allocation

For feasible layouts, maximize:

$$
Q(x)=\sum_i w_iU_i(x)+\lambda H(x)-\mu P(x),\qquad x\in F
$$

$H$ is header quality, including the title and author font utilities; $P$ is the poster-wide aesthetic penalty. Defaults are $\lambda=0.10$ and $\mu=0.05$. The header term discourages indiscriminately shrinking title and authors to free body space. The composite score is not a probability and need not be confined to $[0,1]$.

The marginal benefit of a candidate adjustment is the change in the global objective, including changes to *all* affected sections, header and aesthetic penalties. A movement that enlarges Results while shrinking Methods is beneficial if its net weighted utility increases and all hard constraints remain satisfied. Maximizing raw section area alone would incorrectly reward unused space.

### 2.4 Search algorithm

Text wrapping, float behavior and author line breaks create a nonsmooth, sometimes discontinuous objective. Consequently, derivative-free search is preferable to ordinary gradient descent. Linear constraint methods are useful for pure geometry but do not directly optimize the full browser-rendered objective. Differential evolution, simulated annealing or other multistart methods could supplement local search in a future full-optimization mode; they are not part of the shipped search.

The implemented adaptive pattern search proceeds as follows:

1. Start from the current persisted parameters. If infeasible, also try defaults and a conservative seed with adjustable fonts and graphics at their minimum bounds.
2. Evaluate a candidate by applying all parameters in the isolated browser preview, measuring the result, calculating constraint residuals and utility, and caching the evaluation by parameter vector.
3. Compare candidates with feasibility taking precedence over utility. Among infeasible candidates, prefer the lower sum of normalized violation residuals. Among feasible candidates, prefer higher global utility.
4. Poll positive and negative single-parameter adjustments at the current step sizes. Accept the best improving candidate.
5. If single adjustments stall, poll bounded pairs of coordinated changes, prioritizing boundary/font and boundary/graphic combinations. A coupled move may improve a poster when either component alone would cause overflow.
6. If no tested move improves the incumbent, reduce the steps, by half by default. Continue at the same resolution while improvements remain possible.
7. Stop at minimum step sizes, evaluation budget or iteration budget. Restore the best candidate, rather than the last candidate evaluated. Export a patch only if the best candidate is feasible.

```text
best = evaluate(current_parameters)
if not feasible(best):
    best = best_of(best, defaults, conservative_seed)

while search_budget_remains:
    candidate = best_single_coordinate_move(best, steps)
    if not better(candidate, best):
        candidate = best_coupled_move(best, steps)
    if better(candidate, best):
        best = candidate
    elif steps_are_at_minimum:
        break
    else:
        reduce_steps()

restore(best)
return feasible_patch_or_diagnostics(best)
```

The cache is local to a run and must not be reused after the configuration changes. A feasible incumbent is never replaced with an infeasible one. Search failure is not a mathematical proof that no feasible layout exists, and successful termination does not establish global optimality.

### 2.5 Search defaults

| Setting | Default |
|---|---:|
| `priority_base` | 2.0 |
| `font_fraction` | 0.70 |
| `step_reduction` | 0.50 |
| `max_evaluations` | 1,000 |
| `max_iterations` | 250 |
| `max_coupled_pairs` | 24 (`None` for all pairs, `0` to disable) |
| `improvement_tolerance` | $10^{-8}$ |
| `feasibility_tolerance` | $10^{-6}$ |
| `boundary_step` (native settings) | 0.04 |
| `boundary_min_step` (native settings) | 0.0025 |

Native typography is quantized to integer slider percentages and graphic dimensions to integer layout pixels. A smaller evaluation budget can be selected for interactive updates, and a larger budget for explicit optimization. Runtime depends on DOM complexity, typography balancing and browser rendering costs.

## 3. Implementation architecture

```text
Committed editor update / initial load
    -> Debounced optimization coordinator
    -> Authorized snapshot of canonical persisted poster
    -> Isolated Playwright print preview
       <-> Python feasibility-first pattern search
       <-> Native geometry, CSS and DOM measurements
    -> Feasible native settings patch OR violation diagnostics
    -> Authoritative version check and atomic persistence (application)
    -> Reconcile editor state / controlled reload (application)
    -> Profile final layout; optionally Auto-fit remaining content problems
```

The core Python engine has no browser dependency. The native integration requires Python 3.10+ and synchronous Playwright/Chromium. Its evaluator discovers the DOM, delegates geometry application to the existing editor's resize engine, and reports section measurements to the Python search. This design avoids maintaining a competing layout algorithm and lets the existing browser rendering engine handle text wrapping, float placement, nested groups and theme styles.

### 3.1 Implementation files

| File | Purpose |
|---|---|
| `poster_optimizer.py` | Priority-weighted, feasibility-first, adaptive pattern search; optional coordinate quantization. |
| `poster_native_optimizer.py` | Native parameter discovery, physical-size limits, native output settings, Python entry point. |
| `poster_native_dom.js` | Applies typography and graphic dimensions and calls the existing native resize engine in an isolated preview. |
| `poster_dom.js` | Chromium measurement engine (only discovery and measurement are used by the native adapter). |
| `poster_native_editor.js` | Debounced committed-update trigger; invalidates stale jobs; exposes `waitPosterOptimization`. |
| `poster_template_optimizer.py` | Shared `SizeRange` and default priorities; legacy generic adapter. |
| `native/` | Proposed replacement JavaScript and optional layouthead change, plus original geometry/authors/theme CSS for tests. |
| `templates/` | Original template fixtures and rendered sample poster fragment with a substitute graphic. |
| `test_*.py` | Core, generic adapter, native adapter, event, and settings-replay regression tests. |

## 4. Native geometry

The authoritative `data-initial-geometry` remains unchanged. `layout-resize.js` owns the interpretation of the `data-resize-settings` object. The optimizer searches these values using the same closure and `apply()` function as the editor:

- `left`, `right`, `bottom`: existing offsets, in [0, .15]. A two-column layout has no independently optimized right offset. The bottom offset exists only for templates with a bottom pane. These are offsets relative to the original layout size, not fractions of available grid tracks. In the current editor, increasing a left/right offset gives space to a side column at the expense of the central/results pane. The optimizer cannot enlarge that pane beyond the original baseline using those offsets. Expanding the native allowed range would require changing editor and backend validation.
- `introduction` / `conclusions`: existing legacy split fields, in [.25, .75]. `splits[id]`: other supported vertical pairs, including `results`. Pairs with more than two children are not searched, and out-of-range initial shares are preserved rather than written as invalid overrides.
- `sections[parent_id]`: horizontal group shares. The optimizer searches cumulative cuts and writes normalized positive shares. The original 20%-of-layout minimum is applied by the native engine. An infeasible narrow group is reported by DOM partition/overflow checks; the search cannot bypass it. The native row calculation was corrected to use available row width (rather than previous rendered child widths) and to avoid negative proportional allocations when the minimum is infeasible.

`native/layout-resize.js` exposes `posterNativeSizing` **only** when both `data-optimizer-preview="true"` and `data-print-render="true"` are present. It uses the existing native `apply()` without saving or canceling Auto-fit. Each candidate restores baseline flex/min-size declarations before applying the complete settings. This reduces search-order dependence. No candidate is applied to the user's live page.

## 5. Physical typography and graphics

The real font properties are `--sections-font-scale`, `--title-font-scale` and `--authors-font-scale`. The optimizer converts physical font bounds into integer slider percentages, respecting the existing 75–125% limits. It preserves `--poster-font-scale` and `--poster-font-tweak`. It uses the existing `balancePosterAuthors` routine with a deterministic width, caching its result per title/author font combination. This matches the normal geometry initialization on a fresh render, rather than the path-dependent manual slider's previous-height hint.

There are two distinct transforms: screen zoom on the canvas and physical fit on poster content. Only the latter affects print size. The measurement engine removes both transforms for layout measurements, then converts the measured graphic widths using the saved physical fit scale. At 96 CSS pixels per printed inch, pass limits in physical CSS pixels; for points use `points * 96 / 72`, for inches use `inches * 96`. Do not derive a minimum legible size from the user's existing display zoom.

Graphic identity is normally `section-id/sid:source-id` (e.g. `results/sid:2534` in the sample). Raster/SVG graphics retain their existing placement and are written as integer `data-width` and `data-height` plus matching inline CSS dimensions, preserving intrinsic aspect ratio to integer precision. The actual object-fit image rectangle, not the requested width, is tested for legibility. Fixed QR codes and already-typeset MathJax graphics have explicit minimum/preferred widths too, but are not resized by this native implementation. MathJax resizing is not yet verified against the application's serialization/typesetting code; the module will reject an untypeset math graphic. Use a separate policy for equation and QR legibility.

The safe raster DPI threshold in `data-graphics-safe-dpi` is a warning in the current editor. Set `enforce_raster_dpi=True` to make it an additional raster-size upper bound. This is distinct from minimum image legibility. A source too low-resolution for its required minimum triggers a configuration error. SVGs are not limited by raster DPI.

## 6. Front-end integration

Review the changes under `native/` against the application source tree before deployment. The proposed changed files are:

- `layout-resize.js`: preview bridge, row-share calculation correction, immediate invalidation event and unsaved-state query.
- `layout-font-sizing.js`: immediate invalidation event and unsaved-state query.
- `layout-graphic-controls.js`: immediate invalidation during a graphic resize.
- `layout-theme.js`: invalidate pending optimization when beginning a theme or font-set save.
- `layout-profile.js`: wait for layout optimization before fetching the next profile or queuing text-fit suggestions.
- `layout-content.js`: existing manual Auto-fit waits for optimization to settle; no content rewrite algorithm changes.
- `layouthead.html`: load `poster_native_editor.js` in editable mode and mark an explicitly requested optimizer preview. Do not mark ordinary live pages with the preview flag.

`native/layout-geometry.js`, `native/layout-authors.js`, and `native/themes.css` are unchanged test dependencies. The four HTML templates, layout/graphics CSS, editor, zoom and graphic insertion scripts are not otherwise modified. In particular, retain the existing `layoutfoot.html`. Copy `poster_native_editor.js` to the static JavaScript directory. Loading it is not sufficient to enable automatic optimization; the application must install it with the transport callbacks in Section 8.

## 7. Python API and preview rendering

Use a freshly loaded, authorized, fully rendered, dedicated print-preview page per authoritative configuration snapshot (reuse a browser, not the mutated preview DOM). Pass `optimizer_preview=True` and `read_only=True` into the template rendering, and make sure the server supplies all actual theme CSS, fonts, source images, MathJax, and persisted initial geometry. `layout-geometry.js` and the patched `layout-resize.js` must initialize in the preview; the adapter awaits both readiness promises and font/image decoding. Read-only and print-render flags prevent ordinary editor persistence/overlays, but do not replace server authorization. Never navigate a Playwright worker to an arbitrary URL supplied by a user.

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

For inspection before specifying limits, instantiate `NativeEvaluator(preview_page)`, call `discover()`, then reuse that same evaluator via `build_problem(settings)` and `PosterOptimizer.optimize(problem)`. Do not construct another evaluator on the already mutated scratch page. `discover()` reports `fonts` with base physical font sizes and current percentages, graphics with actual physical widths, and native group definitions. The convenience entry point runs against a fresh page and restores the winning candidate before exporting the patch. A fresh persisted layout is itself the warm start; no stale cross-configuration warm-state cache is required.

The priority order between Results and Information is illustrative; replace it with the authoritative unique priorities. Missing graphic legibility limits cause an explicit error. If no candidate meets the minimum occupancy, nonoverflow, and legibility constraints, `result['feasible']` is false, `patch` is null and `violations` identifies the failures. This is a heuristic; no result is proof that feasibility is impossible. The occupancy measurement is an approximation based on rendered line/image rectangles, not a validated aesthetic metric.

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

## 8. Update lifecycle and persistence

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

Protect against both cross-tab/server conflicts and the client edit race during commit. `context.isCurrent()` checks local generation; it cannot enforce database atomicity or roll back an in-flight request. The commit callback needs a short interaction lock or safe reconciliation if local editing continues during the transaction. Navigation/purchase/download must also flush/wait on the integration's commit flow. Existing API save queues and cancellation behavior are preserved, but production HTTP concurrency was not tested here.

## 9. Verification and testing

```sh
python -m pip install playwright
python -m playwright install chromium
python -m unittest -v
```

If using system Chromium, set `CHROMIUM_PATH` if it is not on PATH. Tests need no production network or database access. The recorded test run passed all 16 automated tests (11.305 seconds). The sample fixture uses the supplied section markup, the actual supplied `themes.css`, and a replacement graphic and locally available fonts; real source media, actual author font rendering and MathJax are not fully reproduced. Minimum occupancy was disabled and font sizes fixed in the native sample test to isolate geometry and allow the 180-evaluation search to be reproducible. This fixture reached feasibility; it does not prove that the production poster is physically legible or optimally designed. The other tests cover all four template structures, repeatability, physical scale, native settings replay, stale-result suppression and the original optimization core. See `TEST_RESULTS.txt`.

### 9.1 Recorded regression coverage

| Test suite | Tests passed | Coverage |
|---|---:|---|
| `test_poster_optimizer.py` | 6 | Priority weighting, coupled search, actual graphic size and occupancy, limits, remeasurement, update/failure handling |
| `test_template_optimizer.py` | 4 | Four templates, overflow and legibility, required image limits, refresh and publication |
| `test_sample_poster.py` | 2 | Rendered sample markup and stale revision handling |
| `test_native_optimizer.py` | 4 | Native template geometry and repeatability, update events and stale commits, settings replay, sample payload |
| **Total** | **16** | **All passed in the recorded v3 test run** |

## 10. Remaining production work

The remaining production work is concentrated in the following areas:

| Work item | Required outcome |
|---|---|
| Python route handlers and storage helpers | Reuse validated existing geometry, sizing, typography and content persistence operations within an authorized atomic transaction. |
| Server-side PDF/print/profile renderer | Supply an isolated, fully rendered preview from a consistent snapshot; use actual fonts, graphics and theme styles. |
| Authoritative revision/version contract | Reject outdated results across tabs and requests; protect purchase and navigation flows. |
| Editor state reconciliation | Adopt committed settings without overwriting subsequent edits or triggering recursive optimization; controlled reload is the initial correctness-first approach. |
| Graphic legibility analysis | Provide minimum, preferred and maximum physical sizes from the application's validated legibility estimates. |
| Native sizing limits | Evaluate signed gutter offsets if Results needs to grow beyond its initial allocation; change editor and backend validation together. |
| Special graphics and aliases | Verify MathJax serialization, QR legibility and canonical section-name mapping (`section-alias.js`). |
| Quality calibration and production testing | Validate utility weights and occupancy thresholds on actual scientific posters; measure search cost and test concurrent saving, stale commits and PDF output. |

The principal front-end optimization path is implemented. No production HTTP transaction, real-asset legibility validation or live editor adoption has been demonstrated by the included tests. Until these remaining integration tasks are completed, the optimizer should be treated as a tested development package rather than a production-ready installation.
