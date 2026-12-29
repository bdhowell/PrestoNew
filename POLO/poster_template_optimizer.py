"""Template-aware adapter for the four supplied HTML/CSS poster layouts.

Use a dedicated, fully rendered synchronous Playwright preview. The editor must
refresh the preview after external updates and publish feasible values to its
existing persistence/resize machinery. No browser access is required by core.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from math import isfinite
from pathlib import Path
from typing import Any

if __package__:
    from .poster_optimizer import (
        ImageSpec,
        Kind,
        OptimizationResult,
        Options,
        Parameter,
        PosterMeasurement,
        PosterOptimizer,
        PosterProblem,
        PosterSession,
        SectionSpec,
        SyncPage,
        Values,
    )
else:
    from poster_optimizer import (
        ImageSpec,
        Kind,
        OptimizationResult,
        Options,
        Parameter,
        PosterMeasurement,
        PosterOptimizer,
        PosterProblem,
        PosterSession,
        SectionSpec,
        SyncPage,
        Values,
    )

# Only the endpoints of the ordering were specified; supply your actual ranking.
DEFAULT_PRIORITIES = {
    'results': 1, 'conclusions': 2, 'methods': 3, 'introduction': 4,
    'citations': 5, 'acknowledgements': 6, 'information': 7, 'abstract': 8,
}


@dataclass(frozen=True)
class SizeRange:
    """Unzoomed CSS pixels at the poster's physical output dimensions."""
    minimum: float
    preferred: float
    maximum: float
    step: float
    min_step: float

    def __post_init__(self) -> None:
        if not all(isfinite(x) for x in (self.minimum, self.preferred, self.maximum,
                                         self.step, self.min_step)):
            raise ValueError('SizeRange must be finite')
        if not 0 < self.minimum <= self.preferred <= self.maximum or not 0 < self.min_step <= self.step:
            raise ValueError('Invalid SizeRange')

    def parameter(self, name: str, kind: Kind, initial: float) -> Parameter:
        return Parameter(name, kind, max(self.minimum, min(self.maximum, initial)),
                         self.minimum, self.maximum, self.step, self.min_step, self.preferred)


@dataclass(frozen=True)
class TemplateSettings:
    body_font: SizeRange
    title_font: SizeRange
    author_font: SizeRange
    # Keys are stable data-optimizer-id or id attributes on the graphic wrappers.
    # For fixed QR, minimum/preferred are used; maximum is not a resize limit.
    images: Mapping[str, SizeRange] = field(default_factory=dict)
    priorities: Mapping[str, int] = field(default_factory=lambda: dict(DEFAULT_PRIORITIES))
    minimum_occupancy: float | None = 0.60
    occupancy_overrides: Mapping[str, float | None] = field(default_factory=dict)
    boundary_step: float = .04
    boundary_min_step: float = .0025
    optimize_section_boundaries: bool = True

    def __post_init__(self) -> None:
        if not 0 < self.boundary_min_step <= self.boundary_step <= 1:
            raise ValueError('Invalid boundary steps')


class TemplateEvaluator:
    """Discover actual generated section markup, install bridge, measure candidates."""

    def __init__(self, page: SyncPage) -> None:
        self.page = page
        self.description: dict[str, Any] | None = None

    def discover(self) -> dict[str, Any]:
        if not self.page.evaluate('() => Boolean(window.posterOptimizerDOM)'):
            self.page.evaluate(Path(__file__).with_name('poster_dom.js').read_text(encoding='utf-8'))
        self.description = self.page.evaluate('() => window.posterOptimizerDOM.discover()')
        return self.description

    def __call__(self, values: Values) -> PosterMeasurement:
        data = self.page.evaluate('v => window.posterOptimizerDOM.evaluate(v)', dict(values))
        return PosterMeasurement.from_mapping(data)

    def export_layout(self) -> dict[str, Any]:
        """Geometry-only CSS patch for the identical DOM snapshot; no zoom changes."""
        return self.page.evaluate('() => window.posterOptimizerDOM.exportLayout()')

    def reset(self) -> None:
        self.page.evaluate('() => window.posterOptimizerDOM?.reset()')

    def build_problem(self, settings: TemplateSettings) -> PosterProblem:
        d = self.discover()
        params = []
        for kind, limits in ((Kind.BODY_FONT, settings.body_font),
                             (Kind.TITLE_FONT, settings.title_font),
                             (Kind.AUTHOR_FONT, settings.author_font)):
            params.append(limits.parameter(kind.value, kind, d['fonts'][kind.value]))
        for group in d['groups']:
            is_flex = group['mode'] == 'flex'
            kind = Kind.SECTION_BOUNDARY if is_flex else Kind.GUTTER
            for i, v in enumerate(group['initial']):
                # The bridge also checks adjacent cuts and a positive minimum share.
                initial = min(.975, max(.025, v))
                lower, upper = (.025, .975) if not is_flex or settings.optimize_section_boundaries else (initial, initial)
                params.append(Parameter(f"{group['key']}/{i}", kind, initial, lower,
                                        upper, settings.boundary_step, settings.boundary_min_step))
        image_specs: dict[str, list[ImageSpec]] = {s: [] for s in d['sections']}
        for image in d['images']:
            key = image['id']
            if key not in settings.images:
                raise ValueError(f'Missing physical legibility limits for graphic {key!r}')
            limits = settings.images[key]
            image_specs[image['section']].append(ImageSpec(key, limits.minimum, limits.preferred))
            if not image['fixed']:
                params.append(limits.parameter('image/'+key, Kind.IMAGE_SCALE, image['width']))
        sections = tuple(SectionSpec(s, settings.priorities[s], tuple(image_specs[s]),
                                     settings.occupancy_overrides.get(s, settings.minimum_occupancy))
                         for s in d['sections'])
        return PosterProblem(tuple(params), sections, self)


class TemplatePosterSession:
    """Call once per committed external edit, on the owning Playwright thread.

    The callback refresh_preview must load a complete, current snapshot from the
    editor; it must not use the last candidate as its source. publish receives
    feasible values only. Both callbacks are application integration points.
    """

    def __init__(self, page: SyncPage, *, refresh_preview: Callable[[], None],
                 publish: Callable[[Values], None], options: Options | None = None,
                 publish_patch: Callable[[dict[str, Any]], None] | None = None) -> None:
        self.evaluator = TemplateEvaluator(page)
        self.refresh_preview = refresh_preview
        self.publish = publish
        self.publish_patch = publish_patch
        self.session = PosterSession(PosterOptimizer(options))
        self.busy = False

    def on_poster_updated(self, settings: TemplateSettings, *,
                          honor_current: bool = False) -> OptimizationResult:
        if self.busy:
            raise RuntimeError('Ignore optimizer-generated updates; serialize external edits')
        self.busy = True
        try:
            self.evaluator.reset()
            self.refresh_preview()
            problem = self.evaluator.build_problem(settings)
            overrides = {p.name: p.initial for p in problem.parameters} if honor_current else None
            result = self.session.on_poster_updated(problem, overrides=overrides)
            # Search leaves the last trial on the scratch DOM, not necessarily best.
            # Restore the best candidate on preview for inspection only.
            self.evaluator(result.values)
            if result.feasible:
                patch = self.evaluator.export_layout() if self.publish_patch else None
                self.publish(result.values)
                if self.publish_patch is not None and patch is not None:
                    self.publish_patch(patch)
            return result
        finally:
            self.busy = False
