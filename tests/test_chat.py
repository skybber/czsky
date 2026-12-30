import json
import unittest
from datetime import datetime, timedelta
from unittest import mock
from urllib.parse import unquote

import redis

from app import create_app, db
from app.main.chat import chat_dso_search, chat_links, chat_object_info, chat_service, chat_tools
from app.main.chat.chat_prompt import CONSTELLATIONS_CS, build_system_prompt, normalize_constellation
from app.main.chat.ollama_client import OllamaError
from app.main.chat.tool_call_text import parse_tool_calls
from app.models import (
    Comet,
    Constellation,
    DeepskyObject,
    DoubleStar,
    DsoList,
    DsoListItem,
    Location,
    MinorPlanet,
    ObservingSession,
    Planet,
    Role,
    SessionPlan,
    Star,
    Telescope,
    User,
    UserDsoDescription,
    UserStarDescription,
)


def _tool_call(name, **arguments):
    return {'tool_calls': [{'function': {'name': name, 'arguments': arguments}}]}


class ChatTestCase(unittest.TestCase):
    def setUp(self):
        self.app = create_app('testing')
        self.app.config.update(OLLAMA_URL='http://ollama.test', OLLAMA_MODEL='test-model', OLLAMA_NUM_CTX=32768)
        self.app_context = self.app.app_context()
        self.app_context.push()
        db.create_all()
        Role.insert_roles()
        self.admin = self._add_user('chat-admin', Role.query.filter_by(name='Administrator').first())
        self.user = self._add_user('chat-user', Role.query.filter_by(default=True).first())
        self.location = Location(name='Zahrada', longitude=15.0, latitude=50.0, user_id=self.admin.id,
                                 is_public=False, is_for_observation=True)
        db.session.add(self.location)
        db.session.add(DeepskyObject(name='M31', type='GX', ra=0.18, dec=0.72, mag=3.4, major_axis=10000))
        db.session.add(DeepskyObject(name='M13', type='GC', ra=4.37, dec=0.64, mag=5.8))
        db.session.commit()
        self.admin_id, self.user_id, self.location_id = self.admin.id, self.user.id, self.location.id
        self.date = (datetime.now() + timedelta(days=3)).strftime('%Y-%m-%d')
        # The one-time use of the actions is tracked in the process, the tests do not need Redis
        for module in (chat_tools, chat_service):
            patcher = mock.patch.object(module, 'get_connection', side_effect=redis.ConnectionError('no redis'))
            patcher.start()
            self.addCleanup(patcher.stop)
        chat_service._message_counts.clear()
        self.client = self.app.test_client()

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.app_context.pop()

    def _add_user(self, name, role):
        user = User(user_name=name, full_name=name, email=name + '@example.com', password='password',
                    confirmed=True, role=role)
        db.session.add(user)
        return user

    def _login(self, name='chat-admin'):
        response = self.client.post('/account/login', data={'email': name + '@example.com', 'password': 'password'})
        self.assertEqual(302, response.status_code)

    def _send(self, rounds, text='Ahoj', history=None):
        """Send a message, rounds are the chunks of the successive answers of the model."""
        self.requests = []
        answers = iter(rounds)

        def fake_stream_chat(url, model, num_ctx, messages, tools):
            self.requests.append({'messages': messages, 'tools': tools})
            yield from next(answers)

        with mock.patch.object(chat_service, 'stream_chat', fake_stream_chat):
            response = self.client.post('/chat/message', json={'text': text, 'history': history or []})
            self.assertEqual(200, response.status_code)
            return [json.loads(line) for line in response.get_data(as_text=True).splitlines()]

    def _propose_plan(self, **arguments):
        arguments = {'date': self.date, 'location_id': self.location_id, 'title': 'Test', **arguments}
        events = self._send([[_tool_call('session_plan__create', **arguments)], [{'content': 'Potvrď.'}]])
        return next(event for event in events if event['type'] == 'confirm')

    def _confirm(self, token):
        return self.client.post('/chat/confirm', json={'token': token}).get_json()

    def _plans(self):
        db.session.rollback()
        return SessionPlan.query.all()

    def test_only_logged_in_users_have_access(self):
        for url, payload in (('/chat/message', {'text': 'x'}), ('/chat/confirm', {'token': 'x'})):
            self.assertEqual(302, self.client.post(url, json=payload).status_code)
        self._login('chat-user')
        self.assertEqual('done', self._send([[{'content': 'ok'}]])[-1]['type'])

    def test_expired_csrf_token_can_be_renewed(self):
        self.assertEqual(404, self.client.get('/chat/token').status_code)
        self._login('chat-user')
        self.app.config['WTF_CSRF_ENABLED'] = True
        self.assertEqual(400, self.client.post('/chat/message', json={'text': ' '},
                                               headers={'X-CSRFToken': 'old'}).status_code)
        token = self.client.get('/chat/token').get_json()['token']
        with mock.patch.object(chat_service, 'stream_chat', return_value=iter([{'content': 'ok'}])):
            response = self.client.post('/chat/message', json={'text': 'Ahoj'}, headers={'X-CSRFToken': token})
        self.assertEqual(200, response.status_code)

    def test_common_user_works_with_own_data_only(self):
        self._login('chat-user')
        proposal = self._propose_plan(location_id=None, location='50.0,15.0')
        self.assertTrue(self._confirm(proposal['token'])['ok'])
        self.assertEqual([self.user_id], [plan.user_id for plan in self._plans()])
        # The location of the admin is private
        self.assertIn('location_not_found', self._propose('session_plan__create', date=self.date,
                                                          location_id=self.location_id))

    def test_message_limit(self):
        self.app.config['CHAT_MESSAGES_PER_HOUR'] = 2
        self._login('chat-user')
        types = [self._send([[{'content': 'ok'}]])[-1]['type'] for _ in range(3)]
        self.assertEqual(['done', 'done', 'error'], types)
        self.client.get('/account/logout')
        self._login()
        self.assertEqual('done', self._send([[{'content': 'ok'}]])[-1]['type'])

    def test_not_configured(self):
        self.app.config['OLLAMA_URL'] = ''
        self._login()
        self.assertEqual(404, self.client.post('/chat/message', json={'text': 'x'}).status_code)

    def test_window_is_rendered_for_logged_in_users_only(self):
        self.assertNotIn('czsky-chat', self.client.get('/login-help', follow_redirects=True).get_data(as_text=True))
        self._login()
        self.assertIn('id="czsky-chat"', self.client.get('/session-plans').get_data(as_text=True))
        self.assertIn('czsky-chat-launcher', self.client.get('/session-plans').get_data(as_text=True))
        # The panel next to the map has only the button, the window belongs to the page with the map
        panel = self.client.get('/session-plans?embed=panel').get_data(as_text=True)
        self.assertNotIn('id="czsky-chat"', panel)
        self.assertIn('czsky-chat-launcher', panel)

    def test_invalid_messages(self):
        self._login()
        for payload in ({}, {'text': ' '}, {'text': 5}, {'text': 'x' * 5000}, []):
            self.assertEqual(400, self.client.post('/chat/message', json=payload).status_code)

    def test_text_is_streamed(self):
        self._login()
        events = self._send([[{'thinking': 'hm'}, {'content': 'Dobrý '}, {'content': 'večer'}]])
        self.assertEqual(['text', 'text', 'done'], [event['type'] for event in events])
        self.assertEqual([{'role': 'user', 'content': 'Ahoj'}, {'role': 'assistant', 'content': 'Dobrý večer'}],
                         events[-1]['messages'])

    def test_names_of_objects_are_linked(self):
        self._login()
        events = self._send([[{'content': 'M 31 a **M13**, '}, {'content': 'ale ne M99, M310 ani <b>NGC1</b>'}]])
        self.assertEqual({'M 31': '/deepskyobject/M31/seltab', 'M13': '/deepskyobject/M13/seltab'}, events[-1]['links'])
        self.assertEqual({'M31': '/deepskyobject/M31/seltab'}, self._propose_plan(queries=['M31'])['links'])

    def test_links_of_dso_catalogues(self):
        with self.app.app_context():
            for name in ('M1', 'M1-4', 'Vy1-1', 'PK194+2.1', 'Sh2-155', 'Do3', 'B9'):
                db.session.add(DeepskyObject(name=name, type='PN', ra=1.0, dec=0.5, mag=12.0))
            db.session.add(DeepskyObject(name='QSO1229+0203', common_name='3C 273', type='QSO', ra=3.2, dec=0.03, mag=12.8))
            db.session.commit()
        with self.app.test_request_context('/'):
            links = chat_links.find_object_links(
                'Vy 1-1, M 1-4, PK 194+2.1, Sh2-155, 3C 273 a M 1. Do 3 hodin, B 9,5, M 1-999, Vy 1-12.')
        self.assertEqual({
            'Vy 1-1': 'Vy1-1', 'M 1-4': 'M1-4', 'PK 194+2.1': 'PK194+2.1', 'Sh2-155': 'Sh2-155',
            '3C 273': 'QSO1229+0203', 'M 1': 'M1',
        }, {name: unquote(url.split('/')[2]) for name, url in links.items()})

    def test_links_of_other_objects(self):
        with self.app.app_context():
            db.session.add_all([
                Comet(comet_id='K25R020', designation='C/2025 R2 (SWAN)'),
                Comet(comet_id='12PPons-Brooks', designation='12P/Pons-Brooks'),
                MinorPlanet(int_designation=4, designation='(4) Vesta'),
                Planet(iau_code='venus'),
                DoubleStar(id=7, common_cat_id='STFA 43', norm_other_designation=';Bet 1,2 Cyg;6 Cyg;Albireo;'),
            ])
            db.session.commit()
        text = ('Kometa C/2025 R2 (SWAN), C/2025 R2 a 12P/Pons-Brooks, C/2025 X9 (Nic). Venuši, Venušin, Mars. '
                '(4) Vesta, (5) Vesta. β 1,2 Cyg = β Cyg = Albireo = STFA 43, γ And.')
        with self.app.test_request_context('/'), mock.patch.object(chat_links, '_double_star_ids', None), \
                mock.patch.object(Planet, '_all', None), mock.patch.object(Planet, '_iau_dict', None):
            links = chat_links.find_object_links(text)
        self.assertEqual({
            'C/2025 R2': '/comet/K25R020/seltab',
            'C/2025 R2 (SWAN)': '/comet/K25R020/seltab',
            '12P/Pons-Brooks': '/comet/12PPons-Brooks/seltab',
            'Venuši': '/planet/venus/seltab',
            '(4) Vesta': '/minor-planet/1/seltab',
            'Vesta': '/minor-planet/1/seltab',
            'β 1,2 Cyg': '/double-star/7/seltab',
            'β Cyg': '/double-star/7/seltab',
            'Albireo': '/double-star/7/seltab',
            'STFA 43': '/double-star/7/seltab',
        }, links)

    def test_read_tool_runs_as_logged_in_user(self):
        with self.app.app_context():
            db.session.add(SessionPlan(user_id=self.user_id, title='Cizi plan', for_date=datetime.now(),
                                       location_id=self.location_id, is_archived=False))
            db.session.add(SessionPlan(user_id=self.admin_id, title='Muj plan', for_date=datetime.now(),
                                       location_id=self.location_id, is_archived=False))
            db.session.commit()
        self._login()
        events = self._send([[_tool_call('session_plan__list', user_id=self.user_id)], [{'content': 'ok'}]])
        self.assertEqual(['tool', 'text', 'done'], [event['type'] for event in events])
        result = self.requests[1]['messages'][-1]
        self.assertEqual('tool', result['role'])
        self.assertIn('Muj plan', result['content'])
        self.assertNotIn('Cizi plan', result['content'])

    def test_definitions(self):
        definitions = [tool['function'] for tool in chat_tools.get_tool_definitions()]
        self.assertEqual(len(chat_tools.READ_TOOLS + chat_tools.WRITE_TOOLS), len(definitions))
        for definition in definitions:
            self.assertNotIn('.', definition['name'])
            self.assertNotIn('user_id', definition['parameters']['properties'])

    def test_tool_errors_are_returned_to_the_model(self):
        self._login()
        self._send([[_tool_call('wishlist__add', query='M31')], [_tool_call('night__info', date='nonsense', location='50.0,15.0')],
                    [{'content': 'ok'}]])
        self.assertIn('Unknown tool', self.requests[1]['messages'][-1]['content'])
        self.assertIn('invalid_date', self.requests[2]['messages'][-1]['content'])

    def test_plan_is_created_after_confirmation_only(self):
        self._login()
        proposal = self._propose_plan(queries=['M31', 'Nesmysl123'])
        self.assertEqual([], self._plans())
        self.assertEqual(1, len(proposal['objects']))
        self.assertEqual(['Nesmysl123'], proposal['not_found'])

        result = self._confirm(proposal['token'])
        self.assertTrue(result['ok'], result)
        plans = self._plans()
        self.assertEqual(1, len(plans))
        self.assertEqual((self.admin_id, self.location_id, 1),
                         (plans[0].user_id, plans[0].location_id, len(plans[0].session_plan_items)))
        self.assertIn(f'/session-plan/{plans[0].id}', result['url'])

        self.assertFalse(self._confirm(proposal['token'])['ok'])
        self.assertEqual(1, len(self._plans()))

    def test_add_and_remove_items(self):
        self._login()
        self._confirm(self._propose_plan()['token'])
        plan_id = self._plans()[0].id
        for name, count in (('session_plan__add_items', 1), ('session_plan__remove_items', 0)):
            events = self._send([[_tool_call(name, session_plan_id=plan_id, queries=['M31'])], [{'content': 'ok'}]])
            proposal = next(event for event in events if event['type'] == 'confirm')
            self.assertTrue(self._confirm(proposal['token'])['ok'])
            self.assertEqual(count, len(self._plans()[0].session_plan_items))

    def _propose(self, name, **arguments):
        """Return the proposal, or the error returned to the model."""
        events = self._send([[_tool_call(name, **arguments)], [{'content': 'ok'}]])
        proposals = [event for event in events if event['type'] == 'confirm']
        return proposals[0] if proposals else json.loads(self.requests[1]['messages'][-1]['content'])['error']

    def _sessions(self):
        db.session.rollback()
        return ObservingSession.query.order_by(ObservingSession.id).all()

    def _create_session(self, **arguments):
        arguments = {'date': '2026-04-18', 'time_from': '21:00', 'time_to': '02:30',
                     'location_id': self.location_id, **arguments}
        proposal = self._propose('observing_session__create', **arguments)
        return proposal, self._confirm(proposal['token'])

    def test_observing_session_is_created_after_confirmation_only(self):
        self._login()
        proposal = self._propose('observing_session__create', date='2026-04-18', time_from='21:00', time_to='02:30',
                                 location_id=self.location_id, seeing='GOOD', sqm=21.3,
                                 observations=[{'query': 'M31', 'notes': 'jasne jadro'}, {'query': 'M13'},
                                               {'query': 'M31', 'notes': 'prach'}, {'query': 'Nesmysl123'}])
        self.assertEqual([], self._sessions())
        self.assertEqual((2, ['Nesmysl123']), (len(proposal['objects']), proposal['not_found']))
        result = self._confirm(proposal['token'])
        self.assertTrue(result['ok'], result)
        session, = self._sessions()
        self.assertEqual([], self._plans())
        self.assertEqual((self.admin_id, datetime(2026, 4, 18, 21), datetime(2026, 4, 19, 2, 30), 21.3, 'GOOD', False),
                         (session.user_id, session.date_from, session.date_to, session.sqm, session.seeing.value,
                          session.is_active))
        self.assertEqual({'M31': 'jasne jadro\nprach', 'M13': ''},
                         {item.deepsky_objects[0].name: item.notes for item in session.observations})
        self.assertIn(f'/observing-session/{session.id}', result['url'])
        self.assertIn(f'observing session id {session.id}', result['history'])
        self.assertFalse(self._confirm(proposal['token'])['ok'])

    def test_observing_session_defaults(self):
        self._login()
        evening = datetime.now().strftime('%Y-%m-%d')
        _, result = self._create_session(date=evening, time_from=None, time_to=None)
        self.assertTrue(result['ok'], result)
        session, = self._sessions()
        self.assertTrue(session.is_active)
        self.assertLess(session.date_from, session.date_to)
        self.assertEqual(evening, session.date_from.strftime('%Y-%m-%d'))
        self.assertIn(session.title, self._propose('observing_session__create', date=evening,
                                                   location_id=self.location_id)['warning'])

    def test_invalid_observing_session(self):
        self._login()
        self.assertIn('YYYY-MM-DD', self._propose('observing_session__create', date='x', location_id=self.location_id))
        self.assertIn('location', self._propose('observing_session__create', date='2026-04-18'))
        self.assertIn('time_to', self._propose('observing_session__create', date='2026-04-18', time_from='23:00',
                                               time_to='22:00', location_id=self.location_id))

    def test_observation_is_logged_and_overwriting_is_announced(self):
        self._login()
        self._create_session()
        session_id = self._sessions()[0].id
        arguments = {'query': 'M31', 'observing_session_id': session_id}
        proposal = self._propose('observation_log__upsert', notes='puvodni', time='01:15', **arguments)
        self.assertEqual('', proposal['warning'])
        self.assertTrue(self._confirm(proposal['token'])['ok'])
        observation, = self._sessions()[0].observations
        self.assertEqual(('puvodni', datetime(2026, 4, 19, 1, 15)), (observation.notes, observation.date_from))

        proposal = self._propose('observation_log__upsert', notes='nove', **arguments)
        self.assertIn('puvodni', proposal['warning'])
        self.assertTrue(self._confirm(proposal['token'])['ok'])
        self.assertEqual(['nove'], [item.notes for item in self._sessions()[0].observations])
        self.assertIn('nothing to change', self._propose('observation_log__upsert', **arguments))

    def test_log_refuses_what_does_not_belong_to_the_user(self):
        with self.app.app_context():
            session = ObservingSession(user_id=self.user_id, title='Cizi', date_from=datetime(2026, 4, 18, 21),
                                       date_to=datetime(2026, 4, 18, 23), location_id=self.location_id)
            telescope = Telescope(user_id=self.user_id, name='Cizi dalekohled')
            db.session.add_all([session, telescope])
            db.session.commit()
            session_id, telescope_id = session.id, telescope.id
        self._login()
        self.assertIn('not found', self._propose('observation_log__upsert', query='M31', observing_session_id=session_id))
        self.assertIn('not found', self._propose('observation_log__upsert', query='M31'))
        self._create_session()
        own_id = self._sessions()[-1].id
        self.assertIn('not found', self._propose('observation_log__upsert', query='M31', observing_session_id=own_id,
                                                 telescope_id=telescope_id))
        with self.app.app_context():
            db.session.get(ObservingSession, own_id).is_finished = True
            db.session.commit()
        self.assertIn('finished', self._propose('observation_log__upsert', query='M31', observing_session_id=own_id))

    def test_foreign_plan_is_not_proposed(self):
        with self.app.app_context():
            plan = SessionPlan(user_id=self.user_id, title='Cizi', for_date=datetime.now(),
                               location_id=self.location_id, is_archived=False)
            db.session.add(plan)
            db.session.commit()
            plan_id = plan.id
        self._login()
        events = self._send([[_tool_call('session_plan__add_items', session_plan_id=plan_id, queries=['M31'])],
                             [{'content': 'ok'}]])
        self.assertNotIn('confirm', [event['type'] for event in events])

    def test_plan_in_the_past_is_not_proposed(self):
        self._login()
        events = self._send([[_tool_call('session_plan__create', date='2020-01-01', location_id=self.location_id)],
                             [{'content': 'ok'}]])
        self.assertNotIn('confirm', [event['type'] for event in events])

    def test_token_of_another_user_or_forged_is_refused(self):
        self._login()
        token = self._propose_plan()['token']
        with self.app.test_request_context('/'):
            with self.assertRaises(chat_tools.ActionError):
                chat_tools.execute_action(token, self.user_id)
        self.assertFalse(self._confirm(token[:-2] + 'xx')['ok'])
        self.assertEqual([], self._plans())

    def test_ollama_failure(self):
        self._login()
        with mock.patch.object(chat_service, 'stream_chat', side_effect=OllamaError('refused')):
            for _ in range(chat_service.MAX_CONCURRENT_CHATS + 1):  # the slots are released
                response = self.client.post('/chat/message', json={'text': 'x'})
                events = [json.loads(line) for line in response.get_data(as_text=True).splitlines()]
                self.assertEqual(['error'], [event['type'] for event in events])
                self.assertNotIn('refused', events[0]['message'])

    def test_endless_tool_calls_are_stopped(self):
        self._login()
        call = [_tool_call('session_plan__list')]
        events = self._send([call] * chat_service.MAX_ROUNDS)
        self.assertEqual(['text', 'done'], [event['type'] for event in events[-2:]])
        self.assertNotIn('tool_calls', events[-1]['messages'][-1])
        # Without the tools the calls would come as a text
        self.assertTrue(all(request['tools'] for request in self.requests))

    def test_too_many_tool_calls_are_refused(self):
        self._login()
        calls = {'tool_calls': _tool_call('session_plan__list')['tool_calls'] * (chat_service.MAX_TOOL_CALLS + 1)}
        events = self._send([[calls], [{'content': 'ok'}]])
        self.assertEqual(chat_service.MAX_TOOL_CALLS, len([event for event in events if event['type'] == 'tool']))
        self.assertIn('Too many', self.requests[1]['messages'][-1]['content'])

    def test_tool_call_written_as_text_is_executed(self):
        self._login()
        markup = ('Navrhuji < 3 objekty.\n<tool_call>\n<function=session_plan__create>\n<parameter=queries>\n'
                  '["M 31", "M 13"]\n</parameter>\n<parameter=date>\n%s\n</parameter>\n<parameter=location>\n%s\n'
                  '</parameter>\n</function>\n</tool_call>' % (self.date, self.location_id))
        events = self._send([[{'content': markup[i:i + 5]} for i in range(0, len(markup), 5)], [{'content': 'ok'}]])
        shown = ''.join(event['text'] for event in events if event['type'] == 'text')
        self.assertEqual('Navrhuji < 3 objekty.\nok', shown)
        proposal = next(event for event in events if event['type'] == 'confirm')
        self.assertEqual(2, len(proposal['objects']))

    def test_compact_result(self):
        self.assertEqual({'moon': {'illuminationPercent': 59}, 'items': list(range(20)) + ['... 5 more items not shown']},
                         chat_tools.compact_result({'moon': {'illumination': 0.589, 'rise': None},
                                                    'items': list(range(25))}))

    def test_result_is_readable(self):
        self.assertEqual({'constellation': 'Had (Ser)', 'ra': '9h 55m', 'dec': "-13° 40'"},
                         chat_tools.compact_result({'constellation': 'Ser', 'raDeg': 148.74, 'decDeg': -13.66}))
        self.assertEqual('Ser', normalize_constellation('Had (Ser)'))

    def test_types_are_translated(self):
        result = chat_tools.compact_result({'dsoByType': {'GX': 5, 'pA*': 1, 'PartOf': 2}, 'byObjectType': {'other': 8}})
        self.assertEqual({'dsoByType': {'galaxie': 5, 'jiné': 3}}, result)

    def test_shortened_list_is_announced(self):
        with self.app.app_context():
            found = chat_dso_search.find_dsos({'max_results': 1}, self.admin_id)
        self.assertIn('2 objects match', found['note'])

    def test_find_visible_double_stars(self):
        with self.app.app_context():
            for name, ra, dec, mag, separation in (('ALF CEN', 3.84, -1.06, 0.0, 5.0), ('GAM AND', 0.54, 0.74, 2.3, 9.7),
                                                   ('CLOSE', 0.54, 0.74, 2.0, 0.3)):
                db.session.add(DoubleStar(common_cat_id=name, ra_first=ra, dec_first=dec, mag_first=mag,
                                          mag_second=mag + 1, delta_mag=1, separation=separation))
            db.session.commit()
            found = chat_dso_search.find_double_stars({'date': '2026-12-29', 'location': '50.0,15.0'}, self.admin_id)
            self.assertEqual(['GAM AND'], [item['name'] for item in found['results']])
            self.assertEqual(3, chat_dso_search.find_double_stars({}, self.admin_id)['total'])

    def test_find_in_observing_list(self):
        with self.app.app_context():
            faint = DeepskyObject(name='Sh2-155', type='BN', ra=6.0, dec=1.09, mag=100.0)
            herschel = DsoList(name='Herschel400', long_name='Herschel 400 list', hidden=False)
            db.session.add_all([faint, herschel, DsoList(name='secret', long_name='Secret', hidden=True)])
            db.session.flush()
            for item_id, dso in enumerate((DeepskyObject.query.filter_by(name='M13').one(), faint)):
                db.session.add(DsoListItem(dso_list_id=herschel.id, dso_id=dso.id, item_id=item_id))
            db.session.commit()
            for source in ('Herschel400', 'Herschel 400', 'herschel 400 list'):
                found = chat_dso_search.find_dsos({'source': source}, self.admin_id)['results']
                self.assertEqual([5.8, 'unknown'], [item['magnitude'] for item in found])
            with self.assertRaisesRegex(ValueError, 'Herschel 400 list'):
                chat_dso_search.find_dsos({'source': 'nonsense'}, self.admin_id)
            description = chat_dso_search.get_source_description()
        self.assertIn('Herschel 400 list', description)
        self.assertNotIn('Secret', description)

    def test_plan_from_selection(self):
        with self.app.app_context():
            southern = DeepskyObject(name='NGC104', type='GC', ra=0.105, dec=-1.258, mag=4.0)
            caldwell = DsoList(name='Caldwell', long_name='Caldwell', hidden=False)
            db.session.add_all([southern, caldwell])
            db.session.flush()
            for item_id, dso in enumerate((DeepskyObject.query.filter_by(name='M13').one(), southern)):
                db.session.add(DsoListItem(dso_list_id=caldwell.id, dso_id=dso.id, item_id=item_id))
            db.session.commit()
        self._login()
        proposal = self._propose_plan(selection={'source': 'Caldwell', 'min_altitude': 5})
        self.assertEqual(1, len(proposal['objects']))
        self.assertIn('1', proposal['rows'][-1][1])
        self.assertEqual(2, len(self._propose_plan(selection={'source': 'Caldwell', 'include_not_visible': True})['objects']))
        self.assertTrue(self._confirm(proposal['token'])['ok'])
        plan_id = self._plans()[0].id
        proposal = self._propose('session_plan__add_items', session_plan_id=plan_id,
                                 selection={'source': 'Caldwell', 'include_not_visible': True}, queries=['M31'])
        self.assertEqual(3, len(proposal['objects']))
        self.assertIn('selection needs', self._propose('session_plan__add_items', session_plan_id=plan_id,
                                                       selection={'not_observed': True}))

    def test_wrong_magnitudes_are_ignored(self):
        with self.app.app_context():
            db.session.add(DeepskyObject(name='PGC33611', type='GX', ra=0.18, dec=0.72, mag=1.3, major_axis=21))
            db.session.query(DeepskyObject).filter_by(name='M31').update({'major_axis': 10000})
            db.session.commit()
            self.assertEqual(['M 31'], [item['name'] for item in
                                        chat_dso_search.find_dsos({'dso_type': 'GX'}, self.admin_id)['results']])

    def test_ambiguous_location(self):
        with self.app.app_context():
            for name in ('Brno - Lesna', 'Brno - Dvorska'):
                db.session.add(Location(name=name, longitude=16.6, latitude=49.2, user_id=self.admin_id,
                                        is_public=True, is_for_observation=True))
            db.session.commit()
            result, _ = chat_tools.run_tool('night__info', {'date': '2026-12-29', 'location': 'Brno'}, self.admin_id)
        self.assertIn('darkWindow', result)
        self.assertIn('More locations match', result)

    def test_object_info_has_whole_texts(self):
        self.app.config.update(EDITOR_USER_NAME_CS='chat-admin', EDITOR_USER_NAME_EN='chat-user',
                               EDITOR_USER_NAME_WIKIPEDIA='wiki')
        with self.app.app_context():
            stranger = self._add_user('stranger', Role.query.filter_by(default=True).first())
            m31 = DeepskyObject.query.filter_by(name='M31').one()
            m31.distance = 2500000.0
            alias = DeepskyObject(name='NGC224', type='GX', ra=0.18, dec=0.72, mag=3.4, master_id=m31.id)
            db.session.add(alias)
            db.session.flush()
            long_text = '![<]($IMG_DIR/dso/M031.jpg)\r\n[Velka](/x) galaxie. ' + 'slovo ' * 200 + 'KONEC'
            for dso, user_id, lang, text in ((m31, self.admin_id, 'cs', long_text), (m31, self.admin_id, 'sk', 'slovensky'),
                                             (alias, self.user_id, 'en', 'Discovered by Al-Sufi.'),
                                             (m31, stranger.id, 'cs', 'cizi poznamka')):
                db.session.add(UserDsoDescription(dso_id=dso.id, user_id=user_id, lang_code=lang, text=text))
            db.session.commit()
            result = json.loads(chat_tools.run_tool('object__info', {'query': 'M31'}, self.user_id)[0])
            unknown = json.loads(chat_tools.run_tool('object__info', {'query': 'Nesmysl123'}, self.user_id)[0])
        self.assertEqual(2, len(result['texts']))
        self.assertTrue(result['texts'][0]['text'].startswith('Velka galaxie. slovo'))
        self.assertTrue(result['texts'][0]['text'].endswith('KONEC'))
        self.assertEqual('Discovered by Al-Sufi.', result['texts'][1]['text'])
        self.assertEqual('2,5 milionu světelných let', result['details']['distance'])
        self.assertFalse(unknown['found'])

    def test_text_of_star_is_used_for_double_star(self):
        self.app.config.update(EDITOR_USER_NAME_CS='chat-admin', EDITOR_USER_NAME_EN='', EDITOR_USER_NAME_WIKIPEDIA='')
        with self.app.app_context():
            constellation = Constellation(iau_code='Cyg', name='cygnus')
            star = Star(ra=5.10820, dec=0.48800, mag=3.1)
            other_component = Star(ra=5.10838, dec=0.48809, mag=5.1)
            db.session.add_all([constellation, star, other_component])
            db.session.flush()
            db.session.add(DoubleStar(common_cat_id='STFA 43', ra_first=5.10821, dec_first=0.48801, mag_first=3.2,
                                      star_id=other_component.id))
            db.session.flush()
            db.session.add(UserStarDescription(constellation_id=constellation.id, user_id=self.admin_id,
                                               lang_code='cs', text='400ly', star_id=star.id))
            db.session.commit()
            with self.app.test_request_context('/'):
                texts = chat_object_info._get_texts('double_star', DoubleStar.query.one())
        self.assertEqual([{'source': 'popis CzSkY', 'text': '400ly'}], texts)

    def test_parse_tool_calls(self):
        self.assertEqual([{'function': {'name': 'a', 'arguments': {'b': 1}}}],
                         parse_tool_calls('<tool_call>{"name": "a", "arguments": {"b": 1}}</tool_call>'))
        self.assertEqual([], parse_tool_calls('<tool_call>nonsense'))

    def test_find_visible_objects(self):
        with self.app.app_context():
            m31 = DeepskyObject.query.filter_by(name='M31').one()
            db.session.add(DeepskyObject(name='NGC224', type='GX', ra=0.18, dec=0.72, mag=3.4, master_id=m31.id))
            db.session.add(DeepskyObject(name='NGC104', type='GC', ra=0.105, dec=-1.258, mag=4.0))
            db.session.commit()
            found = chat_dso_search.find_dsos({'date': '2026-12-29', 'location': '50.0,15.0'}, self.admin_id)
            # In the winter M13 is high enough only in the morning, 47 Tuc never rises
            self.assertEqual({'M 31', 'M 13'}, {item['name'] for item in found['results']})
            m31 = next(item for item in found['results'] if item['name'] == 'M 31')
            self.assertGreater(m31['bestAltitudeDeg'], 70)
            self.assertTrue(found['darkWindow'].startswith('18:0'), found['darkWindow'])
            by_altitude = chat_dso_search.find_dsos(
                {'date': '2026-12-29', 'location': '50.0,15.0', 'sort': 'altitude', 'max_results': 1}, self.admin_id)
            self.assertEqual(['M 31'], [item['name'] for item in by_altitude['results']])
            self.assertIn('1 highest', by_altitude['note'])
            everything = chat_dso_search.find_dsos({}, self.admin_id)
            self.assertEqual(3, everything['total'])
            self.assertEqual(1, chat_dso_search.find_dsos({'dso_type': 'GX', 'maglim': 5}, self.admin_id)['total'])

    def test_history_is_sanitized(self):
        history = chat_service.sanitize_history([
            {'role': 'system', 'content': 'evil'}, 'x', {'role': 'user', 'content': 5},
            {'role': 'user', 'content': 'a', 'extra': 1},
        ])
        self.assertEqual([{'role': 'user', 'content': 'a'}], history)

    def test_select_history(self):
        history = [{'role': 'tool', 'tool_name': 'x', 'content': 'rest of a cut turn'}]
        for i in range(12):
            history += [
                {'role': 'user', 'content': f'q{i}'},
                {'role': 'assistant', 'content': '', 'tool_calls': [{'function': {'name': 'x', 'arguments': {}}}]},
                {'role': 'tool', 'tool_name': 'x', 'content': 'result'},
                {'role': 'assistant', 'content': f'a{i}'},
                {'role': 'user', 'content': f'[The application: note {i}]'},
            ]
        selected = chat_service.select_history(history)
        self.assertEqual(['q2', 'a2', '[The application: note 2]', 'q3'],
                         [message['content'] for message in selected[:4]])
        self.assertEqual(3, len([message for message in selected if message['role'] == 'tool']))
        self.assertEqual(3, len([message for message in selected if message.get('tool_calls')]))
        self.assertEqual(history[-15:], selected[-15:])
        self.assertEqual([], chat_service.select_history(history[:1]))

    def test_older_turns_are_not_sent_to_the_model(self):
        self._login()
        history = [{'role': role, 'content': f'{role}{i}'} for i in range(15) for role in ('user', 'assistant')]
        self._send([[{'content': 'ok'}]], text='new', history=history)
        contents = [message['content'] for message in self.requests[0]['messages'][1:]]
        self.assertEqual(('user5', 'new', 21), (contents[0], contents[-1], len(contents)))

    def test_fit_messages(self):
        old = [{'role': 'user', 'content': 'old'}, {'role': 'assistant', 'content': 'x' * 3000}]
        last = [{'role': 'user', 'content': 'new'}, {'role': 'tool', 'tool_name': 'a', 'content': 'y' * 3000},
                {'role': 'tool', 'tool_name': 'b', 'content': 'z' * 500}]
        self.assertEqual(old + last, chat_service.fit_messages(old + last, 10000))
        self.assertEqual(last, chat_service.fit_messages(old + last, 4000))
        fitted = chat_service.fit_messages(old + last, 1500)
        self.assertEqual(['new', chat_service.OMITTED_RESULT, 'z' * 500], [message['content'] for message in fitted])

    def test_prompt(self):
        prompt = build_system_prompt(datetime(2026, 12, 29, 20, 0))
        self.assertIn('Dnes je úterý 2026-12-29', prompt)
        self.assertIn('sobota 2027-01-02', prompt)
        codes = [item.split('=')[1] for item in CONSTELLATIONS_CS.split(', ')]
        self.assertEqual(88, len(set(codes)))
        self.assertEqual(['Vir', 'Cyg', None], [normalize_constellation(name) for name in ('panna', 'Cyg', None)])


if __name__ == '__main__':
    unittest.main()
