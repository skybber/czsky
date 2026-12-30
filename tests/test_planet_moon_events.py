import os
import unittest
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from app import create_app
from app.commons import planet_moon_events as pme

HAS_EPHEMERIDES = all(os.path.exists(name)
                     for name in ('de421.bsp', 'jup365.bsp', 'sat441.bsp', 'ura111.bsp', 'nep097.bsp'))

START = datetime(2027, 1, 6, tzinfo=timezone.utc)

# Predictions of the program Guide, https://www.projectpluto.com/jevent.htm (UT). Its Ganymede is about
# 2 minutes off the JPL ephemeris used here, therefore the tolerance.
PREDICTED = [
    ('Io', 'eclipse', 'start', '2027-01-06 13:15'),
    ('Io', 'occultation', 'end', '2027-01-06 16:21'),
    ('Io', 'shadow', 'start', '2027-01-07 10:29'),
    ('Io', 'transit', 'start', '2027-01-07 11:16'),
    ('Io', 'shadow', 'end', '2027-01-07 12:46'),
    ('Io', 'transit', 'end', '2027-01-07 13:32'),
    ('Europa', 'shadow', 'start', '2027-01-09 05:56'),
    ('Europa', 'transit', 'end', '2027-01-09 10:21'),
    ('Ganymede', 'shadow', 'start', '2027-01-07 13:05'),
    ('Ganymede', 'transit', 'end', '2027-01-07 19:51'),
    ('Callisto', 'shadow', 'start', '2027-01-13 19:14'),
    ('Callisto', 'shadow', 'end', '2027-01-14 00:03'),
    ('Callisto', 'transit', 'start', '2027-01-14 01:28'),
    ('Callisto', 'transit', 'end', '2027-01-14 06:04'),
]


@unittest.skipUnless(HAS_EPHEMERIDES, 'needs local ephemerides')
class PlanetMoonEventsTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = pme.compute_moon_events('jupiter', START, 14, 50.0, 15.0)

    def test_events_match_published_predictions(self):
        for moon, event_type, edge, expected in PREDICTED:
            with self.subTest(moon=moon, type=event_type, edge=edge):
                expected_dt = datetime.strptime(expected, '%Y-%m-%d %H:%M').replace(tzinfo=timezone.utc)
                differences = [abs(pme.event_datetime(self.data, event[edge]) - expected_dt)
                               for event in self.data['events']
                               if self.data['moons'][event['moon']]['name'] == moon and event['type'] == event_type
                               and event[edge] is not None]
                self.assertLessEqual(min(differences), timedelta(minutes=3))

    def test_separation_matches_horizons(self):
        # JPL Horizons, Ganymede from the centre of Jupiter 2027-01-07 16:16 UT: 21.8424 arcsec
        geometry = pme._Geometry('jupiter')
        tt = np.array([geometry.ts.utc(2027, 1, 7, 16, 16).tt])
        t_retarded, to_earth, _ = geometry.observers(tt)
        moon = geometry.moon('Ganymede', t_retarded)
        x, y = geometry.project(moon, to_earth)
        separation = np.degrees(np.hypot(x, y) / pme._norm(to_earth - moon)) * 3600
        self.assertAlmostEqual(float(separation[0]), 21.8424, delta=0.005)

    def test_orbits_are_oriented_with_west_positive(self):
        ts, eph = pme.get_timescale(), pme._get_ephemeris(pme.JUP365_BSP)
        earth = eph['earth'].at(ts.from_datetime(START))
        planet_ra = earth.observe(eph['jupiter']).radec()[0].radians
        for moon in self.data['moons']:
            moon_ra = earth.observe(eph[moon['name'].lower()]).radec()[0].radians
            self.assertEqual(moon['x'][0] > 0, moon_ra < planet_ra, moon['name'])

    def test_shadow_track_crosses_the_disk_westwards(self):
        shadows = [event for event in self.data['events'] if event['type'] == 'shadow']
        self.assertTrue(shadows)
        for event in shadows:
            track_x, track_y = event['track']
            self.assertLess(track_x[0], track_x[-1])
            self.assertTrue(all(x * x + y * y <= 1.001 for x, y in zip(track_x, track_y)))

    def test_rotation_can_be_interpolated(self):
        middle = START + timedelta(days=7)
        geometry = pme._Geometry('jupiter')
        _, to_earth, _ = geometry.observers(np.array([geometry.ts.from_datetime(middle).tt]))
        x, y, z = -to_earth[:, 0] / pme._norm(to_earth)[0]
        distance_km = pme._norm(to_earth)[0] * geometry.system.equatorial_radius_km
        meridian = pme.get_planet_texture_orientation('jupiter', middle, np.arctan2(y, x), np.arcsin(z), distance_km)[0]
        expected = meridian - pme.get_jupiter_grs_offset_rad(middle)
        difference = (sum(self.data['rotation']) / 2 - expected + np.pi) % (2 * np.pi) - np.pi
        self.assertLess(abs(difference), np.radians(1))
        # One rotation takes about 9.93 hours
        turns = (self.data['rotation'][1] - self.data['rotation'][0]) / (2 * np.pi)
        self.assertAlmostEqual(14 * 24 / turns, 9.93, delta=0.01)

    def test_event_in_progress_has_open_end(self):
        start = datetime(2027, 1, 7, 12, tzinfo=timezone.utc)  # Io and its shadow on the disk
        data = pme.compute_moon_events('jupiter', start, 1, 50.0, 15.0)
        open_types = {event['type'] for event in data['events'] if event['moon'] == 0 and event['start'] is None}
        self.assertEqual(open_types, {'transit', 'shadow'})

    def test_visible_events_happen_at_night(self):
        def is_in_night(minutes):
            return any(start - 2 <= minutes <= end + 2 for start, end in self.data['nights'])

        visible = [event for event in self.data['events'] if event['visible']]
        self.assertTrue(0 < len(visible) < len(self.data['events']))
        for event in visible:
            self.assertTrue(is_in_night(event['view']))

    def test_ephemerides_cover_the_allowed_dates(self):
        from app.main.solarsystem.planet_moon_view import MOON_EVENT_MAX_DATE, MOON_EVENT_MIN_DATE
        for planet_name in pme.MOON_SYSTEMS:
            for day in (MOON_EVENT_MIN_DATE, MOON_EVENT_MAX_DATE):
                with self.subTest(planet=planet_name, day=day):
                    data = pme.compute_moon_events(planet_name, pme.night_start(day, 15.0), 30, 50.0, 15.0)
                    for moon in data['moons']:
                        self.assertTrue(np.isfinite(moon['x'] + moon['y']).all())


class NightTestCase(unittest.TestCase):
    def test_night_belongs_to_the_evening_date(self):
        for hour, expected in ((10, date(2027, 1, 5)), (12, date(2027, 1, 6))):
            self.assertEqual(pme.current_night(datetime(2027, 1, 6, hour, tzinfo=timezone.utc), 15.0), expected)
        self.assertEqual(pme.night_start(date(2027, 1, 6), 15.0), datetime(2027, 1, 6, 11, tzinfo=timezone.utc))


@unittest.skipUnless(HAS_EPHEMERIDES, 'needs local ephemerides')
class PlanetMoonsViewTestCase(unittest.TestCase):
    def setUp(self):
        self.client = create_app('testing').test_client()
        patcher = patch('app.main.solarsystem.planet_moon_view.Planet.get_by_iau_code',
                        side_effect=lambda code: SimpleNamespace(iau_code=code, get_localized_name=code.capitalize))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_pages(self):
        for query, has_table in (('', True), ('?planet=saturn&days=30&date=2027-01-06', False),
                                 ('?planet=uranus', False), ('?planet=neptune', False),
                                 ('?planet=x&days=1000&date=bad', True), ('?date=1500-01-01&days=1', True),
                                 ('?embed=panel', True)):
            with self.subTest(query=query):
                response = self.client.get('/planet-moons' + query)
                self.assertEqual(response.status_code, 200)
                self.assertEqual('id="pm-table"' in response.get_data(as_text=True), has_table)

    def test_map_link_leaves_the_panel(self):
        html = self.client.get('/planet-moons?embed=panel&date=2027-01-06').get_data(as_text=True)
        self.assertIn('href="/?panel=%2Fplanet%2Fjupiter%2Fcatalogue-data&amp;ra=', html)


if __name__ == '__main__':
    unittest.main()
