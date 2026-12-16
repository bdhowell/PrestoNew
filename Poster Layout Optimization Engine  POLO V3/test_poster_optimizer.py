"""Executable synthetic tests for poster_optimizer.py: python -m unittest -v."""
import unittest

from poster_optimizer import (
    ImageSpec, Kind, Options, Parameter, PosterMeasurement, PosterOptimizer,
    PosterProblem, PosterSession, SectionMeasurement, SectionSpec,
)


class OptimizerTests(unittest.TestCase):
    def setUp(self):
        self.sections = (
            SectionSpec('results', 1, (ImageSpec('chart', 1.0, 2.0),)),
            SectionSpec('information', 2, (ImageSpec('photo', 1.0, 2.0),)),
        )
        self.parameters = (
            Parameter('chart', Kind.IMAGE_SCALE, 1.5, 1, 2, .25, .03125),
            Parameter('photo', Kind.IMAGE_SCALE, 1.5, 1, 2, .25, .03125),
        )

    def problem(self, capacity=3.0):
        def evaluate(v):
            return PosterMeasurement(
                sections={
                    'results': SectionMeasurement(.75, image_scales={'chart': v['chart']}),
                    'information': SectionMeasurement(.75, image_scales={'photo': v['photo']}),
                },
                violations={'space': max(0., (v['chart']+v['photo']-capacity)/capacity)},
            )
        return PosterProblem(self.parameters, self.sections, evaluate)

    def test_priority_and_coupling(self):
        # An increase of chart alone violates capacity, and a decrease of photo
        # alone loses utility. A paired move is necessary from the initial state.
        result = PosterOptimizer(Options(priority_base=4)).optimize(self.problem())
        self.assertTrue(result.feasible)
        self.assertGreater(result.values['chart'], 1.5)
        self.assertLess(result.values['photo'], 1.5)
        self.assertAlmostEqual(result.values['chart']+result.values['photo'], 3)
        self.assertAlmostEqual(result.values['chart'], 2)

    def test_no_coupling_stalls(self):
        result = PosterOptimizer(Options(priority_base=4, max_coupled_pairs=0)).optimize(self.problem())
        self.assertEqual(dict(result.values), {'chart': 1.5, 'photo': 1.5})

    def test_update_and_failure(self):
        published = []
        session = PosterSession(PosterOptimizer(Options(priority_base=4)), publish=lambda v: published.append(dict(v)))
        first = session.on_poster_updated(self.problem())
        second = session.on_poster_updated(self.problem(2.5))
        self.assertTrue(first.feasible and second.feasible)
        self.assertAlmostEqual(sum(second.values.values()), 2.5)
        self.assertEqual(len(published), 2)
        failed = session.on_poster_updated(self.problem(1.5))
        self.assertFalse(failed.feasible)
        self.assertIn('poster/adapter/space', failed.violations)
        self.assertEqual(len(published), 2)
        self.assertIs(session.last_feasible, second)

    def test_actual_rendered_scale_and_occupancy(self):
        p = PosterProblem((), self.sections, lambda _: PosterMeasurement(sections={
            'results': SectionMeasurement(.5, overflow_y=.1, image_scales={'chart': .8}),
            'information': SectionMeasurement(.75, image_scales={'photo': 1.5}),
        }))
        r = PosterOptimizer().optimize(p)
        self.assertFalse(r.feasible)
        self.assertEqual(set(r.violations), {'section/results/overflow_y', 'section/results/empty_space', 'section/results/chart/legibility'})

    def test_budget_and_initial_validation(self):
        r = PosterOptimizer(Options(max_evaluations=1)).optimize(self.problem())
        self.assertEqual(r.evaluations, 1)
        self.assertEqual(r.termination, 'evaluation_limit')
        self.assertTrue(r.feasible)
        with self.assertRaises(ValueError):
            PosterOptimizer().optimize(self.problem(), initial={'unknown': 1})

    def test_remeasures_on_update(self):
        calls = []
        def evaluate(v):
            calls.append(dict(v))
            return PosterMeasurement({'results': SectionMeasurement(.75)})
        p = PosterProblem((Parameter('font', Kind.BODY_FONT, 20, 20, 20, 1, .5),), (SectionSpec('results', 1),), evaluate)
        session = PosterSession()
        session.on_poster_updated(p)
        session.on_poster_updated(p)
        self.assertEqual(len(calls), 2)


if __name__ == '__main__':
    unittest.main()
