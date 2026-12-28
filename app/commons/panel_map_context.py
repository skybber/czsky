"""What the map next to the side panel shows for the page opened in the panel.

A list is highlighted by its own scene endpoint. An object opened from a list keeps the list and is
marked in it, otherwise the object's scene endpoint is used.
"""
from datetime import date, datetime, timedelta
from urllib.parse import urlencode

from flask import request, url_for
from jinja2 import pass_context

from app.commons.panel_utils import is_panel_request

# Page endpoint: (scene endpoint, value of the "back" parameter of objects opened from the list)
_LIST_PAGES = {
    'main_comet.comets': ('main_comet.comets_chart_scene_v1', None),
    'main_minor_planet.minor_planets': ('main_minor_planet.minor_planets_chart_scene_v1', None),
    'main_double_star_list.double_star_list_info':
        ('main_double_star_list.double_star_list_chart_scene_v1', 'dbl_star_list'),
    'main_double_star_list.double_star_list_detail':
        ('main_double_star_list.double_star_list_chart_scene_v1', 'dbl_star_list'),
    'main_dso_list.dso_list_info': ('main_dso_list.dso_list_chart_scene_v1', 'dso_list'),
    'main_observed.observed_list_info': ('main_observed.observed_list_chart_scene_v1', 'observed_list'),
    'main_observing_session.observing_session_info':
        ('main_observing_session.observing_session_chart_scene_v1', 'observation'),
    'main_sessionplan.session_plan_info': ('main_sessionplan.session_plan_chart_scene_v1', 'session_plan'),
    'main_star_list.star_list_info': ('main_star_list.star_list_chart_scene_v1', 'star_list'),
    'main_user_object_list.user_object_list_info':
        ('main_user_object_list.user_object_list_chart_scene_v1', 'user_object_list'),
    'main_wishlist.wish_list_info': ('main_wishlist.wish_list_chart_scene_v1', 'wishlist'),
}

# Value of the "back" parameter: (scene endpoint, name of its id argument)
_BACK_LISTS = {
    'dbl_star_list': ('main_double_star_list.double_star_list_chart_scene_v1', 'double_star_list_id'),
    'dso_list': ('main_dso_list.dso_list_chart_scene_v1', 'dso_list_id'),
    'observation': ('main_observing_session.observing_session_chart_scene_v1', 'observing_session_id'),
    'observed_list': ('main_observed.observed_list_chart_scene_v1', None),
    'session_plan': ('main_sessionplan.session_plan_chart_scene_v1', 'session_plan_id'),
    'star_list': ('main_star_list.star_list_chart_scene_v1', 'star_list_id'),
    'user_object_list': ('main_user_object_list.user_object_list_chart_scene_v1', 'user_object_list_id'),
    'wishlist': ('main_wishlist.wish_list_chart_scene_v1', None),
}

# Argument of the object pages: scene endpoint
_OBJECT_SCENES = {
    'comet_id': 'main_comet.comet_chart_scene_v1',
    'constellation_id': 'main_constellation.constellation_chart_scene_v1',
    'double_star_id': 'main_double_star.double_star_chart_scene_v1',
    'dso_id': 'main_deepskyobject.deepskyobject_chart_scene_v1',
    'designation': 'main_supernova.supernova_chart_scene_v1',
    'minor_planet_id': 'main_minor_planet.minor_planet_chart_scene_v1',
    'planet_iau_code': 'main_planet.planet_chart_scene_v1',
    'planet_moon_name': 'main_planet_moon.planet_moon_chart_scene_v1',
    'star_id': 'main_star.star_chart_scene_v1',
}

_MOON_ENDPOINTS = {'main_planet.moon_info', 'main_planet.moon_visibility'}
_NO_PDF_ENDPOINTS = {'main_observed.observed_list_chart_scene_v1'}
_TRAJECTORY_DAYS = 7


def _scene_url(endpoint, **values):
    # The empty embed only keeps the panel parameter out of the scene requests.
    return url_for(endpoint, embed='', **values).replace('?embed=&', '?').replace('?embed=', '')


def _context(endpoint, values, back=None, back_id=None, marked_object=None, is_object=False):
    scene = _scene_url(endpoint, **values)
    path = scene.split('?')[0]
    return {
        'scene': scene,
        'pdf': None if endpoint in _NO_PDF_ENDPOINTS else path.replace('/scene-v1', '-pdf'),
        'search': urlencode({key: val for key, val in (('back', back), ('back_id', back_id)) if val}),
        'object': marked_object,
        'isObject': is_object,
    }


def _get_marked_object(context):
    """Position of the object of the rendered page, None if it has to be computed by the scene."""
    dso, double_star, star = context.get('dso'), context.get('double_star'), context.get('star')
    user_descr = context.get('user_descr')
    if dso:
        label, ra, dec = dso.denormalized_name(), dso.ra, dso.dec
    elif double_star:
        label, ra, dec = double_star.get_common_name(), double_star.ra_first, double_star.dec_first
    elif star or getattr(user_descr, 'star', None):
        star = star or user_descr.star
        label, ra, dec = star.get_name(), star.ra, star.dec
    else:
        minor_body = context.get('comet') or context.get('minor_planet')
        if not hasattr(minor_body, 'cur_ra'):
            return None
        label, ra, dec = minor_body.designation, minor_body.cur_ra, minor_body.cur_dec
    if ra is None or dec is None:
        return None
    return {'label': label, 'ra': float(ra), 'dec': float(dec)}


def _get_trajectory_dates():
    """Interval from the address (links to the map of a comet can have it), otherwise the next days."""
    try:
        date_from, date_to = (datetime.strptime(request.args.get(name, ''), '%d-%m-%Y').date()
                              for name in ('date_from', 'date_to'))
        if date_from < date_to:
            return date_from.isoformat(), date_to.isoformat()
    except ValueError:
        pass
    today = date.today()
    return today.isoformat(), (today + timedelta(days=_TRAJECTORY_DAYS)).isoformat()


def _get_object_scene(context):
    """Return (endpoint, values) of the scene of the object page, None for other pages."""
    if request.endpoint in _MOON_ENDPOINTS:
        return 'main_planet.moon_chart_scene_v1', {}
    if request.endpoint == 'main_chart.simbad_object_info':
        return 'main_chart.simbad_object_chart_scene_v1', {'sid': request.args.get('sid')}
    view_args = request.view_args or {}
    if 'star_descr_id' in view_args:
        user_descr = context.get('user_descr')
        star_id = getattr(user_descr, 'star_id', None)
        return ('main_star.star_chart_scene_v1', {'star_id': star_id}) if star_id else None
    for arg, endpoint in _OBJECT_SCENES.items():
        if arg not in view_args:
            continue
        values = {arg: view_args[arg]}
        if arg in ('comet_id', 'minor_planet_id'):
            traj_from, traj_to = _get_trajectory_dates()
            values['traj_from'] = context.get('traj_from') or traj_from
            values['traj_to'] = context.get('traj_to') or traj_to
        return endpoint, values
    return None


@pass_context
def panel_map_context(context):
    """Map context of the page rendered in the panel, None if the map shows nothing special."""
    if not is_panel_request() or context.get('type') == 'error':
        return None

    if request.endpoint in _LIST_PAGES:
        endpoint, back = _LIST_PAGES[request.endpoint]
        values = dict(request.view_args or {})
        # The id is the same one the links of the list use
        back_id = next(iter(values.values()), None)
        return _context(endpoint, values, back, back_id)

    object_scene = _get_object_scene(context)
    if object_scene is None:
        return None

    back, back_id = request.args.get('back'), request.args.get('back_id')
    if back in _BACK_LISTS:
        endpoint, id_arg = _BACK_LISTS[back]
        marked_object = _get_marked_object(context)
        id_is_valid = id_arg is None or (back_id and (back_id.isdigit() or back in ('dso_list', 'star_list', 'dbl_star_list')))
        if marked_object and id_is_valid:
            values = {id_arg: int(back_id) if back_id.isdigit() else back_id} if id_arg else {}
            map_context = _context(endpoint, values, back, back_id, marked_object, True)
            # Used when the list cannot be loaded (deleted or private)
            map_context['fallback'] = _context(*object_scene, is_object=True)
            return map_context
    map_context = _context(*object_scene, is_object=True)
    # Marks the object if the map keeps the trajectory of a comet picked before it
    map_context['position'] = _get_marked_object(context)
    return map_context
