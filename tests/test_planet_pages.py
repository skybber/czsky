import unittest
from unittest.mock import patch

from flask_babel import force_locale

from app import create_app, db
from app.models import BODY_KEY_DICT, Planet
from config import TestingConfig


class PlanetPagesTestCase(unittest.TestCase):
    def setUp(self):
        with patch.multiple(TestingConfig, SQLALCHEMY_DATABASE_URI='sqlite://',
                            SQLALCHEMY_BINDS={'sqm_sql': 'sqlite://'}):
            self.app = create_app('testing', default_locale='en')
        self.context = self.app.app_context()
        self.context.push()
        db.create_all()
        self._forget_planets()
        db.session.add_all([Planet(int_designation=i, iau_code=code) for i, code in enumerate(BODY_KEY_DICT, 1)])
        db.session.commit()
        self.client = self.app.test_client()

    def tearDown(self):
        self._forget_planets()
        db.session.remove()
        db.drop_all()
        self.context.pop()

    @staticmethod
    def _forget_planets():
        Planet._all = Planet._iau_dict = Planet._id_dict = None

    def test_list(self):
        html = self.client.get('/planets').get_data(as_text=True)
        self.assertEqual(html.count('class="po-row"'), len(BODY_KEY_DICT))

    def test_localized_names(self):
        names = {'cs': ['Merkur', 'Venuše', 'Mars', 'Jupiter', 'Saturn', 'Uran', 'Neptun', 'Pluto'],
                 'en': [code.capitalize() for code in BODY_KEY_DICT]}
        for locale, expected in names.items():
            with self.app.test_request_context(), force_locale(locale):
                self.assertEqual([Planet(iau_code=code).get_localized_name() for code in BODY_KEY_DICT], expected)
                self.assertEqual([Planet.get_by_locale_name(name).iau_code for name in expected], list(BODY_KEY_DICT))

    def test_overview(self):
        for name in BODY_KEY_DICT:
            with self.subTest(planet=name):
                response = self.client.get(f'/planet/{name}/catalogue-data?dt=2026-12-30T20:00:00Z')
                html = response.get_data(as_text=True)
                self.assertEqual(response.status_code, 200)
                self.assertEqual('id="po-course"' in html, name != 'pluto')
                self.assertEqual('/planet-moons?planet=' in html, name in ('jupiter', 'saturn', 'uranus', 'neptune'))

    def test_overview_out_of_ephemeris(self):
        self.assertEqual(self.client.get('/planet/mars/catalogue-data?dt=1500-01-01T00:00:00Z').status_code, 200)

    def test_old_addresses_lead_to_overview(self):
        for url in ('/planet/mars/visibility?embed=fc&dt=2026-12-30T20:00:00Z', '/planet/mars/seltab?seltab=visibility'):
            self.assertIn('/planet/mars/catalogue-data', self.client.get(url).headers['Location'])
        self.assertEqual(self.client.get('/planet/vulcan/visibility').status_code, 404)


if __name__ == '__main__':
    unittest.main()
