import unittest
from datetime import date

from app.commons.planet_events import course_graph, planet_course
from app.commons.planet_moon_events import night_start
from app.commons.planet_overview import planet_nights

PRAGUE = (50.08, 14.42)


class PlanetEventsTestCase(unittest.TestCase):
    def _dates(self, name, day, event_type):
        events = planet_course(name, day, *PRAGUE)['events']
        return [event['dt'].date() for event in events if event['type'] == event_type]

    def assertNear(self, actual, expected):
        self.assertLessEqual(abs((actual - expected).days), 1, f'{actual} != {expected}')

    def test_oppositions(self):
        self.assertNear(self._dates('jupiter', date(2026, 1, 1), 'opposition')[0], date(2026, 1, 10))
        self.assertNear(self._dates('mars', date(2026, 1, 1), 'opposition')[0], date(2027, 2, 19))
        self.assertNear(self._dates('saturn', date(2026, 1, 1), 'opposition')[0], date(2026, 10, 4))

    def test_conjunctions(self):
        self.assertNear(self._dates('jupiter', date(2026, 1, 1), 'conjunction')[0], date(2026, 7, 29))
        self.assertNear(self._dates('venus', date(2026, 1, 1), 'superior_conjunction')[0], date(2026, 1, 6))
        self.assertNear(self._dates('venus', date(2026, 1, 1), 'inferior_conjunction')[0], date(2026, 10, 24))
        self.assertEqual(self._dates('venus', date(2026, 1, 1), 'opposition'), [])

    def test_greatest_elongations_of_venus(self):
        self.assertNear(self._dates('venus', date(2026, 1, 1), 'evening_elongation')[0], date(2026, 8, 15))
        self.assertNear(self._dates('venus', date(2026, 1, 1), 'morning_elongation')[0], date(2027, 1, 3))

    def test_approach_of_venus_and_jupiter(self):
        events = [event for event in planet_course('venus', date(2026, 5, 1), *PRAGUE)['events'] if event.get('other') == 'jupiter']
        self.assertNear(events[0]['dt'].date(), date(2026, 6, 9))
        self.assertAlmostEqual(events[0]['separation'], 1.6, delta=0.2)

    def test_course(self):
        course = planet_course('mars', date(2026, 1, 1), *PRAGUE)['course']
        self.assertEqual(len(course['mag']), course['days'] + 1)
        # Brightest and largest around the opposition, invisible around the conjunction at the beginning
        self.assertAlmostEqual(course['mag'].index(min(course['mag'])), 414, delta=5)
        self.assertGreater(course['visible'][0][0], 30)
        self.assertIsNone(planet_course('pluto', date(2026, 1, 1), *PRAGUE)['course'])

    def test_rise_culmination_and_set(self):
        jupiter = planet_nights(*PRAGUE, night_start(date(2026, 1, 10), PRAGUE[1]))['planets']['jupiter']
        self.assertLess(jupiter['rise'], jupiter['culmination'])
        self.assertLess(jupiter['culmination'], jupiter['set'])
        self.assertAlmostEqual((jupiter['set'] - jupiter['rise']).total_seconds() / 3600, 16.1, delta=0.3)

    def test_course_graph(self):
        self.assertEqual(course_graph([1, 2], from_zero=True)['low'], 0)
        flat = course_graph([7.7, 7.8], is_inverted=True, min_span=1.0)
        self.assertGreater(flat['high'] - flat['low'], 1.0)


if __name__ == '__main__':
    unittest.main()
