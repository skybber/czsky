import base64
import json
import os
import urllib.parse
from datetime import datetime, timezone

from flask import (
    abort,
    Blueprint,
    current_app,
    redirect,
    render_template,
    request,
    Response,
    send_from_directory,
    session,
    url_for,
)
from flask_login import current_user, login_required

from app import csrf, db

from app.commons.dso_utils import (
    CHART_STAR_PREFIX,
    CHART_DOUBLE_STAR_PREFIX,
    CHART_COMET_PREFIX,
    CHART_MINOR_PLANET_PREFIX,
    dso_name_to_simbad_id,
)
from app.commons.simbad_utils import (
    get_dso_lookup_names_from_simbad,
    get_otype_from_simbad,
    simbad_obj_to_deepsky,
    simbad_query,
)

from app.commons.utils import get_site_lang_code, is_safe_url
from app.commons.panel_utils import get_panel_url, is_panel_request
from app.main.chart.chart_views import prepare_map_page
from app.commons.coordinates import parse_radec
from app.commons.visibility_utils import create_visibility_chart
from app.commons.solar_system_chart_utils import get_solsys_bodies

from app.commons.search_sky_object_utils import (
    search_constellation,
    search_dso,
    search_dso_by_position,
    search_star,
    search_comet,
    search_double_star,
    search_minor_planet,
    search_planet,
    search_planet_moon,
    search_earth_moon,
)

from app.models import (
    ChartTheme,
    Comet,
    Constellation,
    DeepskyObject,
    DoubleStar,
    MinorPlanet,
    News,
    Star,
    EditableHTML,
)


main = Blueprint('main', __name__)

@main.route('/', methods=['GET', 'POST'])
@csrf.exempt
def index():
    """View the map with the menu in its side panel; the menu alone for the panel or without WebGL."""
    if not is_panel_request() and not request.args.get('menu'):
        form, chart_control, mark_ra, mark_dec = prepare_map_page()
        if request.method == 'GET' and form.fullscreen.data != 'true':
            form.splitview.data = 'true'
        return render_template('main/chart/chart.html', chart_form=form, chart_control=chart_control,
                               mark_ra=mark_ra, mark_dec=mark_dec, panel_shell=True,
                               default_chart_iframe_url=get_panel_url(request.args.get('panel'), request.args))

    lang_code = get_site_lang_code()
    news_list = News.query.filter_by(is_released=True, lang_code=lang_code).order_by(News.id.desc()).limit(3).all()
    return render_template('main/index.html', is_anonymous=current_user.is_anonymous, news_list=news_list)


@main.route('/manifest.webmanifest')
def pwa_manifest():
    manifest = {
        'name': current_app.config.get('APP_NAME', 'CzSky'),
        'short_name': current_app.config.get('APP_NAME', 'CzSky'),
        'description': current_app.config.get('APP_DESCRIPTION', ''),
        'id': url_for('main.index'),
        'start_url': url_for('main.index'),
        'scope': url_for('main.index'),
        'display': 'fullscreen',
        'display_override': ['fullscreen', 'standalone'],
        'orientation': 'any',
        'background_color': '#0b1020',
        'theme_color': '#000000',
        'icons': [
            {
                'src': url_for('static', filename='images/pwa/icon-192.png'),
                'sizes': '192x192',
                'type': 'image/png',
                'purpose': 'any maskable',
            },
            {
                'src': url_for('static', filename='images/pwa/icon-512.png'),
                'sizes': '512x512',
                'type': 'image/png',
                'purpose': 'any maskable',
            },
        ],
    }
    return Response(json.dumps(manifest), mimetype='application/manifest+json')


@main.route('/sw.js')
def pwa_service_worker():
    # Served from the root so that the service worker scope covers the whole app.
    response = send_from_directory(os.path.join(current_app.static_folder, 'js'), 'sw.js',
                                   mimetype='application/javascript', max_age=0)
    response.headers['Cache-Control'] = 'no-cache'
    return response


@main.route('/about')
def about():
    editable_html_obj = EditableHTML.get_editable_html('about')
    lang_code = get_site_lang_code()
    return render_template(
        'main/about.html', editable_html_obj=editable_html_obj, lang_code=lang_code)


@main.route('/theme_dark')
def theme_dark():
    session['theme'] = 'dark'
    _clear_custom_theme()
    return redirect(request.referrer if is_safe_url(request.referrer) else url_for('main.index'))


@main.route('/theme_light')
def theme_light():
    session['theme'] = 'light'
    _clear_custom_theme()
    return redirect(request.referrer if is_safe_url(request.referrer) else url_for('main.index'))


@main.route('/theme_night')
def theme_night():
    session['theme'] = 'night'
    _clear_custom_theme()
    return redirect(request.referrer if is_safe_url(request.referrer) else url_for('main.index'))


def _clear_custom_theme():
    if session.get('cur_custom_theme_id'):
        session.pop('cur_custom_theme_name', None)
        session.pop('cur_custom_theme_id', None)


@main.route('/theme_custom/<int:chart_theme_id>/set')
def theme_custom(chart_theme_id):
    chart_theme = ChartTheme.query.filter_by(id=chart_theme_id).first()
    if chart_theme is None:
        abort(404)
    session['theme'] = chart_theme.default_type.value.lower()
    session['cur_custom_theme_name'] = chart_theme.name
    session['cur_custom_theme_id'] = chart_theme.id
    return redirect(request.referrer if is_safe_url(request.referrer) else url_for('main.index'))


@main.route('/search')
def global_search():
    query = request.args.get('q', None)
    if query is None:
        abort(404)

    query = query.strip()

    if not query:
        abort(404)
    return do_global_search(query, 1)


def do_global_search(query, level):
    # 0. search by czsky chart ids
    res = _search_chart_ids(query)
    if res:
        return res

    # 1. Search constellation
    constellation = search_constellation(query)
    if constellation:
        if request.args.get('fromchart') is not None:
            return redirect(url_for('main_constellation.constellation_chart', constellation_id=constellation.iau_code,
                                    fullscreen=request.args.get('fullscreen'), splitview=request.args.get('splitview'),
                                    embed=request.args.get('embed'), realfullscreen=request.args.get('realfullscreen')))
        return redirect(url_for('main_constellation.constellation_info', constellation_id=constellation.iau_code))

    # 2. Search DSO
    dso = search_dso(query)
    if dso:
        return redirect(url_for('main_deepskyobject.deepskyobject_seltab',
                                dso_id=dso.name,
                                seltab=request.args.get('seltab'),
                                fullscreen=request.args.get('fullscreen'),
                                splitview=request.args.get('splitview'),
                                back=request.args.get('back'),
                                back_id=request.args.get('back_id'),
                                embed=request.args.get('embed'),
                                screenWidth=request.args.get('screenWidth'),
                                dt=request.args.get('dt'),
                                realfullscreen=request.args.get('realfullscreen'),
                                ))

    # 3. Search Double Star
    double_star = search_double_star(query)
    if double_star:
        return redirect(url_for('main_double_star.double_star_seltab',
                                double_star_id=double_star.id,
                                seltab=request.args.get('seltab'),
                                fullscreen=request.args.get('fullscreen'),
                                splitview=request.args.get('splitview'),
                                back=request.args.get('back'),
                                back_id=request.args.get('back_id'),
                                embed=request.args.get('embed'),
                                screenWidth=request.args.get('screenWidth'),
                                dt=request.args.get('dt'),
                                realfullscreen=request.args.get('realfullscreen'),
                                ))

    # 4. Search Star
    star, usd = search_star(query)
    if star:
        if usd:
            if request.args.get('fromchart') is not None:
                return redirect(url_for('main_star.star_descr_chart', star_descr_id=usd.id,
                                        fullscreen=request.args.get('fullscreen'), splitview=request.args.get('splitview'),
                                        embed=request.args.get('embed'), realfullscreen=request.args.get('realfullscreen')))
            else:
                return redirect(url_for('main_star.star_descr_info', star_descr_id=usd.id))
        else:
            return redirect(url_for('main_star.star_chart', star_id=star.id, splitview=request.args.get('splitview'),
                                    embed=request.args.get('embed'), realfullscreen=request.args.get('realfullscreen')))

    # 5. Search Earth Moon
    moon = _search_earth_moon(query)
    if moon is not None:
        return redirect(url_for('main_planet.moon_seltab',
                                fullscreen=request.args.get('fullscreen'),
                                splitview=request.args.get('splitview'),
                                embed=request.args.get('embed'),
                                back=request.args.get('back'),
                                back_id=request.args.get('back_id'),
                                dt=request.args.get('dt'),
                                realfullscreen=request.args.get('realfullscreen')))

    # 6. Search planet
    planet = search_planet(query)
    if planet is not None:
        return redirect(url_for('main_planet.planet_seltab',
                                planet_iau_code=planet.iau_code,
                                seltab=request.args.get('seltab'),
                                fullscreen=request.args.get('fullscreen'),
                                splitview=request.args.get('splitview'),
                                back=request.args.get('back'),
                                back_id=request.args.get('back_id'),
                                embed=request.args.get('embed'),
                                screenWidth=request.args.get('screenWidth'),
                                dt=request.args.get('dt'),
                                realfullscreen=request.args.get('realfullscreen'),
                                ))

    # 7. Search planet moons
    planet_moon = search_planet_moon(query)
    if planet_moon is not None:
        return redirect(url_for('main_planet_moon.planet_moon_seltab',
                                planet_moon_name=planet_moon.name,
                                seltab=request.args.get('seltab'),
                                fullscreen=request.args.get('fullscreen'),
                                splitview=request.args.get('splitview'),
                                back=request.args.get('back'),
                                back_id=request.args.get('back_id'),
                                embed=request.args.get('embed'),
                                screenWidth=request.args.get('screenWidth'),
                                dt=request.args.get('dt'),
                                realfullscreen=request.args.get('realfullscreen'),
                                ))

    # 8. Search comet
    comet = search_comet(query)
    if comet is not None:
        return redirect(url_for('main_comet.comet_seltab',
                                comet_id=comet.comet_id,
                                seltab=request.args.get('seltab'),
                                fullscreen=request.args.get('fullscreen'),
                                splitview=request.args.get('splitview'),
                                back=request.args.get('back'),
                                back_id=request.args.get('back_id'),
                                embed=request.args.get('embed'),
                                screenWidth=request.args.get('screenWidth'),
                                dt=request.args.get('dt'),
                                realfullscreen=request.args.get('realfullscreen'),
                                ))

    # 9. Search minor planet
    minor_planet = search_minor_planet(query)
    if minor_planet is not None:
        return redirect(url_for('main_minor_planet.minor_planet_seltab',
                                minor_planet_id=minor_planet.url_id(),
                                seltab=request.args.get('seltab'),
                                fullscreen=request.args.get('fullscreen'),
                                splitview=request.args.get('splitview'),
                                back=request.args.get('back'),
                                back_id=request.args.get('back_id'),
                                embed=request.args.get('embed'),
                                screenWidth=request.args.get('screenWidth'),
                                dt=request.args.get('dt'),
                                realfullscreen=request.args.get('realfullscreen'),
                                ))

    # 10. search by radec
    res = _search_by_ra_dec(query)
    if res:
        return res

    # 11. Search Simbad
    if level != 2:
        simbad_obj = simbad_query(dso_name_to_simbad_id(query))
        if simbad_obj is not None:
            if simbad_obj['main_id'] != query and level == 1:
                res = do_global_search(simbad_obj['main_id'], 2)
            if not res:
                dso = _find_dso_by_simbad_obj(simbad_obj)
                if dso is None and get_otype_from_simbad(simbad_obj) is not None:
                    dso = DeepskyObject()
                    simbad_obj_to_deepsky(simbad_obj, dso)
                    if len(dso.name) <= DeepskyObject.name.type.length:
                        db.session.add(dso)
                        db.session.commit()
                    else:
                        dso = None
                if dso is not None:
                    res = do_global_search(dso.name, 2)
                else:
                    res = redirect(url_for('main_chart.simbad_object_chart',
                                           sid=simbad_obj['main_id'],
                                           fullscreen=request.args.get('fullscreen'),
                                           splitview=request.args.get('splitview'),
                                           embed=request.args.get('embed'),
                                           dt=request.args.get('dt'),
                                           realfullscreen=request.args.get('realfullscreen')))
            if res:
                return res

    if level == 2:
        return None

    back_url_enc = request.args.get('back_url')
    if back_url_enc:
        back_url_b64 = urllib.parse.unquote(back_url_enc)
        back_url = base64.b64decode(back_url_b64).decode('utf-8')
        session['show_not_found'] = True
        if request.args.get('fullscreen'):
            back_url += '&fullscreen=true'
        if request.args.get('splitview'):
            back_url += '&splitview=true'
        if request.args.get('realfullscreen'):
            back_url += '&realfullscreen=' + request.args.get('realfullscreen')
        if is_safe_url(back_url):
            return redirect(back_url)

    return redirect(url_for('main.object_not_found'))


def _search_by_ra_dec(query):
    try:
        ra, dec = parse_radec(query)
        if ra is not None and dec is not None:
            return _redirect_to_chart_radec(ra, dec)
    except ValueError:
        pass


def _find_dso_by_simbad_obj(simbad_obj):
    for name in get_dso_lookup_names_from_simbad(simbad_obj):
        dso = search_dso(name)
        if dso is not None:
            return dso
    # objects without catalogue name in czsky (e.g. quasars stored as QSOhhmm+ddmm)
    return search_dso_by_position(simbad_obj['ra'], simbad_obj['dec'], get_otype_from_simbad(simbad_obj))


def _redirect_to_chart_radec(ra, dec):
    return redirect(url_for('main_chart.chart',
                            mra=ra,
                            mdec=dec,
                            fullscreen=request.args.get('fullscreen'),
                            splitview=request.args.get('splitview'),
                            embed=request.args.get('embed'),
                            dt=request.args.get('dt'),
                            realfullscreen=request.args.get('realfullscreen')))


def _search_chart_ids(query):
    if query.startswith(CHART_STAR_PREFIX):
        try:
            star_id = int(query[len(CHART_STAR_PREFIX):])
            star = Star.query.filter_by(id=star_id).first()
            return redirect(url_for('main_star.star_catalogue_data',
                                    star_id=star.id,
                                    back=request.args.get('back'),
                                    back_id=request.args.get('back_id'),
                                    splitview=request.args.get('splitview'),
                                    embed=request.args.get('embed'),
                                    realfullscreen=request.args.get('realfullscreen')))
        except (ValueError, TypeError):
            pass
    if query.startswith(CHART_DOUBLE_STAR_PREFIX):
        try:
            double_star_id = int(query[len(CHART_DOUBLE_STAR_PREFIX):])
            double_star = DoubleStar.query.filter_by(id=double_star_id).first()
            return redirect(url_for('main_double_star.double_star_seltab',
                                    double_star_id=double_star.id,
                                    back=request.args.get('back'),
                                    back_id=request.args.get('back_id'),
                                    embed=request.args.get('embed'),
                                    realfullscreen=request.args.get('realfullscreen')))
        except (ValueError, TypeError):
            pass
    if query.startswith(CHART_COMET_PREFIX):
        try:
            comet_id = int(query[len(CHART_COMET_PREFIX):])
            comet = Comet.query.filter_by(id=comet_id).first()
            return redirect(url_for('main_comet.comet_seltab', comet_id=comet.comet_id, embed=request.args.get('embed')))
        except (ValueError, TypeError):
            pass
    if query.startswith(CHART_MINOR_PLANET_PREFIX):
        try:
            minor_planet_id = int(query[len(CHART_MINOR_PLANET_PREFIX):])
            minor_planet = MinorPlanet.query.filter_by(id=minor_planet_id).first()
            return redirect(url_for('main_minor_planet.minor_planet_seltab', minor_planet_id=minor_planet.url_id(), embed=request.args.get('embed')))
        except (ValueError, TypeError):
            pass
    return None


def _search_earth_moon(query):
    if not search_earth_moon(query):
        return None
    dt = _get_search_datetime(request.args.get('dt'))
    try:
        moon = next(
            (
                x for x in get_solsys_bodies(dt)
                if x.solar_system_body.name.lower() == 'moon'
            ),
            None
        )
    except Exception:
        moon = None
    return moon


def _get_search_datetime(request_dt):
    if not request_dt:
        return datetime.now(timezone.utc)

    dt_text = request_dt.strip()
    if dt_text.endswith('Z'):
        dt_text = dt_text[:-1] + '+00:00'

    try:
        dt = datetime.fromisoformat(dt_text)
    except ValueError:
        return datetime.now(timezone.utc)

    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _get_constell(costell_code):
    constell_iau_code = costell_code.strip()
    if constell_iau_code:
        constell = Constellation.get_constellation_by_iau_code(constell_iau_code)
        return constell
    return None


@main.route('/visibility')
def visibility():
    """Generate visibility chart for given coordinates."""
    lat = request.args.get('lat', type=float)
    lon = request.args.get('lon', type=float)
    elev = request.args.get('elev', type=float, default=0)
    date = request.args.get('date', type=str)
    ra = request.args.get('ra', type=str)
    dec = request.args.get('dec', type=str)
    theme = request.args.get('theme', type=str, default='light')
    label = request.args.get('label', type=str, default=None)
    location_name = request.args.get('location_name', type=str, default='Location')

    if not all([lat, lon, date, ra, dec]):
        abort(400)

    try:
        svg = create_visibility_chart(
            location_name=location_name,
            latitude=lat,
            longitude=lon,
            elevation=elev,
            date_str=date,
            ra=ra,
            dec=dec,
            object_label=label,
            output_file=None,
            theme=theme,
            return_svg_string=True,
            num_points=40
        )
        return Response(svg, mimetype='image/svg+xml')
    except Exception as e:
        abort(500)
