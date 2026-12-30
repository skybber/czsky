import math
import unittest
from datetime import date, datetime, timezone

from app.commons.planet_moon_events import MAX_SUN_ALT_DEG, night_start
from app.commons.planet_overview import (
    altitude_path, bright_limb_angle, compass_point, describe_appearance, planet_nights, shadow_path, sky_stops,
)
from app.commons.solar_system_chart_utils import get_solsys_bodies

PRAGUE = (50.08, 14.42)


class PlanetOverviewTestCase(unittest.TestCase):
    def _night(self, lat, lon, day):
        return planet_nights(lat, lon, night_start(day, lon))

    def test_jupiter_at_opposition_is_observable_all_night(self):
        window = self._night(*PRAGUE, date(2026, 1, 10))['planets']['jupiter']['window']
        self.assertGreater((window['to'] - window['from']).total_seconds(), 12 * 3600)
        self.assertEqual(window['best_direction'], 'S')
        self.assertAlmostEqual(window['best_alt'], 62, delta=1)

    def test_planet_at_conjunction_is_not_observable(self):
        # Mars was in conjunction with the Sun on 2026-01-09.
        self.assertIsNone(self._night(*PRAGUE, date(2026, 1, 9))['planets']['mars']['window'])

    def test_polar_day_and_night(self):
        summer = self._night(78.2, 15.6, date(2026, 6, 21))
        self.assertTrue(all(planet['window'] is None for planet in summer['planets'].values()))
        self.assertGreater(min(summer['sun_altitudes']), MAX_SUN_ALT_DEG)
        winter = self._night(78.2, 15.6, date(2026, 12, 21))
        self.assertEqual((winter['to'] - winter['from']).total_seconds(), 24 * 3600)

    def test_appearance(self):
        bodies = {b.solar_system_body.name.lower(): b for b in get_solsys_bodies(datetime(2026, 1, 10, tzinfo=timezone.utc))}
        jupiter = describe_appearance(bodies['jupiter'], bodies['sun'])
        self.assertAlmostEqual(jupiter['diameter'], 46, delta=2)
        self.assertGreater(jupiter['illuminated'], 0.99)
        self.assertGreater(jupiter['elongation'], 175)
        self.assertIsNone(jupiter['ring'])
        self.assertIsNotNone(describe_appearance(bodies['saturn'], bodies['sun'])['ring'])

    def test_bright_limb_points_to_the_sun(self):
        self.assertAlmostEqual(bright_limb_angle(1.0, 0.0, 1.5, 0.0), math.pi / 2)  # the Sun to the east
        self.assertAlmostEqual(bright_limb_angle(1.0, 0.0, 1.0, 0.5), 0.0)

    def test_shadow_covers_less_of_a_gibbous_disk(self):
        self.assertIn('0 0 1 -10.00 0Z', shadow_path(10, math.radians(40)))
        self.assertIn('0 0 0 -10.00 0Z', shadow_path(10, math.radians(140)))

    def test_drawing_helpers(self):
        self.assertEqual([compass_point(a) for a in (0, 44, 181, 359)], ['N', 'NE', 'S', 'N'])
        self.assertEqual(altitude_path([-10, 90], 100, 60), 'M0 60L0.0 60.0L100.0 0.0L100 60Z')
        self.assertEqual(sky_stops([10, -9, -30], max_stops=2), [(0.0, 0.0), (50.0, 0.5), (100.0, 1.0)])


if __name__ == '__main__':
    unittest.main()
