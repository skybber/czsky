import json
import re
import unittest
from types import SimpleNamespace
from datetime import date, datetime
from html import unescape
from unittest.mock import patch

from app import create_app, db
from app.commons import panel_map_context
from app.commons.panel_utils import CHART_COUNTERPARTS, get_panel_url
from app.models import (
    Comet,
    Constellation,
    DeepskyObject,
    DoubleStarList,
    DoubleStarListDescription,
    Planet,
    Role,
    SessionPlan,
    SessionPlanItem,
    SessionPlanItemType,
    User,
)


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
        self.assertEqual({'label': 'NGC 224', 'ra': 0.18, 'dec': 0.72}, context['position'])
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

    def _create_public_plan(self, with_planet=True):
        user = User(user_name='planner', email='planner@example.com', password='x', confirmed=True)
        db.session.add(user)
        db.session.flush()
        now = datetime(2026, 1, 1)
        plan = SessionPlan(user_id=user.id, title='Plan', for_date=date(2026, 1, 1), is_public=True, is_archived=False,
                           is_anonymous=False, notes='', location_position='50.0, 15.0', create_by=user.id,
                           update_by=user.id, create_date=now, update_date=now)
        db.session.add(plan)
        db.session.flush()
        if with_planet:
            planet = Planet(int_designation=5, iau_code='jupiter')
            db.session.add(planet)
            db.session.flush()
            db.session.add(SessionPlanItem(session_plan_id=plan.id, item_type=SessionPlanItemType.PLANET, order=1,
                                           planet_id=planet.id, ra=1.0, dec=0.3, create_date=now, update_date=now))
        db.session.commit()
        return plan.id

    def _get_plan_tabs(self, url):
        menu = re.search(r'<div class="ui icon secondary pointing menu.*?</div>', self._get(url), re.S).group(0)
        return re.findall(r'href="([^"]*)"', menu)

    def test_session_plan_has_one_tab_with_map(self):
        plan_id = self._create_public_plan()
        info = '/session-plan/{}/info'.format(plan_id)
        self.assertEqual([info + '?embed=panel'], self._get_plan_tabs(info + '?embed=panel'))
        self.assertEqual([info, '/?panel=' + info], self._get_plan_tabs(info))
        self.assertEqual(['/?panel=' + info], self._get_plan_tabs('/session-plan/{}/chart'.format(plan_id)))

    def test_session_plan_schedule_has_one_tab_with_map(self):
        plan_id = self._create_public_plan()
        plan = db.session.get(SessionPlan, plan_id)
        plan.is_anonymous = True
        db.session.commit()
        with self.client.session_transaction() as session:
            session['session_plan_id'] = plan_id
        schedule = '/session-plan/{}/schedule'.format(plan_id)
        self.assertEqual(['/?panel=/session-plan/{}/info'.format(plan_id), schedule], self._get_plan_tabs(schedule))

    def test_session_plan_chart_opens_detail_of_planet(self):
        plan_id = self._create_public_plan()
        html = self._get('/session-plan/{}/chart?splitview=true'.format(plan_id))
        self.assertRegex(html, r"'/planet/jupiter[^']*embed=fc")

    def test_empty_session_plan_chart_has_no_broken_detail(self):
        plan_id = self._create_public_plan(with_planet=False)
        self.assertNotIn("'None'", self._get('/session-plan/{}/chart?splitview=true'.format(plan_id)))

    def test_plain_map_in_panel_opens_around_it(self):
        html = self._get('/chart?embed=panel&ra=1.5&dec=0.5&splitview=true')
        self.assertIn('window.parent.location.href = "/?ra=1.5\\u0026dec=0.5"', html)

    def test_chart_counterparts_exist_with_same_arguments(self):
        def arguments(endpoint):
            return {frozenset(rule.arguments) for rule in self.app.url_map.iter_rules(endpoint)}

        for chart, page in CHART_COUNTERPARTS.items():
            with self.subTest(chart=chart):
                self.assertTrue(arguments(chart) & arguments(page))

    def _get_redirect(self, url, site='cross-site', dest='document', referrer=''):
        return self.client.get(url, headers={
            'Sec-Fetch-Site': site, 'Sec-Fetch-Dest': dest, 'Sec-Fetch-Mode': 'navigate', 'Referer': referrer}).location

    def test_links_from_other_sites_open_next_to_map(self):
        for url, expected in (
            ('/deepskyobject/NGC224/info', '/?panel=/deepskyobject/NGC224/info'),
            ('/deepskyobject/NGC224', '/?panel=/deepskyobject/NGC224'),
            ('/deepskyobject/NGC224/seltab', '/?panel=/deepskyobject/NGC224/seltab'),
            ('/deepskyobject/NGC224/chart?splitview=true&ra=1.5&dec=0.5&fsz=12&back=dso_list&back_id=6',
             '/?panel=/deepskyobject/NGC224/info&back=dso_list&back_id=6&ra=1.5&dec=0.5&fsz=12'),
            ('/deepskyobject/NGC224/chart?fullscreen=true', '/?panel=/deepskyobject/NGC224/info&fullscreen=true'),
            ('/comet/C2023 A3/info?date_from=2026-01-01&date_to=2026-02-01',
             '/?panel=/comet/C2023%2520A3/info?date_from=2026-01-01%26date_to=2026-02-01'),
            ('/dso-list/6/chart?obj_id=dso5', '/?panel=/dso-list/6'),
            ('/comets', '/?panel=/comets'),
            ('/chart', '/'),
            ('/chart?mra=1.5&mdec=0.5', '/?mra=1.5&mdec=0.5'),
        ):
            with self.subTest(url=url):
                location = self._get_redirect(url)
                self.assertIn(location, (expected, expected + '/info'))
        self.assertEqual('/?panel=/comets', self._get_redirect('/comets', site='none'))

    def test_only_page_visits_from_outside_are_redirected(self):
        url = '/constellation/AND/info'
        self.assertIsNone(self.client.get(url).location)  # crawlers
        self.assertIsNone(self._get_redirect(url, site='same-origin', referrer='http://localhost/'))
        self.assertIsNone(self._get_redirect(url, dest='iframe'))
        self.assertIsNone(self._get_redirect(url + '?embed=fc'))
        self.assertIsNone(self._get_redirect(url + '?nomap=true'))
        for url in ('/', '/about', '/account/login', '/chart/scene-v1', '/deepskyobject/NGC224/chart/scene-v1'):
            with self.subTest(url=url):
                self.assertNotIn('panel=', self._get_redirect(url) or '')

    def test_comet_in_panel_has_no_map_of_its_own(self):
        db.session.add(Comet(comet_id='K25A060', designation='C/2025 A6 (Lemmon)'))
        db.session.commit()
        comets = {name: SimpleNamespace(comet_id=name, designation=name) for name in ('K25A060', 'K26C010')}
        with patch('app.main.solarsystem.comet_views.find_mpc_comet', comets.get), \
                patch('app.main.solarsystem.comet_views.get_mpc_comet_position',
                      return_value=(SimpleNamespace(radians=1.0), SimpleNamespace(radians=0.5))), \
                patch('app.main.solarsystem.comet_views._has_comet_magnitude_params', return_value=True):
            for page in ('', '/info', '/catalogue_data'):
                response = self.client.get('/comet/K25A060' + page + '?embed=panel&splitview=true', follow_redirects=True)
                self.assertEqual('/comet/K25A060/cobs-observations', response.request.path)
                self.assertEqual(200, response.status_code)
            dates = 'date_from=01-01-2027&date_to=20-01-2027'
            response = self.client.get('/comet/K25A060/info?embed=panel&' + dates, follow_redirects=True)
            self.assertIn('traj_from=2027-01-01\\u0026traj_to=2027-01-20', response.get_data(as_text=True))
            # Known to MPC, not imported to the db yet
            for page in ('info', 'seltab', 'cobs-observations', 'light-curve', 'visibility'):
                for embed in ('panel', 'comets'):
                    response = self.client.get('/comet/K26C010/' + page + '?embed=' + embed, follow_redirects=True)
                    self.assertEqual(200, response.status_code)
                    html = response.get_data(as_text=True)
                    self.assertIn('/comet/K26C010/light-curve-img', html)
                    self.assertNotIn('id="fchart-div"', html)
            self.assertEqual(404, self.client.get('/comet/unknown/info?embed=panel').status_code)

    def test_visits_through_service_worker_are_redirected(self):
        url = '/constellation/AND/info'
        for mode, dest in (('navigate', 'empty'),  # Chromium, no navigation preload
                           ('same-origin', 'empty'),  # Firefox, no navigation preload
                           ('navigate', 'document')):  # Firefox, navigation preload
            headers = {'Sec-Fetch-Mode': mode, 'Sec-Fetch-Dest': dest, 'Sec-Fetch-Site': 'same-origin'}
            for referrer, expected in (('', '/?panel=' + url), ('https://example.com/', '/?panel=' + url),
                                       ('http://localhost/constellations', None)):
                with self.subTest(mode=mode, dest=dest, referrer=referrer):
                    self.assertEqual(expected, self.client.get(url, headers={**headers, 'Referer': referrer}).location)
        self.assertIsNone(self.client.get(url, headers={**headers, 'Sec-Fetch-Mode': 'cors', 'Referer': ''}).location)

    def test_double_star_list_with_detail_view_opens_as_table(self):
        double_star_list = DoubleStarList(name='David', long_name='David', has_detail_view=True)
        db.session.add(double_star_list)
        db.session.flush()
        db.session.add(DoubleStarListDescription(double_star_list_id=double_star_list.id, long_name='David',
                                                 short_descr='', lang_code='cs', text='About the list'))
        db.session.commit()
        response = self.client.get('/double-star-list/David/seltab?embed=panel')
        self.assertEqual('/double-star-list/David/info?embed=panel', response.location)
        html = self._get(response.location)
        self.assertIn('About the list', html)
        self.assertIn('/double-star-list/{}/detail?embed=panel'.format(double_star_list.id), html)

    def test_home_passes_list_arguments_to_panel(self):
        html = self._get('/?panel=/deepskyobject/NGC224/info&back=dso_list&back_id=6&fsz=180')
        self.assertIn("'/deepskyobject/NGC224/info?back=dso_list&amp;back_id=6&amp;embed=panel'", html)
        html = self._get('/?panel=/deepskyobject/NGC224/info?back=wishlist&back=dso_list')
        self.assertIn("'/deepskyobject/NGC224/info?back=wishlist&amp;embed=panel'", html)

    def test_panel_url_accepts_only_local_paths(self):
        with self.app.test_request_context('/'):
            self.assertEqual('/comets?q=a%26b&embed=panel', get_panel_url('/comets?q=a%26b&embed=fc'))
            for target in (None, '', 'https://example.com', '//example.com', '/\\example.com', 'javascript:alert(1)', '/a\nb'):
                with self.subTest(target=target):
                    self.assertEqual('/?embed=panel', get_panel_url(target))


if __name__ == '__main__':
    unittest.main()
