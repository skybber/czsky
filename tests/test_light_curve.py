import json
import math
import re
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import numpy as np
import pandas as pd

from app import create_app, db
from app.commons import comet_utils
from app.commons.comet_utils import evaluate_comet_magnitude
from app.commons.light_curve_utils import (
    DEFAULT_LIGHT_CURVE_RANGE,
    LIGHT_CURVE_RANGES,
    comet_magnitude,
    create_light_curve_svg,
    hg_magnitude,
    light_curve_dates,
    parse_light_curve_range,
)
from app.commons.minor_planet_utils import _get_apparent_magnitude_hg
from app.models import Comet, CometObservation, MinorPlanet, Role, User
from config import TestingConfig


class LightCurveMathTestCase(unittest.TestCase):
    def test_hg_magnitude_matches_scalar_implementation(self):
        for r, delta, earth_sun in ((2.5, 1.6, 1.0), (1.2, 0.3, 0.99), (3.1, 3.8, 1.01)):
            cos_phase = (r ** 2 + delta ** 2 - earth_sun ** 2) / (2 * r * delta)
            phase = math.degrees(math.acos(cos_phase))
            expected = _get_apparent_magnitude_hg(5.2, 0.32, delta, r, earth_sun)
            actual = hg_magnitude(5.2, 0.32, np.array([r]), np.array([delta]), np.array([phase]))[0]
            self.assertAlmostEqual(expected, actual, places=6)

    def test_hg_magnitude_uses_default_slope_when_missing(self):
        args = (np.array([2.0]), np.array([1.0]), np.array([10.0]))
        self.assertEqual(hg_magnitude(7.0, None, *args)[0], hg_magnitude(7.0, 0.15, *args)[0])

    def test_comet_magnitude_matches_scalar_implementation(self):
        comet = Comet(magnitude_g=8.5, magnitude_k=4.0)
        expected = evaluate_comet_magnitude(comet, 1.3, 0.9)
        self.assertAlmostEqual(expected, comet_magnitude(8.5, 4.0, np.array([0.9]), np.array([1.3]))[0])

    def test_parse_light_curve_range(self):
        self.assertEqual(365, parse_light_curve_range('365'))
        self.assertEqual(DEFAULT_LIGHT_CURVE_RANGE, parse_light_curve_range('17'))
        self.assertEqual(DEFAULT_LIGHT_CURVE_RANGE, parse_light_curve_range(None))
        self.assertEqual(DEFAULT_LIGHT_CURVE_RANGE, parse_light_curve_range('abc'))

    def test_light_curve_dates_cover_symmetric_range(self):
        center = datetime(2026, 1, 1, tzinfo=timezone.utc)
        dates = light_curve_dates(center, 90)
        self.assertEqual(center - timedelta(days=90), dates[0])
        self.assertEqual(center + timedelta(days=90), dates[-1])

    def test_svg_skips_non_finite_magnitudes(self):
        dates = light_curve_dates(datetime(2026, 1, 1, tzinfo=timezone.utc), 90)
        mags = np.linspace(10, 12, len(dates))
        mags[:10] = np.nan
        svg = create_light_curve_svg(dates, mags, cursor_dt=dates[50], observations=[(dates[60], 11.0)],
                                     observations_label='COBS')
        self.assertTrue(svg.lstrip().startswith('<?xml'))


class LightCurveViewsTestCase(unittest.TestCase):
    def setUp(self):
        with patch.multiple(TestingConfig, SQLALCHEMY_DATABASE_URI='sqlite://',
                            SQLALCHEMY_BINDS={'sqm_sql': 'sqlite://'}):
            self.app = create_app('testing', default_locale='en')
        self.context = self.app.app_context()
        self.context.push()
        db.create_all()
        Role.insert_roles()
        self.client = self.app.test_client()

    def tearDown(self):
        comet_utils._get_comet_cached.cache_clear()
        db.session.remove()
        db.drop_all()
        for engine in db.engines.values():
            engine.dispose()
        self.context.pop()

    def _create_comet(self, **overrides):
        values = dict(comet_id='manual-light-curve', designation='Light curve comet', is_manual=True,
                      perihelion_year=2026, perihelion_month=9, perihelion_day=20.125, perihelion_distance_au=0.8,
                      eccentricity=1.0, inclination_degrees=45.0, longitude_of_ascending_node_degrees=120.0,
                      argument_of_perihelion_degrees=70.0, magnitude_g=8.0, magnitude_k=4.0)
        values.update(overrides)
        comet = Comet(**values)
        db.session.add(comet)
        db.session.commit()
        return comet

    def test_comet_overview(self):
        comet = self._create_comet(real_mag=9.04, real_coma_diameter=3.21)
        for day, observer in ((1, 'A. First'), (5, 'A. First'), (9, 'B. Second')):
            db.session.add(CometObservation(comet_id=comet.id, date=datetime(2026, 9, day), mag=9.0, notes=observer + ', 0.2-m'))
        db.session.commit()

        response = self.client.get('/comet/{}/cobs-observations?range=90&dt=2026-09-10T00:00:00Z'.format(comet.comet_id))
        self.assertEqual(200, response.status_code)
        html = response.get_data(as_text=True)
        data = json.loads(re.search(r'id="po-course-data">(.*?)</script>', html, re.S).group(1))
        self.assertEqual(181, len(data['mag']))
        self.assertEqual(60, data['shifted_from'])
        self.assertEqual(121, len(data['shifted']))
        self.assertIn('Perihelion, 0.80 au', html)
        self.assertIn('A. First', html)
        self.assertIn('9.0 mag</span>', html)
        self.assertNotIn('switch_observed_comet"', html)
        self.assertIn('coma 3.2′', html)

    def test_comet_overview_without_magnitudes_and_elements(self):
        self._create_comet(comet_id='manual-no-mag', magnitude_g=None, magnitude_k=None)
        self._create_comet(comet_id='manual-no-orbit', eccentricity=None)
        for comet_id in ('manual-no-mag', 'manual-no-orbit'):
            response = self.client.get('/comet/{}/cobs-observations'.format(comet_id))
            self.assertEqual(200, response.status_code)
            self.assertNotIn(b'po-course-data', response.data)

    def test_old_comet_tabs_lead_to_overview(self):
        comet = self._create_comet()
        for url in ('light-curve?range=365', 'visibility?range=365'):
            location = self.client.get('/comet/{}/{}'.format(comet.comet_id, url)).headers['Location']
            self.assertIn('/cobs-observations?', location)
            self.assertIn('range=365', location)
        location = self.client.get('/comet/{}/seltab?seltab=visibility'.format(comet.comet_id)).headers['Location']
        self.assertIn('/cobs-observations', location)

    def test_comet_light_curve_image(self):
        comet = self._create_comet()
        response = self.client.get('/comet/{}/light-curve-img?range=90&dt=2026-09-20T00:00:00'.format(comet.comet_id))
        self.assertEqual(200, response.status_code)
        self.assertEqual('image/svg+xml', response.mimetype)

    def test_comet_light_curve_image_without_magnitude_params(self):
        comet = self._create_comet(magnitude_g=None, magnitude_k=None)
        response = self.client.get('/comet/{}/light-curve-img'.format(comet.comet_id))
        self.assertEqual(404, response.status_code)

    def test_minor_planet_overview(self):
        minor_planet = MinorPlanet(int_designation=4, designation='(4) Vesta', magnitude_H=3.25, magnitude_G=0.32)
        db.session.add(minor_planet)
        db.session.commit()
        mpc_row = pd.Series({
            'designation': '(4) Vesta', 'designation_packed': '00004', 'epoch_packed': 'K25BL', 'semimajor_axis_au': 2.3615,
            'eccentricity': 0.0902, 'inclination_degrees': 7.144, 'longitude_of_ascending_node_degrees': 103.70,
            'argument_of_perihelion_degrees': 151.54, 'mean_anomaly_degrees': 26.8,
        })
        with patch('app.main.solarsystem.minor_planet_views.find_mpc_minor_planet_or_none', return_value=mpc_row):
            for light_curve_range in LIGHT_CURVE_RANGES:
                response = self.client.get(f'/minor-planet/4/catalogue_data?range={light_curve_range}&dt=2026-09-01T20:00:00Z')
                self.assertEqual(200, response.status_code)
                html = response.get_data(as_text=True)
                data = json.loads(re.search(r'id="po-course-data">(.*?)</script>', html).group(1))
                self.assertEqual(2 * light_curve_range + 1, len(data['mag']))
                self.assertEqual(light_curve_range, data['now'])
                self.assertIn('Opposition, 6.', html)

    def test_minor_planet_overview_without_absolute_magnitude_and_elements(self):
        db.session.add(MinorPlanet(int_designation=99999, designation='Unknown'))
        db.session.commit()
        with patch('app.main.solarsystem.minor_planet_views.find_mpc_minor_planet_or_none', return_value=None):
            response = self.client.get('/minor-planet/99999/catalogue_data')
        self.assertEqual(200, response.status_code)
        self.assertNotIn(b'po-course-data', response.data)

    def test_switch_of_observed_objects(self):
        comet = self._create_comet()
        db.session.add(MinorPlanet(int_designation=99999, designation='Unknown'))
        db.session.add(User(user_name='observer', email='observer@example.test', password='password', confirmed=True,
                            role=Role.query.filter_by(name='User').first()))
        db.session.commit()
        self.client.post('/account/login', data={'email': 'observer@example.test', 'password': 'password'})
        for page, element_id in (('/comet/{}/cobs-observations'.format(comet.comet_id), 'switch_observed_comet'),
                                 ('/minor-planet/99999/catalogue_data', 'switch_observed_minor_planet')):
            with patch('app.main.solarsystem.minor_planet_views.find_mpc_minor_planet_or_none', return_value=None):
                self.assertIn('id="{}"'.format(element_id), self.client.get(page).get_data(as_text=True))
                switch_url = page.rsplit('/', 1)[0] + '/switch-observed-list'
                self.assertEqual({'result': 'on'}, self.client.get(switch_url).get_json())
                self.assertIn('<i class="eye  icon">', self.client.get(page).get_data(as_text=True))

    def test_old_minor_planet_tabs_lead_to_overview(self):
        db.session.add(MinorPlanet(int_designation=4, designation='(4) Vesta'))
        db.session.commit()
        location = self.client.get('/minor-planet/4/light-curve?range=365&embed=panel').headers['Location']
        self.assertIn('/minor-planet/4/catalogue_data?', location)
        self.assertIn('range=365', location)
        for url in ('/minor-planet/4/visibility', '/minor-planet/4/seltab?seltab=light_curve'):
            self.assertIn('/minor-planet/4/catalogue_data', self.client.get(url).headers['Location'])
        self.assertEqual(404, self.client.get('/minor-planet/5/visibility').status_code)


if __name__ == '__main__':
    unittest.main()
