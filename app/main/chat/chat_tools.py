"""Tools of the chat: a selection of the MCP tools run in-process for the logged-in user.

The model never writes anything. Write tools only produce a proposal, a signed description of the action,
which is executed when the user confirms it in the chat window.
"""

import asyncio
import copy
import json
import secrets
import threading
from datetime import datetime

import redis
from flask import current_app, url_for
from flask_babel import gettext as _
from itsdangerous import BadSignature, URLSafeTimedSerializer

from app import db
from app.compat.flask_rq import get_connection
from app.mcp import app_context as mcp_app_context

from . import chat_dso_search, chat_object_info, chat_observations
from .chat_prompt import CONSTELLATION_NAMES, normalize_constellation

READ_TOOLS = (
    'object.info',
    'dso.find',
    'double_star.find',
    'visibility.get',
    'night.info',
    'comet.list_bright',
    'minor_planet.list_bright',
    'supernova.list_recent',
    'planet.positions',
    'wishlist.list',
    'observing_session.list',
    'observing_session.get',
    'observation_log.list',
    'equipment.list',
    'dso_list.progress',
    'observed.stats',
    'location.find',
    'session_plan.list',
    'session_plan.schedule',
)
WRITE_TOOLS = (
    'session_plan.create',
    'session_plan.add_items',
    'session_plan.remove_items',
    'observing_session.create',
    'observation_log.upsert',
)

READ_SCOPES = ['wishlist:read', 'dso:read', 'sessionplan:read', 'observationlog:read', 'observingsession:read',
               'location:read', 'equipment:read', 'observed:read']
WRITE_SCOPES = ['sessionplan:write', 'observingsession:write', 'observationlog:write']

_MOVING_OBJECT_LISTS = ('comet.list_bright', 'minor_planet.list_bright', 'supernova.list_recent')

ACTION_MAX_AGE = 3600
ACTION_SALT = 'chat-action'

MAX_LIST_ITEMS = 20
MAX_TEXT_LENGTH = 400
MAX_RESULT_LENGTH = 7000
MAX_PLAN_OBJECTS = 100

_SELECTION_DEFINITION = {
    'type': 'object',
    'description': 'Adds all objects matching the criteria, the application selects them. Always use it instead of '
                   'listing the names when the user wants objects of a list, a catalogue or the wishlist, '
                   'e.g. {"source": "Herschel400", "not_observed": true}.',
    'properties': {
        'source': {'type': 'string', 'description': 'WL, M, NGC... or a name of an observing list'},
        'not_observed': {'type': 'boolean'},
        'dso_type': {'type': 'string', 'enum': ['GX', 'GC', 'OC', 'BN', 'PN']},
        'maglim': {'type': 'number'},
        'constellation': {'type': 'string'},
        'min_altitude': {'type': 'number'},
        'max_results': {'type': 'integer', 'description': 'Only the brightest ones'},
        'include_not_visible': {'type': 'boolean',
                                'description': 'Also objects not visible that night, default false'},
    },
}

# Tools with own parameters, simpler than those of the MCP server
CUSTOM_DEFINITIONS = {
    **chat_object_info.DEFINITIONS,
    **chat_dso_search.DEFINITIONS,
    **chat_observations.DEFINITIONS,
    'session_plan.create': {
        'description': 'Create session plan (Czech "plán pozorování"): a list of objects to observe in the future.',
        'parameters': {
            'type': 'object',
            'properties': {
                'date': {'type': 'string', 'description': 'Evening date of the night, YYYY-MM-DD'},
                'location_id': {'type': 'integer'},
                'location': {'type': 'string', 'description': 'Coordinates "lat,lon" if there is no location_id'},
                'title': {'type': 'string'},
                'queries': {'type': 'array', 'items': {'type': 'string'},
                            'description': 'Names of objects to add to the new plan'},
                'selection': _SELECTION_DEFINITION,
            },
            'required': ['date'],
        },
    },
    'session_plan.add_items': {
        'description': 'Add objects to an existing session plan, by names (queries) or by criteria (selection).',
        'parameters': {
            'type': 'object',
            'properties': {
                'session_plan_id': {'type': 'integer'},
                'queries': {'type': 'array', 'items': {'type': 'string'}, 'description': 'Names of objects'},
                'selection': _SELECTION_DEFINITION,
            },
            'required': ['session_plan_id'],
        },
    },
}

_mcp_server = None
_mcp_tools = None
_mcp_lock = threading.Lock()
_used_actions = set()


class ActionError(Exception):
    """The confirmed action cannot be executed, the message is shown to the user."""


def _get_mcp_server():
    global _mcp_server, _mcp_tools
    with _mcp_lock:
        if _mcp_server is None:
            from app.mcp.server import build_mcp_server
            server = build_mcp_server()
            _mcp_tools = {tool.name: tool for tool in asyncio.run(server.list_tools())}
            _mcp_server = server
    return _mcp_server


def _to_model_name(name):
    # Function names of the models must not contain dots
    return name.replace('.', '__')


def _from_model_name(name):
    name = str(name).replace('__', '.')
    # Smaller models sometimes write a single underscore instead of the separator
    for known in READ_TOOLS + WRITE_TOOLS:
        if name in (known, known.replace('.', '_')):
            return known
    return None


def get_tool_definitions():
    """Definitions of the chat tools for the model. The user identity is not a parameter there."""
    _get_mcp_server()
    definitions = []
    for name in READ_TOOLS + WRITE_TOOLS:
        custom = CUSTOM_DEFINITIONS.get(name)
        if custom:
            schema, description = copy.deepcopy(custom['parameters']), custom['description']
            if name == chat_dso_search.DSO_FIND:
                schema['properties']['source']['description'] = chat_dso_search.get_source_description()
        else:
            schema, description = copy.deepcopy(_mcp_tools[name].inputSchema), _mcp_tools[name].description
            schema.get('properties', {}).pop('user_id', None)
        if name in WRITE_TOOLS:
            description += ' Nothing is written until the user confirms the proposal in the application.'
        definitions.append({
            'type': 'function',
            'function': {'name': _to_model_name(name), 'description': description, 'parameters': schema},
        })
    return definitions


def call_mcp_tool(name, arguments, user_id, scopes):
    from mcp.server.auth.middleware.auth_context import auth_context_var
    from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
    from mcp.server.auth.provider import AccessToken

    server = _get_mcp_server()
    mcp_app_context.use_app(current_app._get_current_object())
    arguments = {key: value for key, value in arguments.items() if key != 'user_id'}

    access_token = AccessToken(token='chat', client_id=f'user:{user_id}', scopes=scopes)
    reset_token = auth_context_var.set(AuthenticatedUser(access_token))
    try:
        result = asyncio.run(server.call_tool(name, arguments))
    finally:
        auth_context_var.reset(reset_token)

    if isinstance(result, tuple):
        return result[1]
    return json.loads(result[0].text)


# Of no use for the answers, some of them confuse the model (positions of labels in radians, image URLs)
_HIDDEN_KEYS = ('image', 'label_ra', 'label_dec', 'defaultTelescopeId', 'byObjectType')
_TYPE_NAMES = {
    'GX': 'galaxie', 'GC': 'kulová hvězdokupa', 'OC': 'otevřená hvězdokupa', 'BN': 'mlhovina', 'DN': 'temná mlhovina',
    'PN': 'planetární mlhovina', 'GALCL': 'kupa galaxií', 'AST': 'asterismus', 'QSO': 'kvasar', 'STARS': 'skupina hvězd',
}


def _make_readable(value):
    """Data prepared so that the model does not have to translate or convert them, it makes mistakes there."""
    value = {key: item for key, item in value.items() if key not in _HIDDEN_KEYS}
    for key in ('type', 'objectType', 'classification'):
        if isinstance(value.get(key), str):
            value[key] = _TYPE_NAMES.get(value[key], value[key])
    if isinstance(value.get('dsoByType'), dict):
        counts = value['dsoByType']
        value['dsoByType'] = {
            **{_TYPE_NAMES[key]: count for key, count in counts.items() if key in _TYPE_NAMES},
            **_count_other_types(counts),
        }
    code = value.get('constellation')
    if isinstance(code, str) and code in CONSTELLATION_NAMES:
        value['constellation'] = f'{CONSTELLATION_NAMES[code]} ({code})'
        value.pop('constellation_name', None)
        value.pop('constellationName', None)
    if isinstance(value.get('raDeg'), (int, float)) and isinstance(value.get('decDeg'), (int, float)):
        minutes = round(value.pop('raDeg') * 4)
        arcminutes = round(abs(value['decDeg']) * 60)
        sign = '-' if value.pop('decDeg') < 0 else '+'
        value['ra'] = f'{minutes // 60 % 24}h {minutes % 60:02}m'
        value['dec'] = f"{sign}{arcminutes // 60}° {arcminutes % 60:02}'"
    elif 'ra_str' in value and 'dec_str' in value:
        # Radians
        value.pop('ra', None)
        value.pop('dec', None)
    return value


def _count_other_types(counts):
    other = sum(count for key, count in counts.items() if key not in _TYPE_NAMES)
    return {'jiné': other} if other else {}


def compact_result(value):
    """Drop empty values and shorten long lists and texts, the context of the model is small."""
    if isinstance(value, dict):
        if isinstance(value.get('illumination'), (int, float)):
            # The model reads a fraction like 0.589 as 0.6 %
            value = {**value, 'illuminationPercent': round(value['illumination'] * 100)}
            del value['illumination']
        value = _make_readable(value)
        compacted = {key: compact_result(item) for key, item in value.items()}
        return {key: item for key, item in compacted.items() if item is not None and item != '' and item != {}}
    if isinstance(value, (list, tuple)):
        items = [compact_result(item) for item in value[:MAX_LIST_ITEMS]]
        if len(value) > MAX_LIST_ITEMS:
            items.append(f'... {len(value) - MAX_LIST_ITEMS} more items not shown')
        return items
    if isinstance(value, float):
        return round(value, 4)
    if isinstance(value, str) and len(value) > MAX_TEXT_LENGTH:
        return value[:MAX_TEXT_LENGTH] + '...'
    return value


def _dump_result(value):
    text = json.dumps(compact_result(value), ensure_ascii=False, separators=(',', ':'), default=str)
    if len(text) > MAX_RESULT_LENGTH:
        text = text[:MAX_RESULT_LENGTH] + '... (truncated)'
    return text


def _dump_object_info(data, texts):
    """The texts are kept whole, they are what the user asks for."""
    data = compact_result(data)
    data['texts'] = texts or 'No texts about this object, its history and physics are not known here.'
    return json.dumps(data, ensure_ascii=False, separators=(',', ':'), default=str)


def run_tool(model_name, arguments, user_id):
    """Run a tool requested by the model.

    Returns (text for the model, proposal or None). Errors are returned to the model, it can correct the call.
    """
    name = _from_model_name(model_name)
    if name is None:
        return json.dumps({'error': f'Unknown tool {model_name}'}), None
    if not isinstance(arguments, dict):
        return json.dumps({'error': 'Arguments must be an object'}), None
    if 'constellation' in arguments:
        arguments = {**arguments, 'constellation': normalize_constellation(arguments['constellation'])}
    try:
        if name in WRITE_TOOLS:
            proposal = _build_proposal(name, arguments, user_id)
            return json.dumps({
                'status': 'waiting_for_user_confirmation',
                'note': 'Nothing has been written yet. The application shows the proposal with a confirm button. '
                        'Tell the user briefly to check and confirm it. Do not claim it is done.',
                'objectCount': len(proposal['objects']),
                'details': ', '.join(f'{row[0]}: {row[1]}' for row in proposal['rows']),
                'notFound': proposal['not_found'],
            }, ensure_ascii=False), proposal
        result = _run_read_tool(name, arguments, user_id)
        return result if isinstance(result, str) else _dump_result(result), None
    except Exception as e:
        current_app.logger.warning('Chat tool %s failed: %s', name, e)
        return json.dumps({'error': str(e)[:500]}, ensure_ascii=False), None


def _run_read_tool(name, arguments, user_id):
    if name == chat_object_info.OBJECT_INFO:
        arguments = {**arguments, 'query': normalize_constellation(arguments.get('query'))}
        data, texts = chat_object_info.get_object_info(arguments)
        return _dump_object_info(data, texts)

    if name in _MOVING_OBJECT_LISTS and not arguments.get('location'):
        # With a location they return the visibility, without it the model guesses it
        from app.mcp.astro_common import find_default_location
        with current_app.app_context():
            location = find_default_location(user_id)
            if location is not None:
                arguments = {**arguments, 'location': location.id}

    def run(tool_arguments):
        if name == chat_dso_search.DSO_FIND:
            return chat_dso_search.find_dsos(tool_arguments, user_id)
        if name == chat_dso_search.DOUBLE_STAR_FIND:
            return chat_dso_search.find_double_stars(tool_arguments, user_id)
        return call_mcp_tool(name, tool_arguments, user_id, READ_SCOPES)

    result = run(arguments)
    if result.get('reason') == 'location_ambiguous' and result.get('candidates'):
        # "Brno" has several locations, the sky is the same in all of them
        location = result['candidates'][0]
        result = {**run({**arguments, 'location': location['locationId']}),
                  'note': f"More locations match, {location['locationName']} was used. Tell it to the user."}
    return result


def _parse_queries(queries, required):
    if queries is None and not required:
        return []
    if not isinstance(queries, list) or not all(isinstance(query, str) for query in queries):
        raise ValueError('queries must be a list of object names')
    queries = list(dict.fromkeys(query.strip() for query in queries if query.strip()))
    if required and not queries:
        raise ValueError('queries must not be empty')
    if len(queries) > MAX_PLAN_OBJECTS:
        raise ValueError(f'queries must contain at most {MAX_PLAN_OBJECTS} items')
    return queries


def _resolve_objects(queries, user_id):
    """Return (found queries, their labels, not found queries)."""
    found, labels, not_found = [], [], []
    if queries:
        for entry in call_mcp_tool('resolve_sky_objects', {'queries': queries}, user_id, READ_SCOPES)['results']:
            if not entry['found']:
                not_found.append(entry['query'])
                continue
            title = (entry['result'] or {}).get('title')
            found.append(entry['query'])
            is_same = not title or title.replace(' ', '').casefold() == entry['query'].replace(' ', '').casefold()
            labels.append(entry['query'] if is_same else f"{entry['query']} ({title})")
    return found, labels, not_found


def _select_objects(selection, evening, location, user_id):
    """Names of the objects matching the criteria and a row describing the selection for the user."""
    if not selection:
        return [], []
    if not isinstance(selection, dict):
        raise ValueError('selection must be an object with criteria')
    criteria = {key: value for key, value in selection.items() if key not in ('date', 'location')}
    if 'constellation' in criteria:
        criteria['constellation'] = normalize_constellation(criteria['constellation'])
    if not any(criteria.get(key) for key in ('source', 'dso_type', 'constellation', 'maglim')):
        raise ValueError('selection needs source, dso_type, constellation or maglim')
    limit = max(1, min(int(criteria.pop('max_results', None) or MAX_PLAN_OBJECTS), MAX_PLAN_OBJECTS))

    matching = chat_dso_search.find_dsos(criteria, user_id, limit)
    found = matching
    if not criteria.get('include_not_visible'):
        found = chat_dso_search.find_dsos({**criteria, 'date': evening.isoformat(), 'location': location}, user_id, limit)
    names = [item['name'] for item in found['results']]
    if not names:
        raise ValueError(f"No object to add: {matching['total']} objects match, {found['total']} of them are visible")
    description = _('%(count)s of %(total)s matching objects', count=len(names), total=matching['total'])
    if found is not matching:
        description += ', ' + _('visible that night: %(count)s', count=found['total'])
    return names, [[_('Selected'), description]]


def _format_date(value):
    return f'{value.day}. {value.month}. {value.year}'


def _build_proposal(name, arguments, user_id):
    if name == 'session_plan.create':
        return _build_create_proposal(arguments, user_id)
    if name == chat_observations.SESSION_CREATE:
        return chat_observations.build_session_proposal(arguments, user_id)
    if name == chat_observations.LOG_UPSERT:
        return chat_observations.build_log_proposal(arguments, user_id)
    return _build_items_proposal(name, arguments, user_id)


def resolve_location(arguments, user_id):
    """Return (location id, coordinates, label), one of the first two is None."""
    from app.mcp.session_plan_payloads import _resolve_location_for_session_plan_create
    from app.models import Location

    with current_app.app_context():
        location_id, position, reason, candidates = _resolve_location_for_session_plan_create(
            resolved_user_id=user_id,
            location_id=arguments.get('location_id'),
            location_name=arguments.get('location_name'),
            location=arguments.get('location'),
        )
        if reason is not None:
            raise ValueError(f'{reason}, candidates: {json.dumps(candidates, ensure_ascii=False)}')
        return location_id, position, db.session.get(Location, location_id).name if location_id else position


def _build_create_proposal(arguments, user_id):
    from app.mcp.session_plan_payloads import parse_for_date

    for_date = parse_for_date(arguments.get('date') or arguments.get('for_date'))
    if for_date.date() < datetime.now().date():
        raise ValueError(f'date {for_date.date()} is in the past')

    location_id, position, location_label = resolve_location(arguments, user_id)
    selected, selection_rows = _select_objects(arguments.get('selection'), for_date.date(), location_id or position, user_id)
    queries, labels, not_found = _resolve_objects(
        _parse_queries((arguments.get('queries') or []) + selected, False), user_id)
    title = str(arguments.get('title') or '').strip()[:128] or _('Observation') + ' ' + _format_date(for_date)

    return make_proposal(
        name='session_plan.create',
        arguments={
            'for_date': for_date.date().isoformat(),
            'location_id': location_id,
            'location': position,
            'title': title,
            'queries': queries,
        },
        user_id=user_id,
        heading=_('Create session plan'),
        rows=[[_('Title'), title], [_('Date'), _format_date(for_date)], [_('Location'), location_label], *selection_rows],
        labels=labels,
        not_found=not_found,
    )


def _build_items_proposal(name, arguments, user_id):
    from app.models import SessionPlan

    plan_id = arguments.get('session_plan_id')
    if isinstance(plan_id, str) and plan_id.strip().isdigit():
        plan_id = int(plan_id)
    if isinstance(plan_id, bool) or not isinstance(plan_id, int):
        raise ValueError('session_plan_id must be an integer, use session_plan__list to find it')

    with current_app.app_context():
        plan = SessionPlan.query.filter_by(id=plan_id, user_id=user_id, is_archived=False).first()
        if plan is None:
            raise ValueError(f'Session plan {plan_id} not found, use session_plan__list to find it')
        plan_title, plan_date = plan.title, plan.for_date
        plan_location = plan.location_id or plan.location_position

    selected, selection_rows = [], []
    if name == 'session_plan.add_items':
        selected, selection_rows = _select_objects(arguments.get('selection'), plan_date.date(), plan_location, user_id)
    queries, labels, not_found = _resolve_objects(
        _parse_queries((arguments.get('queries') or []) + selected, True), user_id)
    if not queries:
        raise ValueError(f'No object was found: {", ".join(not_found)}')

    is_adding = name == 'session_plan.add_items'
    return make_proposal(
        name=name,
        arguments={'session_plan_id': plan_id, 'queries': queries},
        user_id=user_id,
        heading=_('Add to session plan') if is_adding else _('Remove from session plan'),
        rows=[[_('Session plan'), plan_title], [_('Date'), _format_date(plan_date)], *selection_rows],
        labels=labels,
        not_found=not_found,
    )


def _get_serializer():
    return URLSafeTimedSerializer(current_app.config['SECRET_KEY'], salt=ACTION_SALT)


def make_proposal(name, arguments, user_id, heading, rows, labels, not_found, warning=''):
    token = _get_serializer().dumps({
        'user': user_id,
        'name': name,
        'args': arguments,
        'nonce': secrets.token_urlsafe(12),
    })
    return {'token': token, 'heading': heading, 'rows': rows, 'objects': labels, 'not_found': not_found,
            'warning': warning}


def _claim_action(nonce):
    """True for the first use of the action only, a repeated click must not create a second plan."""
    try:
        return bool(get_connection().set('chat-action:' + nonce, 1, nx=True, ex=ACTION_MAX_AGE))
    except redis.RedisError as e:
        current_app.logger.warning('Redis is not available, chat actions are tracked per process: %s', e)
    with _mcp_lock:
        if nonce in _used_actions:
            return False
        _used_actions.add(nonce)
        return True


def execute_action(token, user_id):
    """Execute a proposal confirmed by the user, return the description of what was really done."""
    try:
        action = _get_serializer().loads(token, max_age=ACTION_MAX_AGE)
    except BadSignature:
        raise ActionError(_('The proposal is not valid any more, ask for it again.'))
    if action['user'] != user_id or action['name'] not in WRITE_TOOLS:
        raise ActionError(_('The proposal is not valid any more, ask for it again.'))
    if not _claim_action(action['nonce']):
        raise ActionError(_('The proposal has already been used.'))

    name, arguments = action['name'], dict(action['args'])
    if name == chat_observations.SESSION_CREATE:
        result = chat_observations.execute_session_create(arguments, user_id)
    elif name == chat_observations.LOG_UPSERT:
        result = chat_observations.execute_log_upsert(arguments, user_id)
    else:
        result = _execute_plan_action(name, arguments, user_id)
    subject = result.pop('subject')
    result['history'] = f"[The application: the user confirmed the proposal, {subject}. {result['message']}]"
    return result


def _execute_plan_action(name, arguments, user_id):
    if name == 'session_plan.create':
        queries = arguments.pop('queries')
        created = call_mcp_tool(name, arguments, user_id, WRITE_SCOPES)
        if not created.get('created'):
            raise ActionError(_('The session plan was not created.') + f" ({created.get('reason')})")
        plan_id = created['sessionPlanId']
        message = _('Session plan created.')
        if queries:
            name, arguments = 'session_plan.add_items', {'session_plan_id': plan_id, 'queries': queries}
        else:
            name = None
    else:
        plan_id = arguments['session_plan_id']
        message = ''

    failed = []
    if name:
        done_key = 'added' if name == 'session_plan.add_items' else 'removed'
        try:
            result = call_mcp_tool(name, arguments, user_id, WRITE_SCOPES)
        except Exception:
            if not message:
                raise
            # The plan exists already, do not hide it behind an error
            current_app.logger.exception('Adding objects to the new session plan failed')
            result = {'results': [{'query': query} for query in arguments['queries']]}
        done = [entry['query'] for entry in result['results'] if entry.get(done_key)]
        failed = [entry['query'] for entry in result['results'] if not entry.get(done_key)]
        text = _('Objects added: %(count)s.', count=len(done)) if done_key == 'added' \
            else _('Objects removed: %(count)s.', count=len(done))
        message = (message + ' ' + text).strip()
    if failed:
        message += ' ' + _('Skipped (already there or not found): %(names)s.', names=', '.join(failed))

    return {
        'message': message,
        'url': url_for('main_sessionplan.session_plan_info', session_plan_id=plan_id),
        'link': _('Open session plan'),
        'subject': f'session plan id {plan_id}',
    }
