"""Priority-weighted, derivative-free optimization of a fixed poster configuration.

Python 3.10+. No third-party dependencies. Use a synchronous Playwright page (or
any other measurement engine) through PosterProblem.evaluate. Each evaluation
must apply the ENTIRE candidate, wait for layout, and return actual measurements.

The optimizer does not rewrite text, change pane topology, assign sections, or
change image placement. Those changes create a new PosterProblem and trigger
PosterSession.on_poster_updated(). All dimensions/scales use consistent units.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from itertools import combinations, product
from math import isfinite, log
from types import MappingProxyType
from typing import Any, Protocol


class Kind(str, Enum):
    GUTTER = "gutter"
    SECTION_BOUNDARY = "section_boundary"
    BODY_FONT = "body_font"
    TITLE_FONT = "title_font"
    AUTHOR_FONT = "author_font"
    IMAGE_SCALE = "image_scale"


@dataclass(frozen=True)
class Parameter:
    """A search coordinate. Steps are additive, in the parameter's own units.

    For gutters, a normalized split fraction is convenient. For fonts, use pt
    or CSS px consistently. For images, use a linear (not area) scale factor.
    Set lower == upper to lock a parameter. `preferred` is used for font utility.
    """
    name: str
    kind: Kind
    initial: float
    lower: float
    upper: float
    step: float
    min_step: float
    preferred: float | None = None
    quantum: float | None = None  # optional persisted value resolution

    def __post_init__(self) -> None:
        if not self.name:
            raise ValueError("Parameter name must not be empty")
        if not all(isfinite(v) for v in (self.initial, self.lower, self.upper,
                                          self.step, self.min_step)):
            raise ValueError(f"Non-finite parameter: {self.name}")
        if not self.lower <= self.initial <= self.upper:
            raise ValueError(f"Invalid bounds/initial value: {self.name}")
        if not 0 < self.min_step <= self.step:
            raise ValueError(f"Invalid step sizes: {self.name}")
        if self.kind in FONT_KINDS | {Kind.IMAGE_SCALE} and self.lower <= 0:
            raise ValueError(f"Font and image sizes must be positive: {self.name}")
        if self.quantum is not None and (not isfinite(self.quantum) or self.quantum <= 0):
            raise ValueError(f"Invalid quantization: {self.name}")
        if self.preferred is not None and not self.lower <= self.preferred <= self.upper:
            raise ValueError(f"Preferred value outside bounds: {self.name}")

    def clamp(self, value: float) -> float:
        if not isfinite(value):
            raise ValueError(f"Non-finite starting value: {self.name}")
        if self.quantum is not None:
            value = self.lower + round((value - self.lower) / self.quantum) * self.quantum
        return min(self.upper, max(self.lower, value))


FONT_KINDS = {Kind.BODY_FONT, Kind.TITLE_FONT, Kind.AUTHOR_FONT}
BOUNDARY_KINDS = {Kind.GUTTER, Kind.SECTION_BOUNDARY}


@dataclass(frozen=True)
class ImageSpec:
    id: str
    minimum_scale: float
    preferred_scale: float
    weight: float = 1.0

    def __post_init__(self) -> None:
        if not self.id or not all(isfinite(x) for x in (
            self.minimum_scale, self.preferred_scale, self.weight
        )) or not 0 < self.minimum_scale <= self.preferred_scale or self.weight <= 0:
            raise ValueError(f"Invalid image specification: {self.id}")


@dataclass(frozen=True)
class SectionSpec:
    id: str
    priority: int  # smaller = higher priority; must be unique in the poster
    images: tuple[ImageSpec, ...] = ()
    minimum_occupancy: float | None = 0.60  # None makes occupancy a soft objective
    preferred_occupancy: tuple[float, float] = (0.65, 0.85)

    def __post_init__(self) -> None:
        lo, hi = self.preferred_occupancy
        if not self.id or not 0 < lo <= hi <= 1:
            raise ValueError(f"Invalid section specification: {self.id}")
        if self.minimum_occupancy is not None and not 0 <= self.minimum_occupancy <= 1:
            raise ValueError(f"Invalid minimum occupancy: {self.id}")
        if len({im.id for im in self.images}) != len(self.images):
            raise ValueError(f"Duplicate image ID in {self.id}")


@dataclass(frozen=True)
class SectionMeasurement:
    """Actual rendered measurements, not desired CSS values.

    occupancy: fraction of usable section area occupied, between 0 and 1.
    overflow_x/y: positive overflow distance / available width or height.
    image_scales: actual rendered linear scales, keyed by ImageSpec.id.
    text_quality: quality of wrapping/line lengths/spacing in [0, 1]; None for
        image-only sections. Font-size utility is computed separately.
    composition_quality: optional composition score in [0, 1].
    violations: additional normalized, nonnegative hard-constraint residuals.
    """
    occupancy: float
    overflow_x: float = 0.0
    overflow_y: float = 0.0
    image_scales: Mapping[str, float] = field(default_factory=dict)
    text_quality: float | None = 1.0
    composition_quality: float = 1.0
    violations: Mapping[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class PosterMeasurement:
    """The adapter MUST report all applicable geometric/header violations.

    For example: pane overlap, uncovered body area, incorrect gutter width,
    invalid adjacency, clipped header, image aspect ratio error. Normalize
    residuals to dimensionless nonnegative values; 0 means satisfied.
    Constraints guaranteed by construction need not be reported.
    """
    sections: Mapping[str, SectionMeasurement]
    violations: Mapping[str, float] = field(default_factory=dict)
    header_quality: float = 1.0
    aesthetic_penalty: float = 0.0

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> PosterMeasurement:
        """Convert JSON-compatible DOM measurements into typed measurements."""
        return cls(
            sections={key: SectionMeasurement(**value)
                      for key, value in data["sections"].items()},
            violations=data.get("violations", {}),
            header_quality=data.get("header_quality", 1.0),
            aesthetic_penalty=data.get("aesthetic_penalty", 0.0),
        )


Values = Mapping[str, float]
Evaluator = Callable[[Values], PosterMeasurement]


@dataclass(frozen=True)
class PosterProblem:
    """One immutable configuration snapshot with its own evaluation function.

    Keep text, section assignment, placements and topology fixed throughout
    evaluate(). The evaluator may mutate a scratch DOM, but must be deterministic
    for a given vector. It must also measure infeasible candidates without
    silently clipping or dropping their content.
    """
    parameters: tuple[Parameter, ...]
    sections: tuple[SectionSpec, ...]
    evaluate: Evaluator

    def __post_init__(self) -> None:
        if not self.sections:
            raise ValueError("A poster must contain at least one section")
        if len({p.name for p in self.parameters}) != len(self.parameters):
            raise ValueError("Parameter names must be unique")
        if len({s.id for s in self.sections}) != len(self.sections):
            raise ValueError("Section IDs must be unique")
        if len({s.priority for s in self.sections}) != len(self.sections):
            raise ValueError("Section priorities must be unique")
        for kind in FONT_KINDS:
            if sum(p.kind == kind for p in self.parameters) > 1:
                raise ValueError(f"Only one global {kind.value} is supported")


@dataclass(frozen=True)
class Options:
    priority_base: float = 2.0
    text_weight: float = 0.30
    image_weight: float = 0.35
    density_weight: float = 0.20
    composition_weight: float = 0.15
    font_fraction: float = 0.70  # share of text utility due to global font size
    header_weight: float = 0.10
    aesthetic_weight: float = 0.05
    step_reduction: float = 0.5
    max_evaluations: int = 1000
    max_iterations: int = 250
    max_coupled_pairs: int | None = 24  # None tests all pairs; 0 disables pairs
    improvement_tolerance: float = 1e-8
    feasibility_tolerance: float = 1e-6

    def __post_init__(self) -> None:
        if not isfinite(self.priority_base) or self.priority_base < 1:
            raise ValueError("priority_base must be >= 1")
        weights = (self.text_weight, self.image_weight, self.density_weight,
                   self.composition_weight, self.header_weight, self.aesthetic_weight)
        if any(not isfinite(w) or w < 0 for w in weights):
            raise ValueError("Utility weights must be finite and nonnegative")
        # Guarantee a nonzero denominator even for an image-only section.
        if self.density_weight + self.composition_weight <= 0:
            raise ValueError("Density or composition must have positive weight")
        if not 0 <= self.font_fraction <= 1 or not 0 < self.step_reduction < 1:
            raise ValueError("Invalid font fraction or step reduction")
        if self.max_evaluations < 1 or self.max_iterations < 1:
            raise ValueError("Search budgets must be positive")
        if self.max_coupled_pairs is not None and self.max_coupled_pairs < 0:
            raise ValueError("max_coupled_pairs must be nonnegative or None")
        if any(not isfinite(t) or t < 0 for t in (
            self.improvement_tolerance, self.feasibility_tolerance
        )):
            raise ValueError("Tolerances must be finite and nonnegative")


@dataclass(frozen=True)
class OptimizationResult:
    values: Values
    feasible: bool
    score: float
    section_utilities: Mapping[str, float]
    priority_weights: Mapping[str, float]
    violations: Mapping[str, float]
    evaluations: int
    iterations: int
    termination: str  # step_limit, evaluation_limit, iteration_limit, fixed


@dataclass(frozen=True)
class _Trial:
    vector: tuple[float, ...]
    score: float
    section_utilities: Mapping[str, float]
    violations: Mapping[str, float]

    @property
    def feasible(self) -> bool:
        return not self.violations

    @property
    def violation_cost(self) -> float:
        return sum(self.violations.values())


def _unit(value: float, name: str) -> float:
    if not isfinite(value) or not 0 <= value <= 1:
        raise ValueError(f"{name} must be in [0, 1], got {value}")
    return value


def _nonnegative(value: float, name: str) -> float:
    if not isfinite(value) or value < 0:
        raise ValueError(f"{name} must be finite and nonnegative, got {value}")
    return value


def font_utility(size: float, minimum: float, preferred: float) -> float:
    """Linear improvement up to the preferred font size, then saturation."""
    if preferred == minimum:
        return float(size >= minimum)
    return max(0.0, min(1.0, (size - minimum) / (preferred - minimum)))


def image_utility(scale: float, minimum: float, preferred: float) -> float:
    """Diminishing returns above minimum legibility; saturation at preferred."""
    if scale < minimum:
        return 0.0
    if preferred == minimum:
        return 1.0
    return min(1.0, (log(scale) - log(minimum)) / (log(preferred) - log(minimum)))


def density_utility(occupancy: float, low: float, high: float) -> float:
    """Reward a range of useful whitespace rather than maximum packing."""
    if occupancy < low:
        return occupancy / low
    if occupancy <= high:
        return 1.0
    # Full occupancy retains half credit: it may be necessary but looks dense.
    return 1.0 - 0.5 * (occupancy - high) / (1.0 - high)


def priority_weights(sections: Sequence[SectionSpec], base: float) -> dict[str, float]:
    ordered = sorted(sections, key=lambda s: s.priority)
    raw = {s.id: base ** (-rank) for rank, s in enumerate(ordered)}
    total = sum(raw.values())
    return {key: value / total for key, value in raw.items()}


def _score(problem: PosterProblem, options: Options, vector: tuple[float, ...],
           measurement: PosterMeasurement, weights: Mapping[str, float]) -> _Trial:
    violations: dict[str, float] = {}
    utilities: dict[str, float] = {}

    def violation(name: str, amount: float) -> None:
        _nonnegative(amount, name)
        if amount > options.feasibility_tolerance:
            violations[name] = amount

    def external_violations(prefix: str, residuals: Mapping[str, float]) -> None:
        for name, amount in residuals.items():
            violation(f"{prefix}/adapter/{name}", amount)

    if set(measurement.sections) != {s.id for s in problem.sections}:
        raise ValueError("Measurement must contain exactly the configured sections")
    external_violations("poster", measurement.violations)
    fonts = {
        p.kind: font_utility(v, p.lower, p.upper if p.preferred is None else p.preferred)
        for p, v in zip(problem.parameters, vector)
        if p.kind in FONT_KINDS
    }
    for section in problem.sections:
        m = measurement.sections[section.id]
        prefix = f"section/{section.id}"
        occupancy = _unit(m.occupancy, f"{prefix}/occupancy")
        violation(f"{prefix}/overflow_x", m.overflow_x)
        violation(f"{prefix}/overflow_y", m.overflow_y)
        if section.minimum_occupancy is not None:
            violation(f"{prefix}/empty_space", max(0.0, section.minimum_occupancy - occupancy))
        external_violations(prefix, m.violations)
        if set(m.image_scales) != {im.id for im in section.images}:
            raise ValueError(f"Measurement image IDs do not match section {section.id}")
        terms = [
            (options.density_weight, density_utility(occupancy, *section.preferred_occupancy)),
            (options.composition_weight, _unit(m.composition_quality, f"{prefix}/composition")),
        ]
        if m.text_quality is not None:
            text = _unit(m.text_quality, f"{prefix}/text_quality")
            if Kind.BODY_FONT in fonts:
                text = options.font_fraction * fonts[Kind.BODY_FONT] + (1-options.font_fraction)*text
            terms.append((options.text_weight, text))
        if section.images:
            image_sum = 0.0
            for image in section.images:
                scale = _nonnegative(m.image_scales[image.id], f"{prefix}/{image.id}/scale")
                violation(f"{prefix}/{image.id}/legibility",
                          max(0.0, 1.0 - scale / image.minimum_scale))
                image_sum += image.weight * image_utility(scale, image.minimum_scale,
                                                           image.preferred_scale)
            terms.append((options.image_weight, image_sum / sum(im.weight for im in section.images)))
        utilities[section.id] = sum(w*u for w, u in terms) / sum(w for w, _ in terms)
    header = _unit(measurement.header_quality, "header_quality")
    header_fonts = [fonts[k] for k in (Kind.TITLE_FONT, Kind.AUTHOR_FONT) if k in fonts]
    if header_fonts:
        header = options.font_fraction * sum(header_fonts)/len(header_fonts) + (1-options.font_fraction)*header
    aesthetic = _unit(measurement.aesthetic_penalty, "aesthetic_penalty")
    score = sum(weights[key]*u for key, u in utilities.items())
    score += options.header_weight*header - options.aesthetic_weight*aesthetic
    return _Trial(vector, score, MappingProxyType(utilities), MappingProxyType(violations))


def _better(candidate: _Trial, incumbent: _Trial, tol: float) -> bool:
    """Feasibility dominates utility; never leave a feasible solution."""
    if candidate.feasible != incumbent.feasible:
        return candidate.feasible
    if not candidate.feasible:
        # Restore feasibility before optimizing presentation quality.
        return candidate.violation_cost < incumbent.violation_cost - tol
    return candidate.score > incumbent.score + tol


def _pair_order(a: Parameter, b: Parameter) -> int:
    """Prefer common compensating moves when the pair budget is limited."""
    if ((a.kind in BOUNDARY_KINDS and b.kind in FONT_KINDS | {Kind.IMAGE_SCALE})
            or (b.kind in BOUNDARY_KINDS and a.kind in FONT_KINDS | {Kind.IMAGE_SCALE})):
        return 0
    if a.kind in FONT_KINDS and b.kind in FONT_KINDS:
        return 1
    if Kind.IMAGE_SCALE in (a.kind, b.kind):
        return 2
    return 3


class PosterOptimizer:
    """Adaptive coordinate/pattern search with bounded two-coordinate polling."""

    def __init__(self, options: Options | None = None) -> None:
        self.options = options or Options()

    def optimize(self, problem: PosterProblem, *, initial: Values | None = None) -> OptimizationResult:
        o = self.options
        params = problem.parameters
        weights = priority_weights(problem.sections, o.priority_base)
        defaults = tuple(p.clamp(p.initial) for p in params)
        supplied = initial or {}
        unknown = set(supplied) - {p.name for p in params}
        if unknown:
            raise ValueError(f"Unknown initial parameters: {sorted(unknown)}")
        start = tuple(p.clamp(supplied.get(p.name, p.initial)) for p in params)
        cache: dict[tuple[float, ...], _Trial] = {}
        iterations = 0

        def assess(vector: tuple[float, ...]) -> _Trial | None:
            if vector in cache:
                return cache[vector]
            if len(cache) >= o.max_evaluations:
                return None
            values = MappingProxyType({p.name: v for p, v in zip(params, vector)})
            measured = problem.evaluate(values)
            trial = _score(problem, o, vector, measured, weights)
            cache[vector] = trial
            return trial

        def move(vector: tuple[float, ...], changes: Sequence[tuple[int, float]]) -> tuple[float, ...]:
            result = list(vector)
            for i, delta in changes:
                result[i] = params[i].clamp(vector[i] + delta)
            return tuple(result)

        initial_trial = assess(start)
        assert initial_trial is not None  # the budget permits at least one evaluation
        best: _Trial = initial_trial
        if not best.feasible:
            # A previous layout may become infeasible after text edits. Try
            # configuration defaults and a smaller-content seed before polling.
            conservative = tuple(p.lower if p.kind in FONT_KINDS | {Kind.IMAGE_SCALE} else v
                                 for p, v in zip(params, start))
            for seed in (defaults, conservative):
                trial = assess(seed)
                if trial is not None and _better(trial, best, o.improvement_tolerance):
                    best = trial

        active = [i for i, p in enumerate(params) if p.lower < p.upper]
        steps = {i: min(params[i].step, params[i].upper-params[i].lower) for i in active}
        floors = {i: min(params[i].min_step, params[i].upper-params[i].lower) for i in active}
        pairs = sorted(combinations(active, 2), key=lambda ij: (_pair_order(params[ij[0]], params[ij[1]]), ij))
        termination = "fixed" if not active else "step_limit"

        while active:
            if len(cache) >= o.max_evaluations:
                termination = "evaluation_limit"
                break
            if iterations >= o.max_iterations:
                termination = "iteration_limit"
                break
            iterations += 1
            next_best = best
            exhausted = False

            def poll(candidates: Any, current: _Trial = best) -> None:
                nonlocal next_best, exhausted
                for candidate in candidates:
                    if candidate == current.vector:
                        continue
                    trial = assess(candidate)
                    if trial is None:
                        exhausted = True
                        return
                    if _better(trial, next_best, o.improvement_tolerance):
                        next_best = trial

            # Compare the net priority-weighted benefit of all single changes,
            # including their consequences for other sections and the header.
            poll(move(best.vector, [(i, sign*steps[i])])
                 for i in active for sign in (-1, 1))

            # A paired move can preserve feasibility when either move alone
            # would cause overflow or an inferior layout. Test at local stalls.
            if next_best is best and not exhausted and pairs and o.max_coupled_pairs != 0:
                # First poll the most relevant pairs; the cap is a runtime tradeoff.
                selected = pairs if o.max_coupled_pairs is None else pairs[:o.max_coupled_pairs]
                poll(move(best.vector, [(i, si*steps[i]), (j, sj*steps[j])])
                     for i, j in selected for si, sj in product((-1, 1), repeat=2))

            improved = next_best is not best
            best = next_best
            if exhausted:
                termination = "evaluation_limit"
                break
            if improved:
                continue  # keep the current mesh while progress is possible
            if all(steps[i] <= floors[i] for i in active):
                termination = "step_limit"
                break
            steps = {i: max(floors[i], steps[i]*o.step_reduction) for i in active}

        return OptimizationResult(
            values=MappingProxyType({p.name: v for p, v in zip(params, best.vector)}),
            feasible=best.feasible, score=best.score,
            section_utilities=best.section_utilities, priority_weights=MappingProxyType(weights),
            violations=best.violations, evaluations=len(cache), iterations=iterations,
            termination=termination,
        )


class PosterSession:
    """Call on_poster_updated once per external, committed poster update.

    The latest feasible solution is the warm start. The optional publish callback
    applies only a feasible result to the live poster. An update caused by publishing
    is not an external edit and must not trigger this method again. Calls must be
    serialized on the poster's owning thread (especially for sync Playwright).
    """

    def __init__(self, optimizer: PosterOptimizer | None = None, *,
                 publish: Callable[[Values], None] | None = None) -> None:
        self.optimizer = optimizer or PosterOptimizer()
        self.publish = publish
        self.last_result: OptimizationResult | None = None
        self.last_feasible: OptimizationResult | None = None
        self._warm: dict[str, tuple[Kind, float]] = {}
        self.is_optimizing = False

    def on_poster_updated(self, problem: PosterProblem, *,
                          overrides: Values | None = None) -> OptimizationResult:
        """Optimize a fresh snapshot; overrides take precedence over warm values.

        New coordinates start at their defaults; removed coordinates are ignored.
        Use stable parameter names for the same semantic gutter/font/image across
        snapshots. Use a new name if the meaning or units of a coordinate change.
        No evaluation cache survives an edit, even if the numerical vector matches.
        """
        if self.is_optimizing:
            raise RuntimeError("Reentrant optimization: ignore optimizer-generated updates")
        initial = {p.name: self._warm[p.name][1] for p in problem.parameters
                   if p.name in self._warm and self._warm[p.name][0] == p.kind}
        initial.update(overrides or {})
        self.is_optimizing = True
        try:
            result = self.optimizer.optimize(problem, initial=initial)
            if result.feasible:
                if self.publish is not None:
                    self.publish(result.values)
                self.last_feasible = result
                self._warm = {p.name: (p.kind, result.values[p.name]) for p in problem.parameters}
            self.last_result = result
            return result
        finally:
            self.is_optimizing = False


class SyncPage(Protocol):
    def evaluate(self, expression: str, arg: Any = None) -> Any: ...


class PlaywrightEvaluator:
    """Optional adapter for a persistent, dedicated synchronous Playwright page.

    Define window.applyPosterParameters(values) and window.measurePoster() in the
    application's preview page. They can be synchronous or return Promises.
    measurePoster() returns the JSON structure accepted by from_mapping(). It must
    await any further application-specific asynchronous rendering (charts, images,
    MathJax, etc.) before measuring. Disable animations and transitions on preview.
    """
    SCRIPT = """async (values) => {
        await window.applyPosterParameters(values);
        await document.fonts.ready;
        return await window.measurePoster();
    }"""

    def __init__(self, page: SyncPage, expression: str | None = None) -> None:
        self.page = page
        self.expression = expression or self.SCRIPT

    def __call__(self, values: Values) -> PosterMeasurement:
        data = self.page.evaluate(self.expression, dict(values))
        return PosterMeasurement.from_mapping(data)
