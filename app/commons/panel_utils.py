"""Side panel of the map home page.

The home page shows the map with an iframe panel next to it. Pages loaded in the panel carry
embed=panel; the parameter is added to every generated URL, so navigation stays in the panel.
"""
from urllib.parse import parse_qsl, quote, urlencode, urlsplit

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
# The map page of a comet handles the panel itself, see comet_info().
CHART_COUNTERPARTS = {
    'main_chart.simbad_object_chart': 'main_chart.simbad_object_info',
    'main_comet.comets_chart': 'main_comet.comets',
    'main_constellation.constellation_chart': 'main_constellation.constellation_info',
    'main_deepskyobject.deepskyobject_chart': 'main_deepskyobject.deepskyobject_info',
    'main_double_star.double_star_chart': 'main_double_star.double_star_info',
    'main_double_star_list.double_star_list_chart': 'main_double_star_list.double_star_list_info',
    'main_dso_list.dso_list_chart': 'main_dso_list.dso_list_info',
    'main_minor_planet.minor_planet_info': 'main_minor_planet.minor_planet_catalogue_data',
    'main_minor_planet.minor_planets_chart': 'main_minor_planet.minor_planets',
    'main_observed.observed_list_chart': 'main_observed.observed_list_info',
    'main_observing_session.observing_session_chart': 'main_observing_session.observing_session_info',
    'main_planet.moon_info': 'main_planet.moon_visibility',
    'main_planet.planet_info': 'main_planet.planet_catalogue_data',
    'main_planet_moon.planet_moon_info': 'main_planet_moon.planet_moon_catalogue_data',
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

# Pages which open next to the map when somebody comes to their own address from outside.
_CATALOGUE_BLUEPRINTS = {
    'main_comet', 'main_constellation', 'main_deepskyobject', 'main_double_star', 'main_double_star_list',
    'main_dso_list', 'main_minor_planet', 'main_planet', 'main_planet_moon', 'main_star', 'main_star_list',
    'main_supernova',
}
_CATALOGUE_PAGE_SUFFIXES = (
    '_catalogue_data', '_deepskyobjects', '_detail', '_info', '_light_curve', '_observation_log', '_observations',
    '_seltab', '_stars', '_visibility',
)
_MENU_PAGES = {
    'main_comet.comets', 'main_constellation.constellations', 'main_deepskyobject.deepskyobjects',
    'main_deepskyobject.dso_menu', 'main_double_star.double_stars', 'main_double_star_list.double_star_lists_menu',
    'main_dso_list.dso_lists_menu', 'main_minor_planet.minor_planets', 'main_neo.near_earth_asteroids',
    'main_planet.moon', 'main_planet.planets', 'main_planet_moon.planet_moons', 'main_solarsystem.solarsystem_menu',
    'main_star_list.star_lists_menu', 'main_supernova.supernovae',
}
# Arguments of the map, the others belong to the page in the panel
_MAP_ARGS = ('ra', 'dec', 'az', 'alt', 'fsz', 'dt', 'mra', 'mdec', 'dset', 'drw', 'fullscreen')
_OLD_MAP_ONLY_ARGS = {'splitview', 'screenWidth', 'obj_id', 'star_id', 'allow_back'}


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


def _opens_next_to_map(endpoint):
    if endpoint == 'main_deepskyobject.all_deepskyobjects':  # only resets the filter
        return False
    if endpoint in _MENU_PAGES or endpoint in CHART_COUNTERPARTS or endpoint in CHART_COUNTERPARTS.values():
        return True
    blueprint, _, name = endpoint.partition('.')
    return blueprint in _CATALOGUE_BLUEPRINTS and name.endswith(_CATALOGUE_PAGE_SUFFIXES)


def _is_visit_from_outside():
    """True if the browser opens the page from another site, a bookmark or a typed address.

    Crawlers and old browsers do not send these headers and get the page itself, so it stays indexed.
    """
    site = request.headers.get('Sec-Fetch-Site')
    # 'empty' and the mode 'same-origin' are sent by a service worker without navigation preload, i.e. for
    # all visitors who came before the preload was added.
    if (not site or request.headers.get('Sec-Fetch-Dest') not in ('document', 'empty')
            or request.headers.get('Sec-Fetch-Mode') not in ('navigate', 'same-origin')):
        return False
    if site in ('cross-site', 'none'):
        return True
    # Firefox reports every page opened through a service worker as same-origin, only the referrer tells
    # the links of this site.
    return urlsplit(request.referrer or '').netloc != request.host


def _redirect_to_map_home():
    """Open links from other sites to the pages with their own address in the panel of the map home page."""
    endpoint = request.endpoint
    if request.method != 'GET' or not endpoint or 'embed' in request.args or 'nomap' in request.args \
            or not _is_visit_from_outside():
        return None
    home_args = []
    if endpoint != 'main_chart.chart':
        if not _opens_next_to_map(endpoint):
            return None
        path = url_for(CHART_COUNTERPARTS.get(endpoint, endpoint), **(request.view_args or {}))
        page_args = [(key, value) for key, value in request.args.items(multi=True)
                     if key not in _OLD_MAP_ONLY_ARGS and key not in _MAP_ARGS and key not in PANEL_LIST_ARGS]
        home_args.append(('panel', path + ('?' + urlencode(page_args) if page_args else '')))
        home_args += [(key, request.args[key]) for key in PANEL_LIST_ARGS if key in request.args]
    home_args += [(key, request.args[key]) for key in _MAP_ARGS if key in request.args]
    # Temporary, the pages keep their addresses.
    response = redirect(url_for('main.index') + ('?' + urlencode(home_args, quote_via=quote, safe='/?=:,') if home_args else ''))
    response.vary.update(('Sec-Fetch-Dest', 'Sec-Fetch-Mode', 'Sec-Fetch-Site', 'Referer'))
    return response


def register_panel(app):
    app.url_defaults(_add_panel_embed)
    app.before_request(_replace_chart_in_panel)
    app.before_request(_redirect_to_map_home)
    app.add_template_global(is_panel_request, 'is_panel_request')
    from app.commons.panel_map_context import panel_map_context
    app.add_template_global(panel_map_context, 'panel_map_context')
