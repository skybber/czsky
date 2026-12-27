import numpy as np
import os

from datetime import date, datetime, timedelta
import datetime as dt_module

from flask import (
    abort,
    Blueprint,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    Response,
    send_file,
    session,
    url_for,
)

from flask_babel import gettext
from flask_login import current_user, login_required
from sqlalchemy import and_, or_

from skyfield.api import load
from skyfield.data import mpc
from skyfield.constants import GM_SUN_Pitjeva_2005_km3_s2 as GM_SUN

from app import create_app, csrf, db

from app.commons.pagination import Pagination
from app.commons.search_utils import process_paginated_session_search, get_items_per_page, create_table_sort, \
    get_order_by_field
from app import scheduler

from .comet_forms import (
    SearchCometForm,
    SearchCobsForm,
    CometFindChartForm,
)

from app.main.forms import ObservationLogForm

from app.commons.chart_generator import (
    common_prepare_chart_data,
    common_prepare_date_from_to,
    common_chart_pdf_img,
    build_refinable_trajectory,
    get_trajectory_dates_from_request,
    common_ra_dec_dt_fsz_from_request,
    get_fld_size_mags_from_request,
)

from app.main.chart.chart_forms import ChartForm
from app.commons.comet_utils import (
    get_all_comets,
    get_comet_radec,
    get_mag_coma_from_observations,
    find_mpc_comet,
    get_mpc_comet_position,
    import_update_comets,
    update_comets_cobs_observations,
    update_evaluated_comet_brightness,
    update_comets_positions,
)

from app.commons.coordinates import dec_to_str_short, ra_to_str_short
from app.commons.utils import to_float, is_splitview_supported, is_mobile
from app.commons.observing_session_utils import find_observing_session, show_observation_log, combine_observing_session_date_time
from app.commons.observation_form_utils import assign_equipment_choices
from app.commons.visibility_utils import get_rise_transit_set_utc
from app.commons.light_curve_utils import (
    LIGHT_CURVE_RANGES,
    comet_light_curve as eval_comet_light_curve,
    create_light_curve_svg,
    light_curve_dates,
    parse_light_curve_range,
)
from app.commons.chart_generator import resolve_chart_city_lat_lon, get_chart_datetime
from app.commons.chart_scene import (
    build_comet_highlight,
    build_cross_highlight,
    build_scene_v1,
)
from app.commons.online_trajectory import (
    COMET_ELEMENT_FIELDS,
    TrajectoryEvaluationError,
    TrajectoryRequestError,
    TrajectorySource,
    build_descriptor,
    get_trajectory_payload,
    normalize_interval,
    orbit_elements,
    trajectory_error_response,
    trajectory_json_response,
)
from app.commons.prevnext_utils import create_navigation_wrappers

from app.models import (
    Comet,
    Constellation,
    CometObservation,
    DB_UPDATE_COMETS,
    Observation,
    ObservationTargetType,
    ObservedList,
    ObservedListItem,
)

from app.commons.dso_utils import CHART_COMET_PREFIX

from app.commons.dbupdate_utils import ask_dbupdate_permit

main_comet = Blueprint('main_comet', __name__)

comet_update_counter = 0

utc = dt_module.timezone.utc


def _update_comets():
    global comet_update_counter
    comet_update_counter += 1
    app = create_app(os.getenv('FLASK_CONFIG') or 'default', web=False)
    with app.app_context():
        if ask_dbupdate_permit(DB_UPDATE_COMETS, timedelta(hours=1)):
            reload_comets = (comet_update_counter % 4) == 1

            if reload_comets:
                import_update_comets(get_all_comets(update_cobs_props=False, force_reload=True), False)

            update_comets_positions(reload_comets=reload_comets)
            if (comet_update_counter % 4) == 1:
                update_comets_cobs_observations()
            if (comet_update_counter % 2) == 1:
                update_evaluated_comet_brightness(reload_comets=False)


job1 = scheduler.add_job(_update_comets, 'cron', hour='1,7,13,19', replace_existing=True, jitter=60)


@main_comet.route('/comets', methods=['GET', 'POST'])
def comets():
    """View comets."""
    search_form = SearchCometForm()

    sort_def = { 'designation': Comet.designation,
                 'cur_ra': Comet.cur_ra,
                 'cur_dec': Comet.cur_dec,
                 'constellation': Comet.cur_constell_id,
                 'mag': Comet.mag,
                 'coma_diameter': Comet.real_coma_diameter,
                 }

    ret, page, sort_by = process_paginated_session_search('comet_search_page', 'comet_list_sort_by', [
        ('comet_search', search_form.q),
        ('comet_list_maglim', search_form.maglim),
        ('dec_min', search_form.dec_min),
    ])

    per_page = get_items_per_page(search_form.items_per_page)

    if not ret:
        return redirect(url_for('main_comet.comets'))

    table_sort = create_table_sort(sort_by, sort_def.keys())

    offset = (page - 1) * per_page


    if search_form.q.data:
        search_expr = search_form.q.data.replace('"', '')
        comet_query = Comet.query.filter(Comet.designation.like('%' + search_expr + '%'))
    else:
        comet_query = Comet.query.filter(or_(Comet.mag < 20, and_(Comet.is_manual.is_(True), Comet.mag.is_(None))))
        if search_form.dec_min.data:
            comet_query = comet_query.filter(Comet.cur_dec > (np.pi * search_form.dec_min.data / 180.0))
        if search_form.maglim.data is not None:
            comet_query = comet_query.filter(Comet.mag <= search_form.maglim.data)

    order_by_field = get_order_by_field(sort_def, sort_by)

    if order_by_field is None:
        order_by_field = Comet.mag

    shown_comets = comet_query.order_by(order_by_field).limit(per_page).offset(offset).all()

    pagination = Pagination(page=page, per_page=per_page, total=comet_query.count(), search=False,
                            record_name='comets', css_framework='semantic', not_passed_args='back')

    return render_template('main/solarsystem/comets.html', type='list', comets=shown_comets, pagination=pagination, search_form=search_form,
                           table_sort=table_sort)


@main_comet.route('/comets/chart', methods=['GET', 'POST'])
@csrf.exempt
def comets_chart():
    form = ChartForm()

    comet = _chart_comets_query().order_by('mag').first()

    common_ra_dec_dt_fsz_from_request(form, comet.cur_ra if comet else None, comet.cur_dec if comet else None)

    default_chart_iframe_url = None
    if comet:
        default_chart_iframe_url = url_for('main_comet.comet_seltab', comet_id=comet.comet_id, embed='comets', allow_back='false')

    chart_control = common_prepare_chart_data(form)

    return render_template('main/solarsystem/comets.html', chart_form=form, type='chart', chart_control=chart_control,
                           default_chart_iframe_url=default_chart_iframe_url)


def _chart_comets_query():
    return Comet.query.filter(
        or_(Comet.mag < 17.5, and_(Comet.is_manual.is_(True), Comet.mag.is_(None))),
        Comet.is_disintegrated.is_(False),
    )


def _chart_comet_magnitude(comet):
    return comet.mag if getattr(comet, 'is_manual', False) else comet.real_mag


def _comet_visible_on_chart(comet, maglim):
    mag = _chart_comet_magnitude(comet)
    return (comet.cur_ra is not None and comet.cur_dec is not None
            and ((mag is not None and mag <= maglim)
                 or (mag is None and getattr(comet, 'is_manual', False))))


@main_comet.route('/comets/chart/scene-v1', methods=['GET'])
def comets_chart_scene_v1():
    comets = _chart_comets_query().all()
    _, _, _, dso_maglim = get_fld_size_mags_from_request()
    if dso_maglim < 16.0:
        dso_maglim = 16.0
    comets = [
        c for c in comets
        if _comet_visible_on_chart(c, dso_maglim)
    ]

    scene = build_scene_v1()
    scene_meta = scene.setdefault('meta', {})
    scene_objects = scene.setdefault('objects', {})
    highlights = scene_objects.setdefault('highlights', [])

    for comet in comets:
        highlights.append(
            build_comet_highlight(
                highlight_id=CHART_COMET_PREFIX + str(comet.id),
                label=comet.designation,
                ra=comet.cur_ra,
                dec=comet.cur_dec,
                mag=_chart_comet_magnitude(comet),
                tail_pa=comet.cur_tail_pa,
            )
        )

    scene_meta['object_context'] = {
        'kind': 'comets',
        'count': len(comets),
    }
    return jsonify(scene)


@main_comet.route('/comets/chart-pdf', methods=['GET', 'POST'])
@csrf.exempt
def comets_chart_pdf():
    comets = _chart_comets_query().all()
    highlights_pos_list = [
        (x.cur_ra, x.cur_dec, CHART_COMET_PREFIX + str(x.id), x.designation,
         {'mag': _chart_comet_magnitude(x), 'tail_pa': x.cur_tail_pa})
        for x in comets if x.cur_ra is not None and x.cur_dec is not None
    ]

    img_bytes = common_chart_pdf_img(
        None, None, highlights_pos_list=highlights_pos_list,
        highlights_style='comet', highlights_size=1.0,
    )

    return send_file(img_bytes, mimetype='application/pdf')


# Values of the embed argument of pages shown in a panel next to a map
_MAP_PANEL_EMBEDS = ('panel', 'comets', 'fc')


def _redirect_comet_out_of_db(comet_id):
    """New comets are known to MPC before they get to the db, only their info page works."""
    if find_mpc_comet(comet_id) is None:
        abort(404)
    args = {key: value for key, value in request.args.items() if key not in ('seltab', 'range')}
    return redirect(url_for('main_comet.comet_info', comet_id=comet_id, **args))


def _render_comet_out_of_db(comet):
    ra, dec = get_mpc_comet_position(comet, datetime.now(utc))
    return render_template('main/solarsystem/comet_info.html', type='out_of_db', comet=comet, embed=request.args.get('embed'),
                           comet_ra=ra_to_str_short(ra.radians), comet_dec=dec_to_str_short(dec.radians),
                           constellation=Constellation.get_constellation_by_position(ra.radians, dec.radians),
                           has_light_curve=_has_comet_magnitude_params(comet), chart_theme=session.get('theme', 'dark'))


@main_comet.route('/comet/<string:comet_id>/seltab')
def comet_seltab(comet_id):
    """View a comet seltab."""
    comet = Comet.query.filter_by(comet_id=comet_id).first()
    if not comet:
        return _redirect_comet_out_of_db(comet_id)

    seltab = request.args.get('seltab', None)
    embed = request.args.get('embed')

    if not seltab and embed:
        seltab = session.get('comet_embed_seltab', None)

    if seltab == 'cobs' or not seltab and embed == 'comets':
        return _do_redirect('main_comet.comet_cobs_observations', comet)
    if seltab == 'visibility':
        return _do_redirect('main_comet.comet_visibility', comet)
    if seltab == 'light_curve':
        return _do_redirect('main_comet.comet_light_curve', comet)

    kwargs = {}
    if is_splitview_supported():
        kwargs['fullscreen' if is_mobile() else 'splitview'] = True
    return _do_redirect('main_comet.comet_info', comet, **kwargs)



@main_comet.route('/comet/<string:comet_id>', methods=['GET', 'POST'])
@main_comet.route('/comet/<string:comet_id>/info', methods=['GET', 'POST'])
@csrf.exempt
def comet_info(comet_id):
    """View a comet info."""
    comet = find_mpc_comet(comet_id)
    if comet is None:
        abort(404)

    if (
        request.method == 'GET'
        and not request.args.get('embed')
        and not request.args.get('fullscreen')
        and not request.args.get('splitview')
        and is_splitview_supported()
    ):
        args = request.args.to_dict(flat=True)
        args['fullscreen' if is_mobile() else 'splitview'] = 'true'
        return redirect(url_for('main_comet.comet_info', comet_id=comet.comet_id, **args))

    comet_db = Comet.query.filter_by(comet_id=comet.comet_id).first()

    if request.args.get('embed') in _MAP_PANEL_EMBEDS:
        # The map is next to the panel
        if comet_db:
            args = {key: value for key, value in request.args.items() if key not in ('fullscreen', 'splitview')}
            return redirect(url_for('main_comet.comet_cobs_observations', comet_id=comet.comet_id, **args))
        return _render_comet_out_of_db(comet)

    form = CometFindChartForm()

    ts = load.timescale(builtin=True)
    eph = load('de421.bsp')
    sun, earth = eph['sun'], eph['earth']

    body = sun + mpc.comet_orbit(comet, ts, GM_SUN)

    common_prepare_date_from_to(form)

    if not form.date_from.data or not form.date_to.data:
        today = datetime.today()
        form.date_from.data = today
        form.date_to.data = today + timedelta(days=7)

    t = ts.now()
    traj_from, traj_to = None, None
    if (form.date_from.data is not None) and (form.date_to.data is not None) and form.date_from.data < form.date_to.data:
        d1 = datetime(form.date_from.data.year, form.date_from.data.month, form.date_from.data.day)
        d2 = datetime(form.date_to.data.year, form.date_to.data.month, form.date_to.data.day)
        today = date.today()
        if today < d1.date():
            t = ts.from_datetime(d1.replace(tzinfo=utc))
        elif today > d2.date():
            t = ts.from_datetime(d2.replace(tzinfo=utc))

        traj_from, traj_to = d1.date().isoformat(), d2.date().isoformat()

    comet_ra_ang, comet_dec_ang, distance = earth.at(t).observe(body).radec()
    comet_ra = comet_ra_ang.radians
    comet_dec = comet_dec_ang.radians

    common_ra_dec_dt_fsz_from_request(form, comet_ra, comet_dec)

    chart_control = common_prepare_chart_data(form)

    embed = request.args.get('embed')
    if embed:
        session['comet_embed_seltab'] = 'info'

    default_chart_iframe_url = url_for('main_comet.comet_cobs_observations',
                                       back=request.args.get('back'), back_id=request.args.get('back_id'),
                                       comet_id=comet.comet_id, embed='comets', allow_back='false')

    show_obs_log = show_observation_log()

    prev_wrap, cur_wrap, next_wrap = create_navigation_wrappers(comet_db) if comet_db else (None, None, None)

    return render_template('main/solarsystem/comet_info.html', chart_form=form, type='info', comet=comet, comet_ra=comet_ra, comet_dec=comet_dec,
                           chart_control=chart_control, traj_from=traj_from, traj_to=traj_to, embed=embed, default_chart_iframe_url=default_chart_iframe_url,
                           show_obs_log=show_obs_log, prev_wrap=prev_wrap, cur_wrap=cur_wrap, next_wrap=next_wrap)


@main_comet.route('/comet/<string:comet_id>/switch-observed-list', methods=['GET'])
@login_required
def comet_switch_observed_list(comet_id):
    comet = Comet.query.filter_by(comet_id=comet_id).first()
    if comet is None:
        abort(404)

    observed_list = ObservedList.create_get_observed_list_by_user_id(current_user.id)
    observed_list_item = ObservedListItem.query.filter_by(
        observed_list_id=observed_list.id,
        comet_id=comet.id,
    ).first()
    if observed_list_item:
        db.session.delete(observed_list_item)
        result = 'off'
    else:
        db.session.add(observed_list.create_new_comet_item(comet.id))
        result = 'on'
    db.session.commit()
    return jsonify(result=result)


@main_comet.route('/comet/<string:comet_id>/cobs-observations', methods=['GET', 'POST'])
def comet_cobs_observations(comet_id):
    """View a comet observations from cobs."""
    comet = Comet.query.filter_by(comet_id=comet_id).first()
    if comet is None:
        return _redirect_comet_out_of_db(comet_id)

    search_form = SearchCobsForm()

    ret, page, _ = process_paginated_session_search('cobs_observs_page', None, [
        ('items_per_page', search_form.items_per_page)
    ])

    if not ret:
        return redirect(url_for('main_comet.comet_cobs_observations', comet_id=comet_id))

    cobs_observations = CometObservation.query.filter_by(comet_id=comet.id) \
        .order_by(CometObservation.date.desc()).all()

    per_page = get_items_per_page(search_form.items_per_page)

    page_offset = (page - 1) * per_page

    if page_offset < len(cobs_observations):
        page_items = cobs_observations[page_offset:page_offset + per_page]
    else:
        page_items = []

    pagination = Pagination(page=page, per_page=per_page, total=len(cobs_observations), search=False, record_name='cobs_observs',
                            css_framework='semantic', not_passed_args='back',)

    last_mag, last_coma_diameter = None, None
    if len(cobs_observations) > 0:
        last_mag, last_coma_diameter = get_mag_coma_from_observations(cobs_observations)

    if last_mag is not None:
        last_mag = '{:.2f}'.format(last_mag)
    else:
        last_mag = '-'

    if last_coma_diameter is not None:
        last_coma_diameter = '{:.2f}'.format(last_coma_diameter)
    else:
        last_coma_diameter = '-'

    embed = request.args.get('embed')
    if embed:
        session['comet_embed_seltab'] = 'cobs'

    show_obs_log = show_observation_log()

    prev_wrap, cur_wrap, next_wrap = create_navigation_wrappers(comet)

    is_observed = False
    if current_user.is_authenticated:
        observed_list = ObservedList.query.filter_by(user_id=current_user.id).first()
        if observed_list:
            is_observed = ObservedListItem.query.filter_by(
                observed_list_id=observed_list.id,
                comet_id=comet.id,
            ).first() is not None

    print(f'cur_wrap: {cur_wrap._sky_obj.designation}', flush=True)

    return render_template('main/solarsystem/comet_info.html', type='cobs_observations', comet=comet, last_mag=last_mag,
                           last_coma_diameter=last_coma_diameter, cobs_observations=enumerate(page_items),
                           page_offset=page_offset, pagination=pagination, search_form=search_form, embed=embed,
                           show_obs_log=show_obs_log, prev_wrap=prev_wrap, cur_wrap=cur_wrap, next_wrap=next_wrap,
                           is_observed=is_observed)


@main_comet.route('/comet/<string:comet_id>/visibility', methods=['GET', 'POST'])
def comet_visibility(comet_id):
    """View visibility chart for a comet."""
    comet = Comet.query.filter_by(comet_id=comet_id).first()
    if comet is None:
        return _redirect_comet_out_of_db(comet_id)

    embed = request.args.get('embed', None)
    if embed:
        session['comet_embed_seltab'] = 'visibility'

    # Resolve location and prepare visibility parameters
    city_name, lat, lon = resolve_chart_city_lat_lon()
    chart_theme = session.get('theme', 'dark')
    chart_date = get_chart_datetime().strftime('%Y-%m-%d')

    # Calculate rise/transit/set times
    rise_transit_set = get_rise_transit_set_utc(
        location_name=city_name,
        latitude=lat,
        longitude=lon,
        elevation=0,
        date_str=chart_date,
        ra=comet.cur_ra,
        dec=comet.cur_dec,
        object_label=comet.designation
    )

    show_obs_log = show_observation_log()

    prev_wrap, cur_wrap, next_wrap = create_navigation_wrappers(comet)

    return render_template('main/solarsystem/comet_info.html', type='visibility', comet=comet,
                           embed=embed, show_obs_log=show_obs_log, prev_wrap=prev_wrap, cur_wrap=cur_wrap, next_wrap=next_wrap,
                           location_city_name=city_name, location_lat=lat, location_lon=lon,
                           chart_theme=chart_theme, chart_date=chart_date,
                           rise_transit_set=rise_transit_set,
                           )


@main_comet.route('/comet/<string:comet_id>/light-curve', methods=['GET'])
def comet_light_curve(comet_id):
    """View predicted light curve of a comet together with COBS observations."""
    comet = Comet.query.filter_by(comet_id=comet_id).first()
    if comet is None:
        return _redirect_comet_out_of_db(comet_id)

    embed = request.args.get('embed', None)
    if embed:
        session['comet_embed_seltab'] = 'light_curve'

    show_obs_log = show_observation_log()

    prev_wrap, cur_wrap, next_wrap = create_navigation_wrappers(comet)

    return render_template('main/solarsystem/comet_info.html', type='light_curve', comet=comet,
                           embed=embed, show_obs_log=show_obs_log, prev_wrap=prev_wrap, cur_wrap=cur_wrap, next_wrap=next_wrap,
                           chart_theme=session.get('theme', 'dark'),
                           light_curve_range=parse_light_curve_range(request.args.get('range')),
                           light_curve_ranges=LIGHT_CURVE_RANGES)


@main_comet.route('/comet/<string:comet_id>/light-curve-img', methods=['GET'])
def comet_light_curve_img(comet_id):
    mpc_comet = find_mpc_comet(comet_id)
    if mpc_comet is None or not _has_comet_magnitude_params(mpc_comet):
        abort(404)

    cursor_dt = get_chart_datetime().astimezone(utc)
    dates = light_curve_dates(cursor_dt, parse_light_curve_range(request.args.get('range')))
    magnitudes = eval_comet_light_curve(mpc_comet, dates)

    observations = []
    comet = Comet.query.filter_by(comet_id=comet_id).first()
    if comet is not None:
        cobs_observations = CometObservation.query.filter_by(comet_id=comet.id) \
            .filter(CometObservation.date >= dates[0].replace(tzinfo=None)) \
            .filter(CometObservation.date <= dates[-1].replace(tzinfo=None)) \
            .all()
        observations = [(o.date.replace(tzinfo=utc), o.mag) for o in cobs_observations if o.date is not None]

    svg = create_light_curve_svg(dates, magnitudes, cursor_dt=cursor_dt, observations=observations,
                                 theme=request.args.get('theme', 'dark'), title=mpc_comet['designation'],
                                 model_label=gettext('Prediction'), observations_label='COBS',
                                 x_label=gettext('Date'), y_label=gettext('Magnitude'))
    return Response(svg, mimetype='image/svg+xml')


def _has_comet_magnitude_params(mpc_comet):
    g, k = mpc_comet['magnitude_g'], mpc_comet['magnitude_k']
    return g is not None and k is not None and np.isfinite(g) and np.isfinite(k)


@main_comet.route('/comet/<string:comet_id>/chart/scene-v1', methods=['GET'])
def comet_chart_scene_v1(comet_id):
    comet = find_mpc_comet(comet_id)
    if comet is None:
        abort(404)

    comet_ra = to_float(request.args.get('obj_ra'), None)
    comet_dec = to_float(request.args.get('obj_dec'), None)
    request_dt = request.args.get('dt', None)
    if request_dt is not None:
        try:
            dt = datetime.fromisoformat(request_dt)
            comet_ra, comet_dec = get_comet_radec(comet_id, dt)
        except ValueError:
            pass

    scene = build_scene_v1()
    scene_meta = scene.setdefault('meta', {})
    scene_objects = scene.setdefault('objects', {})
    highlights = scene_objects.setdefault('highlights', [])
    scene_objects.setdefault('trajectories', [])
    cur_theme = session.get('theme')

    if comet_ra is not None and comet_dec is not None:
        highlights.append(
            build_cross_highlight(highlight_id=CHART_COMET_PREFIX + str(comet_id), label=comet.designation, ra=comet_ra, dec=comet_dec, theme_name=cur_theme,)
        )

    scene_meta['trajectory_source'] = _comet_trajectory_descriptor(comet_id, comet)

    scene_meta['object_context'] = {
        'kind': 'comet',
        'id': str(comet_id),
        'ra': float(comet_ra) if comet_ra is not None else None,
        'dec': float(comet_dec) if comet_dec is not None else None,
    }
    return jsonify(scene)


def _comet_trajectory_source(comet_id, comet, traj_from, traj_to):
    """Geocentric trajectory source, raises TrajectoryRequestError for an invalid interval."""
    dt_from, dt_to = normalize_interval(traj_from, traj_to)
    return TrajectorySource(
        kind='comet',
        object_id=str(comet_id),
        label=comet['designation'],
        trajectory_id='COMET_TRAJ_' + str(comet_id),
        trajectory_type='comet',
        elements=orbit_elements(comet, COMET_ELEMENT_FIELDS),
        build_body=lambda ts, sun: sun + mpc.comet_orbit(comet, ts, GM_SUN),
        observer=None,
        dt_from=dt_from,
        dt_to=dt_to,
        with_sun=True,
    )


def _comet_trajectory_descriptor(comet_id, comet):
    traj_from, traj_to = request.args.get('traj_from'), request.args.get('traj_to')
    if not traj_from or not traj_to:
        return None
    try:
        source = _comet_trajectory_source(comet_id, comet, traj_from, traj_to)
    except TrajectoryRequestError:
        return None
    return build_descriptor(source, url_for('main_comet.comet_chart_trajectory_v1', comet_id=comet_id))


@main_comet.route('/comet/<string:comet_id>/chart/trajectory-v1', methods=['GET'])
def comet_chart_trajectory_v1(comet_id):
    comet = find_mpc_comet(comet_id)
    if comet is None:
        abort(404)
    try:
        source = _comet_trajectory_source(comet_id, comet, request.args.get('traj_from'), request.args.get('traj_to'))
    except TrajectoryRequestError as e:
        return trajectory_error_response(400, str(e))
    try:
        payload = get_trajectory_payload(source)
    except TrajectoryEvaluationError as e:
        return trajectory_error_response(422, str(e))
    return trajectory_json_response(payload)


@main_comet.route('/comet/<string:comet_id>/chart-pdf', methods=['GET', 'POST'])
@csrf.exempt
def comet_chart_pdf(comet_id):
    comet = find_mpc_comet(comet_id)
    if comet is None:
        abort(404)

    # comet_ra = to_float(request.args.get('obj_ra'), None)
    # comet_dec = to_float(request.args.get('obj_dec'), None)

    trajectory = None
    d1, d2 = get_trajectory_dates_from_request()
    if d1 is not None:
        # Compute the trajectory here, so fchart3 can smooth it for the PDF projection.
        ts = load.timescale(builtin=True)
        eph = load('de421.bsp')
        sun, earth = eph['sun'], eph['earth']
        body = sun + mpc.comet_orbit(comet, ts, GM_SUN)
        trajectory = build_refinable_trajectory(d1, d2, ts, earth, body, is_comet=True, sun=sun)

    img_bytes = common_chart_pdf_img(None, None, trajectory=trajectory)

    return send_file(img_bytes, mimetype='application/pdf')


@main_comet.route('/comet/<string:comet_id>')
@main_comet.route('/comet/<string:comet_id>/catalogue_data')
def comet_catalogue_data(comet_id):
    """View a comet catalog info."""
    comet = find_mpc_comet(comet_id)
    if comet is None:
        abort(404)
    return redirect(url_for('main_comet.comet_info', comet_id=comet.comet_id, **request.args.to_dict(flat=True)))


@main_comet.route('/comet/<string:comet_id>/observation-log', methods=['GET', 'POST'])
def comet_observation_log(comet_id):
    comet = Comet.query.filter_by(comet_id=comet_id).first()
    if comet is None:
        abort(404)

    back = request.args.get('back')
    back_id = request.args.get('back_id')
    observing_session = find_observing_session(back, back_id)

    form = ObservationLogForm()
    assign_equipment_choices(form)
    observation = observing_session.find_observation_by_comet_id(comet.id)
    is_new_observation_log = observation is None

    if is_new_observation_log:
        date_from = datetime.now()
        if date_from.date() != observing_session.date_from.date() and date_from.date() != observing_session.date_to.date():
            date_from = observing_session.date_from

        observation = Observation(
            observing_session_id=observing_session.id,
            target_type=ObservationTargetType.COMET,
            comet_id=comet.id,
            date_from=date_from,
            date_to=date_from,
            notes=form.notes.data if form.notes.data else '',
            telescope_id = form.telescope.data if form.telescope.data != -1 else None,
            eyepiece_id = form.eyepiece.data if form.eyepiece.data != -1 else None,
            filter_id = form.filter.data if form.filter.data != -1 else None,
            create_by=current_user.id,
            update_by=current_user.id,
            create_date=datetime.now(),
            update_date=datetime.now(),
        )

    if request.method == 'POST':
        if form.validate_on_submit():
            observation.notes = form.notes.data
            observation.telescope_id = form.telescope.data if form.telescope.data != -1 else None
            observation.eyepiece_id = form.eyepiece.data if form.eyepiece.data != -1 else None
            observation.filter_id = form.filter.data if form.filter.data != -1 else None
            observation.date_from = combine_observing_session_date_time(observing_session, form.date_from.data, form.time_from.data)
            observation.update_by = current_user.id
            observation.update_date = datetime.now()
            db.session.add(observation)
            db.session.commit()
            flash('Observation log successfully updated', 'form-success')
            return redirect(url_for('main_comet.comet_observation_log', comet_id=comet_id, back=back, back_id=back_id, embed=request.args.get('embed')))
    else:
        form.notes.data = observation.notes
        if observation.telescope_id:
            form.telescope.data = observation.telescope_id
        elif observing_session.default_telescope_id is not None:
            form.telescope.data = observing_session.default_telescope_id
        else:
            form.telescope.data = -1
        form.eyepiece.data = observation.eyepiece_id if observation.eyepiece_id is not None else -1
        form.filter.data = observation.filter_id if observation.filter_id is not None else -1
        form.date_from.data = observation.date_from
        form.time_from.data = observation.date_from

    embed = request.args.get('embed')
    if embed:
        session['comet_embed_seltab'] = 'obs_log'

    prev_wrap, cur_wrap, next_wrap = create_navigation_wrappers(comet)

    return render_template('main/solarsystem/comet_info.html', type='observation_log', comet=comet, form=form,
                           embed=embed, is_new_observation_log=is_new_observation_log, observing_session=observing_session,
                           back=back, back_id=back_id, has_observations=False, show_obs_log=True,
                           prev_wrap=prev_wrap, cur_wrap=cur_wrap, next_wrap=next_wrap)


@main_comet.route('/comet/<string:comet_id>/observation-log-delete', methods=['GET', 'POST'])
def comet_observation_log_delete(comet_id):
    comet = Comet.query.filter_by(comet_id=comet_id).first()
    if comet is None:
        abort(404)

    back = request.args.get('back')
    back_id = request.args.get('back_id')
    observing_session = find_observing_session(back, back_id)

    observation = observing_session.find_observation_by_comet_id(comet.id)

    if observation is not None:
        db.session.delete(observation)
        db.session.commit()

    flash('Observation log deleted.', 'form-success')
    return redirect(url_for('main_comet.comet_observation_log', comet_id=comet_id, back=back, back_id=back_id))


def _check_in_mag_interval(mag, mag_interval):
    if mag_interval[0] > mag:
        return mag_interval[0]
    if mag_interval[1] < mag:
        return mag_interval[1]
    return mag


def _do_redirect(url, comet, splitview=False, fullscreen=False):
    back = request.args.get('back')
    back_id = request.args.get('back_id')
    embed = request.args.get('embed', None)
    fullscreen = 'true' if fullscreen else request.args.get('fullscreen')
    splitview = 'true' if splitview else request.args.get('splitview')
    season = request.args.get('season')
    dt = request.args.get('dt')
    return redirect(url_for(url, comet_id=comet.comet_id, back=back, back_id=back_id, fullscreen=fullscreen, splitview=splitview, embed=embed, season=season, dt=dt))
