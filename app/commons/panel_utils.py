"""Side panel of the map home page.

The home page shows the map with an iframe panel next to it. Pages loaded in the panel carry
embed=panel; the parameter is added to every generated URL, so navigation stays in the panel.
"""
from urllib.parse import parse_qsl, urlencode, urlsplit

from flask import has_request_context, redirect, render_template, request, url_for

PANEL_EMBED = 'panel'

# Arguments of the panel page kept as plain arguments of the home page to make its address readable.
# Must match PANEL_LIST_PARAMS in app/static/js/sky_scene_utils.js
PANEL_LIST_ARGS = ('back', 'back_id', 'season')

# JSON/token endpoints and pages which do not belong to the panel
_UNTOUCHED_ENDPOINTS = {
    'static',
    'main.pwa_manifest',
    'main.pwa_service_worker',
    'main_location.location_autocomplete',
    'main_location.location_autocomplete_unified',
}
_UNTOUCHED_BLUEPRINTS = {'account', 'admin', 'main_api', 'main_oauth'}

# Pages whose content is a map of their own; the panel shows their counterpart without the map.
CHART_COUNTERPARTS = {
    'main_chart.simbad_object_chart': 'main_chart.simbad_object_info',
    'main_comet.comets_chart': 'main_comet.comets',
    'main_constellation.constellation_chart': 'main_constellation.constellation_info',
    'main_deepskyobject.deepskyobject_chart': 'main_deepskyobject.deepskyobject_info',
    'main_double_star.double_star_chart': 'main_double_star.double_star_info',
    'main_double_star_list.double_star_list_chart': 'main_double_star_list.double_star_list_info',
    'main_dso_list.dso_list_chart': 'main_dso_list.dso_list_info',
    'main_minor_planet.minor_planets_chart': 'main_minor_planet.minor_planets',
    'main_observed.observed_list_chart': 'main_observed.observed_list_info',
    'main_observing_session.observing_session_chart': 'main_observing_session.observing_session_info',
    'main_sessionplan.session_plan_chart': 'main_sessionplan.session_plan_info',
    'main_star.star_chart': 'main_star.star_info',
    'main_star.star_descr_chart': 'main_star.star_descr_info',
    'main_star_list.star_list_chart': 'main_star_list.star_list_info',
    'main_supernova.supernova_chart': 'main_supernova.supernova_info',
    'main_user_object_list.user_object_list_chart': 'main_user_object_list.user_object_list_info',
    'main_wishlist.wish_list_chart': 'main_wishlist.wish_list_info',
}

_MAP_ENDPOINTS = {'main_chart.chart', 'main_chart.chart_fullscreen'}
_SCREEN_MODE_ARGS = {'embed', 'fullscreen', 'splitview'}


def is_panel_request():
    return has_request_context() and request.args.get('embed') == PANEL_EMBED


def get_panel_url(target, page_args=None):
    """Return the panel iframe URL for a local target; anything unsafe falls back to the menu.

    page_args are the arguments of the home page, they can hold PANEL_LIST_ARGS of the target.
    """
    home_url = url_for('main.index', embed=PANEL_EMBED)
    if not target or not target.startswith('/') or target.startswith('//'):
        return home_url
    if '\\' in target or any(ord(c) < 32 for c in target):
        return home_url
    parts = urlsplit(target)
    if parts.scheme or parts.netloc:
        return home_url
    query = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True) if key != 'embed']
    target_keys = {key for key, _ in query}
    query += [(key, page_args[key]) for key in PANEL_LIST_ARGS
              if page_args and key in page_args and key not in target_keys]
    query.append(('embed', PANEL_EMBED))
    return parts.path + '?' + urlencode(query)


def _add_panel_embed(endpoint, values):
    if not is_panel_request() or endpoint in _UNTOUCHED_ENDPOINTS:
        return
    if endpoint.split('.')[0] in _UNTOUCHED_BLUEPRINTS:
        return
    if values.get('embed') is None:
        values['embed'] = PANEL_EMBED


def _replace_chart_in_panel():
    if request.method != 'GET' or not is_panel_request():
        return None
    args = {key: value for key, value in request.args.items() if key not in _SCREEN_MODE_ARGS}
    if request.endpoint in _MAP_ENDPOINTS:
        # The map itself (e.g. a coordinates search) belongs to the page around the panel.
        home_path = url_for('main.index', embed='').split('?')[0]
        return render_template('main/panel_open_map.html',
                               map_url=home_path + ('?' + urlencode(args) if args else ''))
    counterpart = CHART_COUNTERPARTS.get(request.endpoint)
    if counterpart is None:
        return None
    args.update(request.view_args or {})
    return redirect(url_for(counterpart, **args))


def register_panel(app):
    app.url_defaults(_add_panel_embed)
    app.before_request(_replace_chart_in_panel)
    app.add_template_global(is_panel_request, 'is_panel_request')
    from app.commons.panel_map_context import panel_map_context
    app.add_template_global(panel_map_context, 'panel_map_context')
