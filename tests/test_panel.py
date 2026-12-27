import json
import re
import unittest
from html import unescape
from unittest.mock import patch

from app import create_app, db
from app.commons import panel_map_context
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
        self.assertIn('href="/deepskyobjects"', html)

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

    def test_detail_in_panel_has_back_navigation(self):
        with patch('app.main.catalogue.deepskyobject_views.create_navigation_wrappers', return_value=(None, None, None)):
            html = self._get('/deepskyobject/NGC224/info?embed=panel')
        self.assertRegex(html, r'href="/deepskyobjects\?[^"]*embed=panel["#]')

    def _get_map_context(self, url):
        with patch('app.main.catalogue.deepskyobject_views.create_navigation_wrappers', return_value=(None, None, None)):
            html = self._get(url)
        return json.loads(unescape(re.search(r"data-map-context='([^']*)'", html).group(1)))

    def test_map_context_of_object(self):
        context = self._get_map_context('/deepskyobject/NGC224/info?embed=panel')
        self.assertEqual('/deepskyobject/NGC224/chart/scene-v1', context['scene'])
        self.assertEqual('/deepskyobject/NGC224/chart-pdf', context['pdf'])
        self.assertTrue(context['isObject'])

    def test_map_context_of_object_opened_from_list_keeps_list(self):
        context = self._get_map_context('/deepskyobject/NGC224/info?embed=panel&back=dso_list&back_id=6')
        self.assertEqual('/dso-list/6/chart/scene-v1', context['scene'])
        self.assertEqual('back=dso_list&back_id=6', context['search'])
        self.assertEqual({'label': 'NGC 224', 'ra': 0.18, 'dec': 0.72}, context['object'])

    def test_map_context_without_list_id_is_the_object(self):
        context = self._get_map_context('/deepskyobject/NGC224/info?embed=panel&back=dso_list')
        self.assertEqual('/deepskyobject/NGC224/chart/scene-v1', context['scene'])

    def test_map_context_of_list_and_menu(self):
        self.assertEqual('/comets/chart/scene-v1', self._get_map_context('/comets?embed=panel')['scene'])
        self.assertIsNone(self._get_map_context('/dso-menu?embed=panel'))

    def test_map_context_only_in_panel(self):
        self.assertNotIn('data-map-context', self._get('/dso-menu'))

    def test_map_context_scenes_exist_with_page_arguments(self):
        def arguments(endpoint):
            return set().union(*(rule.arguments for rule in self.app.url_map.iter_rules(endpoint)))

        for page, (scene, _) in panel_map_context._LIST_PAGES.items():
            with self.subTest(page=page):
                self.assertEqual(arguments(page), arguments(scene))
        for scene, id_arg in panel_map_context._BACK_LISTS.values():
            with self.subTest(scene=scene):
                self.assertEqual({id_arg} if id_arg else set(), arguments(scene))
        for arg, scene in panel_map_context._OBJECT_SCENES.items():
            with self.subTest(scene=scene):
                self.assertEqual({arg}, arguments(scene))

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
