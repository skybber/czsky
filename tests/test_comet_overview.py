import unittest
from datetime import datetime, timedelta, timezone

import pandas as pd

from app.commons.comet_overview import describe_comet, get_prediction_shift
from app.commons.light_curve_utils import comet_light_curve

NOW = datetime(2026, 9, 1, tzinfo=timezone.utc)
COMET = pd.Series({
    'designation': 'Test comet', 'perihelion_year': 2026, 'perihelion_month': 9, 'perihelion_day': 20.125,
    'perihelion_distance_au': 0.8, 'eccentricity': 1.0, 'inclination_degrees': 45.0,
    'longitude_of_ascending_node_degrees': 120.0, 'argument_of_perihelion_degrees': 70.0,
    'magnitude_g': 8.0, 'magnitude_k': 4.0,
})


def _observations(*items):
    """Tuples of days before NOW, difference from the prediction and the observer."""
    dates = [NOW - timedelta(days=days) for days, _, _ in items]
    predicted = comet_light_curve(COMET, [*dates, NOW])
    return [(dt, float(mag) + difference, observer + ', 0.2-m Refractor')
            for dt, mag, (_, difference, observer) in zip(dates, predicted, items)]


class PredictionShiftTestCase(unittest.TestCase):
    def test_brightening_of_comet_does_not_change_the_shift(self):
        shift = get_prediction_shift(COMET, _observations((29, -2, 'A'), (15, -2, 'B'), (1, -2, 'C')), NOW)
        self.assertAlmostEqual(shift['mag'], -2.0, places=3)
        self.assertEqual((shift['observations'], shift['observers']), (3, 3))

    def test_outlier_and_diligent_observer_do_not_decide(self):
        diligent = [(day, 3, 'Diligent') for day in range(1, 20)]
        shift = get_prediction_shift(COMET, _observations(*diligent, (2, -1, 'B'), (3, -1.2, 'C'), (4, -9, 'D')), NOW)
        self.assertAlmostEqual(shift['mag'], -1.1, places=3)

    def test_not_enough_observations(self):
        for items in ([], [(1, 0, 'A'), (2, 0, 'B')], [(1, 0, 'A'), (2, 0, 'A'), (3, 0, 'A')],
                      [(31, 0, 'A'), (32, 0, 'B'), (1, 0, 'C')], [(-1, 0, 'A'), (-2, 0, 'B'), (-3, 0, 'C')]):
            with self.subTest(items=items):
                self.assertIsNone(get_prediction_shift(COMET, _observations(*items), NOW))


class CometOverviewTestCase(unittest.TestCase):
    def test_describe(self):
        observations = _observations((3, 1, 'A'), (2, 1, 'B'), (1, 1, 'C'))
        data = describe_comet(COMET, observations, NOW, 365, 50.08, 14.42)
        self.assertEqual(len(data['course']['mag']), 731)
        self.assertEqual(data['course']['shifted_from'], 335)
        self.assertEqual(len(data['course']['shifted']), 121)
        self.assertEqual(data['graph']['points_path'].count('M'), 3)
        events = {event['type']: event for event in data['events']}
        self.assertEqual(events['perihelion']['dt'].date().isoformat(), '2026-09-20')
        self.assertGreater(data['item']['motion']['arcmin_per_hour'], 0)


if __name__ == '__main__':
    unittest.main()
