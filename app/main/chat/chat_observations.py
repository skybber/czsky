"""Proposals of the chat which write into the observation log: observing sessions and their observations."""

from datetime import datetime, time, timedelta

from flask import current_app, url_for
from flask_babel import gettext as _

from app import db

SESSION_CREATE = 'observing_session.create'
LOG_UPSERT = 'observation_log.upsert'

MAX_OBSERVATIONS = 30
CONDITIONS = ('BAD', 'AVERAGE', 'GOOD')

_TEXT = {'type': 'string'}
_TIME = {'type': 'string', 'description': 'Local time HH:MM'}

# The chat has its own, simpler parameters: a night is one date and the times are HH:MM.
DEFINITIONS = {
    SESSION_CREATE: {
        'description': 'Create an observing session (Czech "pozorování"): a record of a real observing night in the '
                       'observation log. It is not a plan, for a plan use session_plan__create. '
                       'Observed objects can be logged in the same call using observations.',
        'parameters': {
            'type': 'object',
            'properties': {
                'date': {'type': 'string', 'description': 'Evening date of the night, YYYY-MM-DD'},
                'time_from': {**_TIME, 'description': 'Local time HH:MM, only if the user told it'},
                'time_to': {**_TIME, 'description': 'Local time HH:MM, only if the user told it'},
                'location_id': {'type': 'integer'},
                'location': {'type': 'string', 'description': 'Coordinates "lat,lon" if there is no location_id'},
                'title': _TEXT,
                'notes': _TEXT,
                'weather': _TEXT,
                'equipment': _TEXT,
                'sqm': {'type': 'number'},
                'faintest_star': {'type': 'number'},
                'seeing': {'type': 'string', 'enum': list(CONDITIONS)},
                'transparency': {'type': 'string', 'enum': list(CONDITIONS)},
                'observations': {
                    'type': 'array',
                    'items': {
                        'type': 'object',
                        'properties': {'query': {**_TEXT, 'description': 'Object name'}, 'notes': _TEXT},
                        'required': ['query'],
                    },
                },
            },
            'required': ['date'],
        },
    },
    LOG_UPSERT: {
        'description': 'Log an observation of one object into an existing observing session, or change its record '
                       'there. Without observing_session_id the active session is used. Get the ids of the equipment '
                       'from equipment__list.',
        'parameters': {
            'type': 'object',
            'properties': {
                'query': {**_TEXT, 'description': 'Object name'},
                'notes': {**_TEXT, 'description': 'What the user saw, in the words of the user'},
                'observing_session_id': {
                    'type': 'integer',
                    'description': 'Always set it when the user mentions a particular session',
                },
                'time': {**_TIME, 'description': 'Local time HH:MM, only if the user told it'},
                'telescope_id': {'type': 'integer'},
                'eyepiece_id': {'type': 'integer'},
                'filter_id': {'type': 'integer'},
            },
            'required': ['query'],
        },
    },
}


def _format_period(date_from, date_to):
    date_to_format = '%H:%M' if date_from.date() == date_to.date() else f'{date_to.day}. {date_to.month}. %H:%M'
    return f'{date_from.day}. {date_from.month}. {date_from:%Y %H:%M} – {date_to.strftime(date_to_format)}'


def _parse_date(value):
    try:
        return datetime.fromisoformat(str(value).strip()).date()
    except ValueError:
        raise ValueError('date must be YYYY-MM-DD')


def _parse_time(value, name):
    if value is None or not str(value).strip():
        return None
    try:
        return time.fromisoformat(str(value).strip()).replace(tzinfo=None)
    except ValueError:
        raise ValueError(f'{name} must be HH:MM')


def _parse_id(value, name):
    if value is None or value == '':
        return None
    if isinstance(value, bool) or not str(value).strip().isdigit():
        raise ValueError(f'{name} must be an integer')
    return int(value)


def _at_night(evening, value):
    """Times before noon belong to the morning after the evening."""
    return datetime.combine(evening if value.hour >= 12 else evening + timedelta(days=1), value)


def _get_dark_window(evening, location_id, position, user_id):
    """Dark part of the night as a default of the session times."""
    from .chat_tools import READ_SCOPES, call_mcp_tool

    try:
        night = call_mcp_tool('night.info', {'date': evening.isoformat(), 'location': location_id or position},
                              user_id, READ_SCOPES)
        window = night['darkWindow']
        return tuple(datetime.fromisoformat(window[key]).replace(tzinfo=None, second=0, microsecond=0)
                     for key in ('from', 'to'))
    except Exception as e:
        current_app.logger.warning('Dark window is not available: %s', e)
        return _at_night(evening, time(20)), _at_night(evening, time(2))


def _resolve_target(query):
    """Return (object id, label) of an object which can be logged, or None."""
    from app.commons.global_search_resolver import resolve_global_object
    from app.mcp.observation_log_payloads import _resolve_observation_target

    target, reason = _resolve_observation_target(
        app=current_app,
        object_id=None,
        query=query,
        parse_observation_object_id_func=None,
        resolve_global_object_func=resolve_global_object,
    )
    return None if reason is not None else target


def _resolve_observations(observations):
    """Return (observations to be logged, their labels, not found names)."""
    if observations is None:
        return [], [], []
    if not isinstance(observations, list) or len(observations) > MAX_OBSERVATIONS:
        raise ValueError(f'observations must be a list of at most {MAX_OBSERVATIONS} items')
    found, labels, not_found = {}, {}, []
    for observation in observations:
        if isinstance(observation, str):
            observation = {'query': observation}
        query = str((observation or {}).get('query') or '').strip()
        if not query:
            raise ValueError('Each observation must have query with the object name')
        target = _resolve_target(query)
        if target is None:
            not_found.append(query)
            continue
        object_id = target['objectId']
        notes = str(observation.get('notes') or '').strip()
        if object_id in found:
            # One object has one record in the session, do not lose the notes of the repeated one
            notes = '\n'.join(filter(None, (found[object_id]['notes'], notes)))
        else:
            labels[object_id] = query
        found[object_id] = {'object_id': object_id, 'query': labels[object_id], 'notes': notes}
    return list(found.values()), \
        [item['query'] + (f" – {item['notes']}" if item['notes'] else '') for item in found.values()], not_found


def build_session_proposal(arguments, user_id):
    from app.mcp.observing_session_payloads import parse_optional_enum, parse_optional_float, parse_optional_text
    from app.models import ObservingSession, Seeing, Transparency

    from .chat_tools import make_proposal, resolve_location

    evening = _parse_date(arguments.get('date'))
    time_from = _parse_time(arguments.get('time_from'), 'time_from')
    time_to = _parse_time(arguments.get('time_to'), 'time_to')
    location_id, position, location_label = resolve_location(arguments, user_id)

    if time_from and time_to:
        date_from, date_to = _at_night(evening, time_from), _at_night(evening, time_to)
    else:
        date_from, date_to = _get_dark_window(evening, location_id, position, user_id)
        date_from = _at_night(evening, time_from) if time_from else date_from
        date_to = _at_night(evening, time_to) if time_to else date_to
    if date_from >= date_to:
        raise ValueError('time_to must be after time_from')

    texts = {name: parse_optional_text(arguments.get(name), field_name=name)
             for name in ('notes', 'weather', 'equipment')}
    numbers = {name: parse_optional_float(arguments.get(name), field_name=name) for name in ('sqm', 'faintest_star')}
    seeing = parse_optional_enum(arguments.get('seeing'), field_name='seeing', enum_cls=Seeing, default=None)
    transparency = parse_optional_enum(arguments.get('transparency'), field_name='transparency',
                                       enum_cls=Transparency, default=None)

    title = str(arguments.get('title') or '').strip()[:128] \
        or f'{location_label} {evening.day}. {evening.month}. {evening.year}'
    now = datetime.now()
    is_active = evening == (now.date() if now.hour >= 12 else now.date() - timedelta(days=1)) or evening == now.date()

    with current_app.app_context():
        observations, labels, not_found = _resolve_observations(arguments.get('observations'))
        noon = datetime.combine(evening, time(12))
        same_night = ObservingSession.query.filter(
            ObservingSession.user_id == user_id,
            ObservingSession.date_from >= noon,
            ObservingSession.date_from < noon + timedelta(days=1),
        ).first()
        warning = _('There is already an observing session for this night: %(title)s', title=same_night.title) \
            if same_night else ''

    rows = [[_('Title'), title], [_('Date'), _format_period(date_from, date_to)], [_('Location'), location_label]]
    rows += [[label, str(value)] for label, value in (
        (_('Seeing'), seeing and seeing.loc_text()),
        (_('Transparency'), transparency and transparency.loc_text()),
        ('SQM', numbers['sqm']),
        (_('Faintest star'), numbers['faintest_star']),
        (_('Weather'), texts['weather']),
        (_('Equipment'), texts['equipment']),
        (_('Notes'), texts['notes']),
    ) if value is not None]
    if is_active:
        rows.append([_('Active'), _('Yes')])

    return make_proposal(
        name=SESSION_CREATE,
        arguments={
            'session': {
                'date_from': date_from.isoformat(), 'date_to': date_to.isoformat(), 'location_id': location_id,
                'location': position, 'title': title, 'is_active': is_active,
                'seeing': seeing and seeing.value, 'transparency': transparency and transparency.value,
                **texts, **numbers,
            },
            'observations': observations,
        },
        user_id=user_id,
        heading=_('Create observing session'),
        rows=rows,
        labels=labels,
        not_found=not_found,
        warning=warning,
    )


def _get_equipment_rows(arguments, user_id):
    from app.models import Eyepiece, Filter, Telescope

    rows, ids = [], {}
    for key, model, label in (('telescope_id', Telescope, _('Telescope')), ('eyepiece_id', Eyepiece, _('Eyepiece')),
                              ('filter_id', Filter, _('Filter'))):
        equipment_id = _parse_id(arguments.get(key), key)
        if equipment_id is None:
            continue
        item = model.query.filter(model.id == equipment_id, model.user_id == user_id,
                                  model.is_deleted.is_not(True)).first()
        if item is None:
            raise ValueError(f'{key} {equipment_id} not found, use equipment__list')
        ids[key] = equipment_id
        rows.append([label, item.name or str(equipment_id)])
    return rows, ids


def build_log_proposal(arguments, user_id):
    from app.mcp.observation_log_payloads import _find_observation_for_target
    from app.models import ObservingSession

    from .chat_tools import make_proposal

    query = str(arguments.get('query') or '').strip()
    if not query:
        raise ValueError('query must not be empty')
    session_id = _parse_id(arguments.get('observing_session_id'), 'observing_session_id')
    observed_at = _parse_time(arguments.get('time'), 'time')
    notes = str(arguments.get('notes') or '').strip() or None

    with current_app.app_context():
        criteria = {'id': session_id} if session_id is not None else {'is_active': True}
        session = ObservingSession.query.filter_by(user_id=user_id, **criteria).first()
        if session is None:
            raise ValueError('Observing session not found. Use observing_session__list to find it, or '
                             'observing_session__create with observations to create a new one.')
        if session.is_finished:
            raise ValueError(f'Observing session {session.id} is finished, it cannot be changed')
        target = _resolve_target(query)
        if target is None:
            raise ValueError(f'Object {query} was not found')

        rows = [[_('Object'), query], [_('Observing session'), session.title],
                [_('Date'), _format_period(session.date_from, session.date_to)]]
        values = {'object_id': target['objectId'], 'observing_session_id': session.id}
        if observed_at is not None:
            is_morning = observed_at.hour < 12 and session.date_from.hour >= 12
            day = session.date_from.date() + timedelta(days=1 if is_morning else 0)
            values['date_from'] = datetime.combine(day, observed_at).isoformat()
            rows.append([_('Time'), f'{observed_at:%H:%M}'])
        equipment_rows, equipment_ids = _get_equipment_rows(arguments, user_id)
        rows += equipment_rows
        values.update(equipment_ids)
        if notes:
            values['notes'] = notes
            rows.append([_('Notes'), notes])

        warning = ''
        existing = _find_observation_for_target(session, target['objectType'], target['targetId'])
        if existing is not None:
            if len(values) == 2:
                raise ValueError(f'{query} is already logged in this session and there is nothing to change')
            warning = _('The object is already logged in this session, the record will be changed.')
            if notes and (existing.notes or '').strip():
                warning += ' ' + _('Original notes will be replaced: %(notes)s', notes=existing.notes.strip())

    return make_proposal(
        name=LOG_UPSERT,
        arguments=values,
        user_id=user_id,
        heading=_('Log observation'),
        rows=rows,
        labels=[],
        not_found=[],
        warning=warning,
    )


def _get_result(message, session_id):
    return {
        'message': message,
        'url': url_for('main_observing_session.observing_session_info', observing_session_id=session_id),
        'link': _('Open observing session'),
        'subject': f'observing session id {session_id}',
    }


def execute_session_create(arguments, user_id):
    from .chat_tools import WRITE_SCOPES, ActionError, call_mcp_tool

    created = call_mcp_tool(SESSION_CREATE, arguments['session'], user_id, WRITE_SCOPES)
    if not created.get('created'):
        raise ActionError(_('The observing session was not created.') + f" ({created.get('reason')})")
    session_id = created['observingSessionId']
    message = _('Observing session created.')

    count, failed = 0, []
    for observation in arguments['observations']:
        try:
            result = call_mcp_tool(LOG_UPSERT, {
                'object_id': observation['object_id'],
                'observing_session_id': session_id,
                'notes': observation['notes'],
                'date_from': arguments['session']['date_from'],
            }, user_id, WRITE_SCOPES)
            is_logged = result.get('upserted')
        except Exception:
            # The session exists already, do not hide it behind an error
            current_app.logger.exception('Logging of an observation failed')
            db.session.rollback()
            is_logged = False
        if is_logged:
            count += 1
        else:
            failed.append(observation['query'])
    if count:
        message += ' ' + _('Observations logged: %(count)s.', count=count)
    if failed:
        message += ' ' + _('Not logged: %(names)s.', names=', '.join(failed))
    return _get_result(message, session_id)


def execute_log_upsert(arguments, user_id):
    from .chat_tools import WRITE_SCOPES, ActionError, call_mcp_tool

    result = call_mcp_tool(LOG_UPSERT, arguments, user_id, WRITE_SCOPES)
    if not result.get('upserted'):
        raise ActionError(_('The observation was not logged.') + f" ({result.get('reason')})")
    message = _('Observation logged.') if result.get('created') else _('Observation changed.')
    return _get_result(message, arguments['observing_session_id'])
