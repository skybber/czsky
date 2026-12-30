"""Everything the database knows about one object, including the whole texts about its history and physics."""

import math
import re

from flask import current_app
from sqlalchemy import or_

OBJECT_INFO = 'object.info'

DEFINITIONS = {
    OBJECT_INFO: {
        'description': 'Everything known about one object (DSO, star, double star, constellation, planet, comet, '
                       'minor planet): type, magnitude, size, distance, redshift, spectral type, orbit, and texts '
                       'about its discovery and history, physical nature and appearance in telescopes. '
                       'Use it for questions like who discovered it, how far it is, what it is.',
        'parameters': {
            'type': 'object',
            'properties': {
                'query': {'type': 'string', 'description': 'Name of the object, e.g. M31, NGC 891, Albireo'},
            },
            'required': ['query'],
        },
    },
}

MAX_TEXT_LENGTH = 4000
MAX_APERTURE_TEXTS = 4
# 20 arcseconds in radians
SAME_STAR_RADIUS = 1e-4

# Config key of the author, language, name of the source for the user
_SOURCES = (
    ('EDITOR_USER_NAME_CS', 'cs', 'popis CzSkY'),
    ('EDITOR_USER_NAME_EN', 'en', 'anglický popis CzSkY'),
    ('EDITOR_USER_NAME_WIKIPEDIA', 'cs', 'Wikipedie'),
    ('EDITOR_USER_NAME_WIKIPEDIA', 'en', 'Wikipedie anglicky'),
)

_HTML_BLOCK = re.compile(r'<figure.*?</figure>', re.DOTALL)
_HTML_TAG = re.compile(r'<[^>\n]+>')
_IMAGE = re.compile(r'!\[[^\]]*\]\([^)]*\)')
_LINK = re.compile(r'\[([^\]]+)\]\([^)]*\)')


def clean_text(text):
    """Plain text of a description in Markdown."""
    text = _IMAGE.sub('', _HTML_BLOCK.sub('', text or ''))
    text = _HTML_TAG.sub('', _LINK.sub(r'\1', text))
    text = re.sub(r'\s*\n\s*', '\n', text.replace('\r', '')).strip()
    if len(text) > MAX_TEXT_LENGTH:
        text = text[:MAX_TEXT_LENGTH].rsplit(' ', 1)[0] + '... (shortened)'
    return text


def _get_authors():
    from app.models import User

    names = {current_app.config.get(key) for key, _, _ in _SOURCES} - {None, ''}
    return {user.user_name: user.id for user in User.query.filter(User.user_name.in_(names))}


def _select_texts(rows, preferred_ids=()):
    """One text from each source. rows have user_id, lang_code and text, preferred_ids are ordered object ids."""
    authors = _get_authors()
    texts = []
    for key, lang_code, source in _SOURCES:
        user_id = authors.get(current_app.config.get(key))
        if user_id is None:
            continue
        if source == 'Wikipedie anglicky' and any(item['source'] == 'Wikipedie' for item in texts):
            continue
        candidates = [row for row in rows if row.user_id == user_id and row.lang_code == lang_code]
        if preferred_ids:
            candidates.sort(key=lambda row: preferred_ids.index(row.dso_id))
        text = next(filter(None, (clean_text(row.text) for row in candidates)), None)
        if text:
            texts.append({'source': source, 'text': text})
    return texts


def _get_dso_texts(dso):
    from app.models import DeepskyObject, UserDsoDescription

    # The texts can belong to another designation of the same object
    master_id = dso.master_id or dso.id
    others = [row.id for row in DeepskyObject.query.filter_by(master_id=master_id).with_entities(DeepskyObject.id)]
    dso_ids = list(dict.fromkeys([dso.id, master_id, *others]))
    return _select_texts(UserDsoDescription.query.filter(UserDsoDescription.dso_id.in_(dso_ids)).all(), dso_ids)


def _get_star_ids(double_star):
    """The linked star and those at the same position, the link is often missing or leads to the other component."""
    from app.models import Star

    linked_ids = [double_star.star_id] if double_star.star_id else []
    ra, dec = double_star.ra_first, double_star.dec_first
    if ra is None or dec is None:
        return linked_ids
    ra_tolerance = SAME_STAR_RADIUS / max(math.cos(dec), 0.01)
    rows = Star.query.filter(Star.ra.between(ra - ra_tolerance, ra + ra_tolerance),
                             Star.dec.between(dec - SAME_STAR_RADIUS, dec + SAME_STAR_RADIUS)).with_entities(Star.id)
    return linked_ids + [row.id for row in rows]


def _get_texts(object_type, item):
    from app.models import UserConsDescription, UserStarDescription

    if object_type == 'dso':
        return _get_dso_texts(item)
    if object_type == 'constellation':
        return _select_texts(UserConsDescription.query.filter_by(constellation_id=item.id).all())
    if object_type in ('star', 'double_star'):
        star_ids = [item.id] if object_type == 'star' else _get_star_ids(item)
        criteria = [UserStarDescription.star_id.in_(star_ids)]
        if object_type == 'double_star':
            criteria.append(UserStarDescription.double_star_id == item.id)
        return _select_texts(UserStarDescription.query.filter(or_(*criteria)).all())
    return []


def format_distance(light_years):
    for limit, unit in ((1e9, 'miliardy'), (1e6, 'milionu'), (1e3, 'tisíce')):
        if light_years >= limit:
            return f'{light_years / limit:.3g} {unit} světelných let'.replace('.', ',')
    return f'{light_years:.3g} světelných let'.replace('.', ',')


def get_object_info(arguments):
    """Return (data, texts), the texts must not be shortened with the data."""
    from app.commons.global_search_resolver import resolve_global_object
    from app.commons.mcp_sky_object_formatters import format_resolved_object

    query = str(arguments.get('query') or '').strip()
    if not query:
        raise ValueError('query must not be empty')

    # The search and the descriptions depend on the language of the request
    with current_app.test_request_context('/', headers={'Host': 'localhost'}):
        resolved = resolve_global_object(query)
        if not resolved:
            return {'query': query, 'found': False}, []
        data = format_resolved_object(query, resolved)
        texts = _get_texts(resolved['object_type'], resolved['object'])

    details = data.get('details') or {}
    details.pop('editor_description', None)
    if texts:
        details.pop('description', None)
    if details.get('distance'):
        details['distance'] = format_distance(details['distance'])
    if details.get('aperture_descriptions'):
        details['aperture_descriptions'] = details['aperture_descriptions'][:MAX_APERTURE_TEXTS]
    return {'found': True, **data}, texts
