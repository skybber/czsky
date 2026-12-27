import unittest
from unittest.mock import patch

from app import create_app, db
from app.commons.panel_utils import CHART_COUNTERPARTS, get_panel_url
from app.models import Constellation, DeepskyObject, Role


class PanelTestCase(unittest.TestCase):
    def setUp(self):
        self.app = create_app('testing')
        for key in ('EDITOR_USER_NAME_CS', 'EDITOR_USER_NAME_EN', 'ALL_EDITORS_USER_NAMES_CS', 'ALL_EDITORS_USER_NAMES_EN'):
            self.app.config[key] = None
        self.app_context = self.app.app_context()
        self.app_context.push()
        db.create_all()
        Role.insert_roles()
        self.client = self.app.test_client()

        constellation = Constellation(iau_code='AND', name='Andromeda', season='autumn', label_ra=0.2, label_dec=0.7)
        db.session.add(constellation)
        db.session.commit()
        db.session.add(DeepskyObject(name='NGC224', type='GX', ra=0.18, dec=0.72, mag=3.4,
                                     constellation_id=constellation.id))
        db.session.commit()

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.app_context.pop()

    def _get(self, url):
        response = self.client.get(url)
        self.assertEqual(200, response.status_code)
        return response.get_data(as_text=True)

    def test_home_is_map_with_menu_in_panel(self):
        html = self._get('/')
        self.assertIn('panel_shell.js', html)
        self.assertIn('class="fchart-splitview', html)
        self.assertIn("'/?embed=panel'", html)

    def test_home_accepts_chart_form_post(self):
        response = self.client.post('/?panel=/comets', data={'splitview': 'true'})
        self.assertEqual(200, response.status_code)
        self.assertIn("'/comets?embed=panel'", response.get_data(as_text=True))

    def test_menu_in_panel_keeps_links_in_panel(self):
        html = self._get('/?embed=panel')
        self.assertNotIn('panel_shell.js', html)
        self.assertIn('href="/dso-menu?embed=panel"', html)
        self.assertIn('href="/account/login"', html)
        self.assertNotRegex(html, r'/static/[^"]*embed=')

    def test_menu_without_map(self):
        html = self._get('/?menu=true')
        self.assertNotIn('panel_shell.js', html)
        self.assertIn('href="/dso-menu"', html)

    def test_links_outside_panel_are_unchanged(self):
        self.assertNotIn('embed=panel', self._get('/dso-menu'))

    def test_chart_page_in_panel_redirects_to_page_without_map(self):
        response = self.client.get('/deepskyobject/NGC224/chart?embed=panel&splitview=true&back=wishlist')
        self.assertEqual(302, response.status_code)
        self.assertEqual('/deepskyobject/NGC224/info?back=wishlist&embed=panel', response.location)

    def test_detail_in_panel_has_back_navigation_and_pin(self):
        with patch('app.main.catalogue.deepskyobject_views.create_navigation_wrappers', return_value=(None, None, None)):
            html = self._get('/deepskyobject/NGC224/info?embed=panel')
        self.assertIn('id="bpin"', html)
        self.assertIn('pinPanelObject(', html)
        self.assertRegex(html, r'href="/deepskyobjects\?[^"]*embed=panel["#]')

    def test_plain_map_in_panel_opens_around_it(self):
        html = self._get('/chart?embed=panel&ra=1.5&dec=0.5&splitview=true')
        self.assertIn('window.parent.location.href = "/?ra=1.5\\u0026dec=0.5"', html)

    def test_chart_counterparts_exist_with_same_arguments(self):
        def arguments(endpoint):
            return {frozenset(rule.arguments) for rule in self.app.url_map.iter_rules(endpoint)}

        for chart, page in CHART_COUNTERPARTS.items():
            with self.subTest(chart=chart):
                self.assertTrue(arguments(chart) & arguments(page))

    def test_panel_url_accepts_only_local_paths(self):
        with self.app.test_request_context('/'):
            self.assertEqual('/comets?q=a%26b&embed=panel', get_panel_url('/comets?q=a%26b&embed=fc'))
            for target in (None, '', 'https://example.com', '//example.com', '/\\example.com', 'javascript:alert(1)', '/a\nb'):
                with self.subTest(target=target):
                    self.assertEqual('/?embed=panel', get_panel_url(target))


if __name__ == '__main__':
    unittest.main()
