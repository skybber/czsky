"""Search of deep-sky objects and double stars for the chat.

Unlike the tools of the MCP server it can tell what is visible on a given night without a session plan. The model
would have to ask for the visibility of each object otherwise.
"""

import re
from datetime import timedelta

import numpy as np
from flask import current_app
from sqlalchemy import and_, or_

from app import db

DSO_FIND = 'dso.find'
DOUBLE_STAR_FIND = 'double_star.find'

DEFAULT_MIN_ALTITUDE = 20
DEFAULT_RESULTS = 12
MAX_RESULTS = 20
SAMPLE_MINUTES = 20
# The catalogues use 100 for an unknown magnitude
UNKNOWN_MAG = 90

# Suggestions for a night without a source: too large or sparse groups are not a target for a telescope
MAX_SUGGESTED_SIZE_ARCSEC = 90 * 60
# The magnitude of these is wrong in the source catalogue, e.g. PGC 33611 with 1.3 mag
WRONG_GALAXY_MAG = 11
WRONG_GALAXY_SIZE_ARCSEC = 60
# Suggested double stars, unless the parameters say otherwise: easy for a small telescope
SUGGESTED_DOUBLE_STARS = {'mag_max': 8, 'separation_min': 2, 'separation_max': 120, 'delta_mag_max': 3}

SOURCE_DESCRIPTION = 'WL = wishlist of the user, M = Messier, NGC, IC... or a name of an observing list; ' \
                     'omit for all objects.'

_NIGHT_PARAMETERS = {
    'date': {'type': 'string', 'description': 'Evening date of the night, YYYY-MM-DD'},
    'location': {'type': 'string', 'description': 'Location id or "lat,lon", used with date'},
    'min_altitude': {'type': 'number', 'description': 'Minimal altitude in degrees, default 20'},
    'max_results': {'type': 'integer', 'description': 'Default 12, at most 20'},
    'sort': {'type': 'string', 'enum': ['brightness', 'altitude'],
             'description': 'altitude = the highest in the sky first, used with date; default brightness'},
}

DEFINITIONS = {
    DSO_FIND: {
        'description': 'Find deep-sky objects, brightest first. With date it returns only objects well visible in the '
                       'dark part of that night, with the best time and altitude, so visibility__get is not needed. '
                       'Always set date when suggesting objects to observe.',
        'parameters': {
            'type': 'object',
            'properties': {
                'dso_type': {'type': 'string', 'enum': ['GX', 'GC', 'OC', 'BN', 'PN'],
                             'description': 'Galaxy, globular cluster, open cluster, nebula, planetary nebula'},
                'maglim': {'type': 'number', 'description': 'Faintest magnitude'},
                'constellation': {'type': 'string', 'description': 'IAU code, e.g. Ori'},
                'source': {'type': 'string', 'description': SOURCE_DESCRIPTION},
                'not_observed': {'type': 'boolean', 'description': 'Only objects not observed by the user yet'},
                **_NIGHT_PARAMETERS,
            },
        },
    },
    DOUBLE_STAR_FIND: {
        'description': 'Find double stars, brightest first. With date it returns only those well visible in the dark '
                       'part of that night, with the best time and altitude; without other parameters it suggests '
                       'pairs easy for a small telescope.',
        'parameters': {
            'type': 'object',
            'properties': {
                'constellation': {'type': 'string', 'description': 'IAU code, e.g. Cyg'},
                'mag_max': {'type': 'number', 'description': 'Faintest magnitude of both components'},
                'delta_mag_max': {'type': 'number'},
                'separation_min': {'type': 'number', 'description': 'Arcseconds'},
                'separation_max': {'type': 'number', 'description': 'Arcseconds'},
                'not_observed': {'type': 'boolean', 'description': 'Only objects not observed by the user yet'},
                **_NIGHT_PARAMETERS,
            },
        },
    },
}


def _filter_constellation(query, column, value):
    from app.models import Constellation

    if not value:
        return query
    name = str(value).strip()
    constellation = Constellation.get_constellation_by_iau_code(name) \
        or next((item for item in Constellation.get_all() if item.name.casefold() == name.casefold()), None)
    if constellation is None:
        raise ValueError(f'Unknown constellation {name}, use the IAU code')
    return query.filter(column == constellation.id)


def _get_iau_code(constellation_id):
    from app.models import Constellation

    constellation = Constellation.get_constellation_by_id(constellation_id) if constellation_id else None
    return constellation.iau_code if constellation else None


def get_source_description():
    """Description of the source parameter with the observing lists which are in the database."""
    from app.models import DsoList

    names = [dso_list.long_name or dso_list.name
             for dso_list in DsoList.query.filter(DsoList.hidden.is_not(True)).order_by(DsoList.id)]
    return SOURCE_DESCRIPTION + (f' Observing lists: {", ".join(names)}.' if names else '')


def _normalize_name(name):
    return re.sub(r'[^a-z0-9]', '', (name or '').casefold())


def _find_dso_list_id(source):
    from app.models import DsoList

    key = _normalize_name(source)
    lists = DsoList.query.filter(DsoList.hidden.is_not(True)).order_by(DsoList.id).all()
    names = [(dso_list.id, _normalize_name(name)) for dso_list in lists for name in (dso_list.name, dso_list.long_name)]
    exact = {list_id for list_id, name in names if key and name == key}
    similar = exact or {list_id for list_id, name in names if len(key) >= 3 and name and (key in name or name in key)}
    if len(similar) != 1:
        available = ', '.join(dso_list.long_name or dso_list.name for dso_list in lists)
        raise ValueError(f'Unknown source {source}. Use WL, a catalogue code like M or NGC, or a list: {available}')
    return similar.pop()


def _build_dso_query(arguments, user_id):
    from app.models import (
        Catalogue,
        DeepskyObject,
        DsoListItem,
        ObservedList,
        ObservedListItem,
        WishList,
        WishListItem,
    )

    source = str(arguments.get('source') or arguments.get('obj_source') or '').strip()
    catalogue_id = Catalogue.get_catalogue_id_by_cat_code(source) if source else None
    is_list = bool(source) and source.upper() != 'WL' and not catalogue_id

    query = DeepskyObject.query.filter(~and_(
        DeepskyObject.type == 'GX',
        DeepskyObject.mag < WRONG_GALAXY_MAG,
        db.func.coalesce(DeepskyObject.major_axis, 0) < WRONG_GALAXY_SIZE_ARCSEC,
    ))
    if not is_list or arguments.get('maglim') is not None:
        # Objects of a list are wanted even if their magnitude is not known
        query = query.filter(DeepskyObject.mag < UNKNOWN_MAG)

    if source.upper() == 'WL':
        wished = db.session.query(WishListItem.dso_id).join(WishListItem.wish_list) \
            .filter(WishList.user_id == user_id, WishListItem.dso_id.is_not(None))
        query = query.filter(DeepskyObject.id.in_(wished))
    elif is_list:
        listed = db.session.query(DsoListItem.dso_id).filter(DsoListItem.dso_list_id == _find_dso_list_id(source))
        query = query.filter(DeepskyObject.id.in_(listed))
    elif catalogue_id:
        query = query.filter(DeepskyObject.catalogue_id == catalogue_id)
    else:
        # Other designations of the same object are not listed
        query = query.filter(DeepskyObject.master_id.is_(None))
        if arguments.get('date'):
            query = query.filter(or_(
                DeepskyObject.catalogue_id == Catalogue.get_catalogue_id_by_cat_code('M'),
                db.func.coalesce(DeepskyObject.major_axis, 0) <= MAX_SUGGESTED_SIZE_ARCSEC,
            ))

    dso_type = arguments.get('dso_type')
    if dso_type:
        if dso_type not in DEFINITIONS[DSO_FIND]['parameters']['properties']['dso_type']['enum']:
            raise ValueError('dso_type must be one of GX, GC, OC, BN, PN')
        query = query.filter(DeepskyObject.type == dso_type)
    if arguments.get('maglim') is not None:
        query = query.filter(DeepskyObject.mag <= float(arguments['maglim']))
    query = _filter_constellation(query, DeepskyObject.constellation_id, arguments.get('constellation'))
    if arguments.get('not_observed'):
        observed = db.session.query(ObservedListItem.dso_id).join(ObservedListItem.observed_list) \
            .filter(ObservedList.user_id == user_id, ObservedListItem.dso_id.is_not(None))
        observed_masters = db.session.query(DeepskyObject.master_id) \
            .filter(DeepskyObject.id.in_(observed), DeepskyObject.master_id.is_not(None))
        query = query.filter(
            DeepskyObject.id.notin_(observed),
            DeepskyObject.id.notin_(observed_masters),
            or_(DeepskyObject.master_id.is_(None), DeepskyObject.master_id.notin_(observed)),
        )
    return query.order_by(DeepskyObject.mag.nullslast(), DeepskyObject.id)


def _compute_altitudes(ra, dec, latitude, longitude, times):
    """Altitudes in degrees, objects x times. Accurate to a fraction of a degree, enough for a selection."""
    from app.mcp.astro_common import _gmst_hours

    sidereal = np.radians(np.array([_gmst_hours(item) * 15.0 + longitude for item in times]))
    hour_angle = sidereal[None, :] - ra[:, None]
    lat = np.radians(latitude)
    sin_alt = np.sin(lat) * np.sin(dec)[:, None] + np.cos(lat) * np.cos(dec)[:, None] * np.cos(hour_angle)
    return np.degrees(np.arcsin(np.clip(sin_alt, -1.0, 1.0)))


def _serialize_dso(dso):
    return {
        'name': dso.denormalized_name(),
        'commonName': dso.common_name or None,
        'type': dso.type,
        'magnitude': round(dso.mag, 1) if dso.mag is not None and dso.mag < UNKNOWN_MAG else 'unknown',
        'constellation': _get_iau_code(dso.constellation_id),
        'sizeArcmin': round(dso.major_axis / 60, 1) if dso.major_axis else None,
    }


def _build_double_star_query(arguments, user_id):
    from app.models import DoubleStar, ObservedList, ObservedListItem

    limits = {name: arguments.get(name) for name in SUGGESTED_DOUBLE_STARS}
    if arguments.get('date') and all(value is None for value in limits.values()):
        limits = SUGGESTED_DOUBLE_STARS
    limits = {name: float(value) for name, value in limits.items() if value is not None}

    query = _filter_constellation(DoubleStar.query, DoubleStar.constellation_id, arguments.get('constellation')) \
        .filter(DoubleStar.mag_first.is_not(None), DoubleStar.ra_first.is_not(None), DoubleStar.dec_first.is_not(None))
    if 'mag_max' in limits:
        query = query.filter(DoubleStar.mag_first <= limits['mag_max'], DoubleStar.mag_second <= limits['mag_max'])
    if 'delta_mag_max' in limits:
        query = query.filter(DoubleStar.delta_mag <= limits['delta_mag_max'])
    if 'separation_min' in limits:
        query = query.filter(DoubleStar.separation >= limits['separation_min'])
    if 'separation_max' in limits:
        query = query.filter(DoubleStar.separation <= limits['separation_max'])
    if arguments.get('not_observed'):
        observed = db.session.query(ObservedListItem.double_star_id).join(ObservedListItem.observed_list) \
            .filter(ObservedList.user_id == user_id, ObservedListItem.double_star_id.is_not(None))
        query = query.filter(DoubleStar.id.notin_(observed))
    return query.order_by(DoubleStar.mag_first, DoubleStar.id)


def _serialize_double_star(double_star):
    return {
        'name': double_star.get_catalog_name(),
        'commonName': double_star.get_common_norm_name(),
        'components': double_star.components,
        'magnitudes': f'{double_star.mag_first} / {double_star.mag_second}',
        'separationArcsec': double_star.separation,
        'positionAngleDeg': double_star.pos_angle,
        'spectralType': double_star.spectral_type,
        'constellation': _get_iau_code(double_star.constellation_id),
    }


def find_double_stars(arguments, user_id):
    with current_app.app_context():
        return _find(_build_double_star_query(arguments, user_id), arguments, user_id, _serialize_double_star,
                     lambda item: (item.ra_first, item.dec_first))


def find_dsos(arguments, user_id, limit=None):
    """limit replaces the maximum for the model, it is for the callers which do not pass the result to it."""
    with current_app.app_context():
        return _find(_build_dso_query(arguments, user_id), arguments, user_id, _serialize_dso,
                     lambda item: (item.ra, item.dec), limit)


def _find(query, arguments, user_id, serialize, get_position, limit=None):
    from app.mcp.astro_common import (
        McpLookupError,
        compute_moon,
        compute_twilight,
        moonless_windows,
        parse_date_param,
        resolve_user_location,
    )

    count = limit or max(1, min(int(arguments.get('max_results') or DEFAULT_RESULTS), MAX_RESULTS))

    if not arguments.get('date'):
        total = query.count()
        results = [serialize(item) for item in query.limit(count)]
        return {'total': total, 'note': _get_count_note(total, len(results)), 'results': results}

    try:
        observer = resolve_user_location(user_id, arguments.get('location'))
        tz = observer['timezone']
        day = parse_date_param(arguments['date'], tz)
    except McpLookupError as e:
        return e.to_payload()
    latitude, longitude = observer['latitude'], observer['longitude']
    twilight = compute_twilight(latitude, longitude, day, tz)
    if not twilight['darkFrom'] or not twilight['darkTo']:
        return {'total': 0, 'reason': 'no_dark_time_this_night', 'results': []}

    dark_from, dark_to = (twilight[key].replace(tzinfo=None) for key in ('darkFrom', 'darkTo'))
    step_count = max(1, round((dark_to - dark_from) / timedelta(minutes=SAMPLE_MINUTES)))
    times = [dark_from + (dark_to - dark_from) * i / step_count for i in range(step_count + 1)]

    def to_local(value):
        return value.replace(tzinfo=twilight['darkFrom'].tzinfo).astimezone(tz).strftime('%H:%M')

    min_altitude = float(arguments['min_altitude']) if arguments.get('min_altitude') is not None \
        else DEFAULT_MIN_ALTITUDE
    items = query.all()
    results, total = [], 0
    if items:
        positions = np.array([get_position(item) for item in items])
        altitudes = _compute_altitudes(positions[:, 0], positions[:, 1], latitude, longitude, times)
        visible = np.flatnonzero(altitudes.max(axis=1) >= min_altitude)
        total = len(visible)
        if arguments.get('sort') == 'altitude':
            visible = visible[np.argsort(-altitudes[visible].max(axis=1), kind='stable')]
        for i in visible[:count]:
            above = np.flatnonzero(altitudes[i] >= min_altitude)
            best = int(altitudes[i].argmax())
            results.append({
                **serialize(items[i]),
                'bestTime': to_local(times[best]),
                'bestAltitudeDeg': int(round(altitudes[i][best])),
                # A circumpolar object may be too low in the middle of the night
                'highEnough': _format_intervals(above, times, to_local),
            })

    moon = compute_moon(latitude, longitude, day, tz)
    moonless = moonless_windows(twilight['darkFrom'], twilight['darkTo'], moon['upIntervals'])
    return {
        'total': total,
        'note': _get_count_note(total, len(results), 'highest' if arguments.get('sort') == 'altitude' else 'brightest'),
        'date': day.isoformat(),
        'location': observer['name'],
        'darkWindow': f'{to_local(dark_from)}-{to_local(dark_to)}',
        'moon': {
            'illumination': moon['illumination'],
            'rise': to_local(moon['rise'].replace(tzinfo=None)) if moon['rise'] else None,
            'set': to_local(moon['set'].replace(tzinfo=None)) if moon['set'] else None,
        },
        'darkestWithoutMoon': ', '.join(f'{to_local(start.replace(tzinfo=None))}-{to_local(end.replace(tzinfo=None))}'
                                        for start, end in moonless) or 'the Moon is up the whole dark night',
        'minAltitudeDeg': min_altitude,
        'results': results,
    }


def _get_count_note(total, shown, order='brightest'):
    if total <= shown:
        return None
    return f'{total} objects match, only the {shown} {order} are listed. The others match as well.'


def _format_intervals(indices, times, to_local):
    groups = np.split(indices, np.flatnonzero(np.diff(indices) > 1) + 1)
    return ', '.join(f'{to_local(times[group[0]])}-{to_local(times[group[-1]])}' for group in groups)
