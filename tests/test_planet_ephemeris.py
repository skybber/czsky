import unittest
from datetime import datetime

from app.commons.solar_system_chart_utils import get_mpc_planet_position
from app.models import BODY_KEY_DICT, Planet


class PlanetEphemerisTestCase(unittest.TestCase):
    def test_position_of_planet_not_loaded_by_get_all(self):
        """Planets reached through a relationship bypass Planet.get_all()."""
        for iau_code in BODY_KEY_DICT:
            with self.subTest(planet=iau_code):
                ra, dec = get_mpc_planet_position(Planet(iau_code=iau_code), datetime(2026, 1, 1))
                self.assertTrue(0 <= ra.hours < 24)
                self.assertTrue(-90 <= dec.degrees <= 90)


if __name__ == '__main__':
    unittest.main()
