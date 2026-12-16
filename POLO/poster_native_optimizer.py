"""Native persisted-settings adapter for Wikkit's poster editor.

Evaluate on an isolated, fully rendered print preview. Do not run on a live editor.
Server transaction and authorization remain the application's responsibility.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from math import ceil, floor
from pathlib import Path
from typing import Any

if __package__:
    from .poster_optimizer import (
        ImageSpec,
        Kind,
        Options,
        Parameter,
        PosterMeasurement,
        PosterOptimizer,
        PosterProblem,
        SectionSpec,
        SyncPage,
        Values,
    )
    from .poster_template_optimizer import DEFAULT_PRIORITIES, SizeRange
else:
    from poster_optimizer import (
        ImageSpec,
        Kind,
        Options,
        Parameter,
        PosterMeasurement,
        PosterOptimizer,
        PosterProblem,
        SectionSpec,
        SyncPage,
        Values,
    )
    from poster_template_optimizer import DEFAULT_PRIORITIES, SizeRange


@dataclass(frozen=True)
class NativeSettings:
    """Physical CSS-pixel limits (96 px/in); fonts are converted to native slider %.

    Each image limit is keyed by its section/graphic ID. Actual legibility
    limits must be supplied; no guesses from a graphic's current width.
    """
    body_font: SizeRange
    title_font: SizeRange
    author_font: SizeRange
    images: Mapping[str, SizeRange] = field(default_factory=dict)
    priorities: Mapping[str, int] = field(default_factory=lambda: dict(DEFAULT_PRIORITIES))
    minimum_occupancy: float | None = .60
    occupancy_overrides: Mapping[str, float | None] = field(default_factory=dict)
    enforce_raster_dpi: bool = False
    optimize_section_boundaries: bool = True
    boundary_step: float = .04
    boundary_min_step: float = .0025


class NativeEvaluator:
    def __init__(self, page: SyncPage) -> None:
        self.page = page
        self.description: dict[str, Any] | None = None

    def discover(self) -> dict[str, Any]:
        if self.description is not None:
            return self.description
        for name in ('poster_dom.js', 'poster_native_dom.js'):
            self.page.evaluate(Path(__file__).with_name(name).read_text(encoding='utf8'))
        self.description = self.page.evaluate('() => window.posterNativeOptimizer.discover()')
        return self.description

    def __call__(self, values: Values) -> PosterMeasurement:
        return PosterMeasurement.from_mapping(self.page.evaluate(
            'v => window.posterNativeOptimizer.evaluate(v)', dict(values)))

    def export_layout(self) -> dict[str, Any]:
        return self.page.evaluate('() => window.posterNativeOptimizer.exportLayout()')

    def build_problem(self, settings: NativeSettings) -> PosterProblem:
        d = self.discover()
        scale = d['scale']
        params: list[Parameter] = []
        for kind, limits in ((Kind.BODY_FONT, settings.body_font),
                             (Kind.TITLE_FONT, settings.title_font),
                             (Kind.AUTHOR_FONT, settings.author_font)):
            info = d['fonts'][kind.value]
            base = info['base']
            lo = max(75, ceil(100 * limits.minimum / base - 1e-9))
            hi = min(125, floor(100 * limits.maximum / base + 1e-9))
            if lo > hi:
                raise ValueError(f'{kind.value}: physical font bounds exceed native 75–125% range')
            preferred = min(hi, max(lo, 100 * limits.preferred / base))
            params.append(Parameter(kind.value, kind, min(hi, max(lo, info['percent'])), lo, hi,
                max(1, round(100*limits.step/base)), max(1, round(100*limits.min_step/base)), preferred, quantum=1))
        n = d['native']
        sizing = n['sizing']
        def boundary(name: str, kind: Kind, initial: float, lo: float, hi: float) -> None:
            if not lo <= initial <= hi:
                raise ValueError(f'{name}: existing sizing outside native bounds')
            if kind is Kind.SECTION_BOUNDARY and not settings.optimize_section_boundaries:
                return
            params.append(Parameter(name, kind, initial, lo, hi, settings.boundary_step, settings.boundary_min_step))
        for name in ['left'] + (['right'] if n['columns']==3 else []) + (['bottom'] if n['bottom'] else []):
            boundary('gutter/'+name, Kind.GUTTER, sizing[name], 0, .15)
        for split in n['splits']:
            # Do not write values outside the manual editor's 25–75% range.
            # A null override may legitimately leave a baseline outside this
            # range; preserve it and do not optimize that particular split.
            v = split['initial']
            if .25 <= v <= .75:
                boundary('split/'+split['id'], Kind.SECTION_BOUNDARY, v, .25, .75)
        for row in n['rows']:
            cumulative=0.
            for i, share in enumerate(row['shares'][:-1]):
                cumulative += share
                boundary(f"row/{row['id']}/{i}", Kind.SECTION_BOUNDARY, cumulative,
                         min(.001,cumulative), max(.999,cumulative))
        specs: dict[str,list[ImageSpec]] = {key:[] for key in d['sections']}
        for image in d['graphics']:
            key=image['id']
            if key not in settings.images:
                raise ValueError(f'Missing physical legibility limits for {key!r}')
            limits=settings.images[key]
            specs[image['section']].append(ImageSpec(key,limits.minimum,limits.preferred))
            if image['fixed']:
                continue
            lo=max(1,ceil(limits.minimum/scale-1e-9))
            hi=min(10000, floor(limits.maximum/scale+1e-9), floor(10000*image['ratio']))
            if settings.enforce_raster_dpi and image['type'] in {'png','jpg','jpeg','gif'}:
                if not d['safe_dpi'] or not image['natural_width'] or not image['natural_height']:
                    raise ValueError(f'Missing source resolution for {key}')
                dpi_width=min(image['natural_width'],image['natural_height']*image['ratio'])*96/d['safe_dpi']
                hi=min(hi,floor(dpi_width/scale))
            if lo>hi:
                raise ValueError(f'{key}: minimum legibility cannot fit configured maximum size/resolution')
            params.append(Parameter('image/'+key,Kind.IMAGE_SCALE,
                min(hi,max(lo,round(image['native_width']))),lo,hi,
                max(1,round(limits.step/scale)),max(1,round(limits.min_step/scale)), quantum=1))
        sections=tuple(SectionSpec(key,settings.priorities[key],tuple(specs[key]),
            settings.occupancy_overrides.get(key,settings.minimum_occupancy)) for key in d['sections'])
        return PosterProblem(tuple(params),sections,self)


def optimize_native_poster(page: SyncPage, settings: NativeSettings, *,
                           options: Options | None = None) -> dict[str, Any]:
    """Use current persisted layout as warm start; return only a feasible patch.

    One call per fresh immutable snapshot. Never persist or modify live editor.
    Caller must compare the authoritative revision and commit transactionally.
    """
    evaluator=NativeEvaluator(page)
    problem=evaluator.build_problem(settings)
    result=PosterOptimizer(options).optimize(problem)
    # Restore exact winning candidate; the final poll may not have been best.
    evaluator(result.values)
    return {'feasible':result.feasible,'score':result.score,
            'violations':dict(result.violations),'section_utilities':dict(result.section_utilities),
            'priority_weights':dict(result.priority_weights),'evaluations':result.evaluations,
            'termination':result.termination,
            'patch':evaluator.export_layout() if result.feasible else None}
