import math
from io import BytesIO
from functools import lru_cache

import re
import datetime
import calendar
from bs4 import BeautifulSoup
from sqlalchemy.exc import IntegrityError
import numpy as np
import pandas as pd
import requests

from datetime import datetime, timedelta
import datetime as dt_module

from skyfield.api import load
from skyfield.data import mpc
from skyfield.constants import GM_SUN_Pitjeva_2005_km3_s2 as GM_SUN
from skyfield.api import position_from_radec, load_constellation_map

from fchart3.astro.astrocalc import pos_angle

from flask import (
    current_app,
)

from app import db
from app.models import (
    Comet,
    CometObservation,
    Constellation,
)
from imports.import_utils import progress

utc = dt_module.timezone.utc

COBS_EXCLUDED_NOTE_FRAGMENT = 'A. Shibaev'

# comets intended to be periodically updated, so it is not part of import package

all_comets = None
all_comets_expiration = datetime.now() + timedelta(days=1)

COMET_ORBIT_FIELDS = (
    'perihelion_year', 'perihelion_month', 'perihelion_day', 'perihelion_distance_au',
    'eccentricity', 'argument_of_perihelion_degrees',
    'longitude_of_ascending_node_degrees', 'inclination_degrees',
)


def load_comets_dataframe(content):
    """
    Parse comet elements in the MPC format, skipping records without a valid perihelion year.

    A single malformed record (MPC has published one with '****' as the year) would otherwise turn
    the whole year column into strings, which breaks the orbits of all comets.
    """
    lines = [line for line in content.splitlines(keepends=True) if line.strip()]
    valid_lines = [line for line in lines if re.fullmatch(rb'\s*-?\d+', line[14:18])]
    if len(valid_lines) < len(lines):
        current_app.logger.warning('Skipped {} malformed comet records.'.format(len(lines) - len(valid_lines)))
    return mpc.load_comets_dataframe_slow(BytesIO(b''.join(valid_lines)))


def manual_comet_row(comet):
    """Use the same element interface as the Skyfield MPC loader."""
    return pd.Series({column.name: getattr(comet, column.name) for column in Comet.__table__.columns})


def include_manual_comets(catalogue):
    # Read these on every call: edits must be visible across web workers without
    # waiting for the external catalogue cache to expire.
    manual = Comet.query.filter_by(is_manual=True).all()
    if not manual:
        return catalogue
    rows = pd.DataFrame([manual_comet_row(comet) for comet in manual])
    catalogue = catalogue.loc[~catalogue['comet_id'].isin(rows['comet_id'])]
    return pd.concat([catalogue, rows], ignore_index=True).set_index('designation', drop=False)


def evaluate_comet_magnitude(comet, dist_earth, dist_sun):
    g, k = comet.magnitude_g, comet.magnitude_k
    if g is None or k is None or not math.isfinite(g) or not math.isfinite(k):
        return None
    return float(g + 5.0 * np.log10(dist_earth) + 2.5 * k * np.log10(dist_sun))


def refresh_manual_comet(comet):
    """Calculate the public position and brightness before saving an edit."""
    ts = load.timescale(builtin=True)
    eph = load('de421.bsp')
    sun, earth = eph['sun'], eph['earth']
    t = ts.now()
    body = sun + mpc.comet_orbit(manual_comet_row(comet), ts, GM_SUN)
    observed = earth.at(t).observe(body)
    ra, dec, distance = observed.radec()
    comet.cur_ra, comet.cur_dec = ra.radians, dec.radians
    if not math.isfinite(comet.cur_ra) or not math.isfinite(comet.cur_dec):
        raise ValueError('The elements do not produce a finite position.')
    sun_ra, sun_dec, _ = earth.at(t).observe(sun).radec()
    comet.cur_tail_pa = pos_angle(comet.cur_ra, comet.cur_dec, sun_ra.radians, sun_dec.radians)
    const_code = load_constellation_map()(position_from_radec(ra.hours, dec.degrees))
    constellation = Constellation.get_constellation_by_iau_code(const_code)
    comet.cur_constell_id = constellation.id if constellation else None
    comet.eval_mag = evaluate_comet_magnitude(comet, distance.au, sun.at(t).observe(body).distance().au)
    comet.mag = comet.real_mag if comet.real_mag is not None else comet.eval_mag


def _normalize_to_300s(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=utc)

    timestamp = dt.timestamp()
    floored = math.floor(timestamp / 300) * 300
    return datetime.fromtimestamp(floored, tz=dt.tzinfo)


@lru_cache(maxsize=100)
def _get_comet_cached(comet_id: str, dt: datetime, manual_elements=None):
    if manual_elements is None:
        comet = find_mpc_comet(comet_id)
    else:
        comet = pd.Series(dict(zip(COMET_ORBIT_FIELDS, manual_elements)))
        comet['designation'] = comet_id
    ts = load.timescale(builtin=True)
    eph = load('de421.bsp')
    sun, earth = eph['sun'], eph['earth']

    body = sun + mpc.comet_orbit(comet, ts, GM_SUN)

    t = ts.from_datetime(dt.replace(tzinfo=utc))
    comet_ra_ang, comet_dec_ang, distance = earth.at(t).observe(body).radec()
    return comet_ra_ang.radians, comet_dec_ang.radians


def get_comet_radec(comet_id: str, dt: datetime):
    normalized_dt = _normalize_to_300s(dt)
    manual = Comet.query.filter_by(comet_id=comet_id, is_manual=True).first()
    # The elements form part of the cache key, including in other web workers.
    elements = tuple(getattr(manual, field) for field in COMET_ORBIT_FIELDS) if manual else None
    return _get_comet_cached(comet_id, normalized_dt, elements)


def get_mag_coma_from_observations(observs):
    mag, coma_diameter = None, None
    if len(observs) > 0:
        n = 1
        mag = observs[0].mag
        coma_diameter = observs[0].coma_diameter
        first_dt = observs[0].date
        for o in observs[1:5]:
            if (first_dt - o.date).days > 2:
                break
            n += 1
            if o.mag is not None:
                mag = (mag+o.mag) if mag is not None else mag
            if o.coma_diameter is not None:
                coma_diameter = (coma_diameter + o.coma_diameter) if coma_diameter is not None else o.coma_diameter
        if mag is not None:
            mag = mag / n
        if coma_diameter is not None:
            coma_diameter = coma_diameter / n

    return mag, coma_diameter


def fetch_recent_cobs_observations(comet_id: int | None, limit=5):
    if comet_id is None:
        return []

    observations = (
        CometObservation.query.filter_by(comet_id=comet_id)
        .order_by(CometObservation.date.desc())
        .limit(limit)
        .all()
    )

    return [
        {
            "obs_date": observation.date.strftime("%Y-%m-%d %H:%M:%S") if observation.date else None,
            "magnitude": observation.mag,
            "coma_diameter": observation.coma_diameter,
            "comment": observation.notes,
        }
        for observation in observations
    ]


def _strip_cobs_comet_name(cobs_comet_name):
    return cobs_comet_name.split('(')[0].strip() if cobs_comet_name else ''


def _cobs_comet_name_candidates(cobs_comet_name):
    comet_name = _strip_cobs_comet_name(cobs_comet_name)
    if not comet_name:
        return []

    candidates = [comet_name]

    numbered_match = re.match(r'^(\d+[A-Z]/\S+)\s+\d+$', comet_name)
    if numbered_match:
        candidates.append(numbered_match.group(1))

    return list(dict.fromkeys(candidates))


def find_comet_by_cobs_name(cobs_comet_name):
    candidates = _cobs_comet_name_candidates(cobs_comet_name)
    for comet_name in candidates:
        comet = Comet.query.filter(Comet.designation.ilike(comet_name)).first()
        if comet:
            return comet

        comet = Comet.query.filter(Comet.designation.ilike(comet_name + '%')).first()
        if comet:
            return comet

    for comet_name in candidates[1:]:
        comet = Comet.query.filter(Comet.designation.ilike(comet_name + ' %')).first()
        if comet:
            return comet

    return None


def get_all_comets(update_cobs_props=True, force_reload=False):
    global all_comets
    global all_comets_expiration
    now = datetime.now()
    if all_comets is None or now > all_comets_expiration or force_reload:
        all_comets_expiration = now + timedelta(days=1)
        with load.open('https://astro.vanbuitenen.nl/cometelements?format=mpc', reload=True) as f:
            # fix problem in coma in CometEls.txt
            all_comets = load_comets_dataframe(f.read().replace(b',', b' '))
            all_comets = (all_comets.sort_values('reference')
                          .groupby('designation', as_index=False).last()
                          .set_index('designation', drop=False))
            all_comets['comet_id'] = np.where(all_comets['designation_packed'].isnull(), all_comets['designation'], all_comets['designation_packed'])
            all_comets['comet_id'] = all_comets['comet_id'].str.replace('/', '')
            all_comets['comet_id'] = all_comets['comet_id'].str.replace(' ', '')

        if update_cobs_props:
            after = datetime.today() - timedelta(days=31)
            for comet in Comet.query.filter_by().all():
                mag, coma_diameter = comet.eval_mag, None
                real_mag = False
                observs = CometObservation.query.filter_by(comet_id=comet.id) \
                                                .filter(CometObservation.date >= after) \
                                                .order_by(CometObservation.date.desc()) \
                                                .all()[:5]

                comet_id = comet.comet_id
                if len(observs) > 0:
                    mag, coma_diameter = get_mag_coma_from_observations(observs)
                    current_app.logger.info('Setup comet mag from COBS comet={} mag={} coma_diameter={}'.format(comet_id, mag, coma_diameter))
                    real_mag = True
                try:
                    all_comets.loc[all_comets['comet_id'] == comet_id, 'mag'] = float('{:.1f}'.format(mag)) if mag else None
                    all_comets.loc[all_comets['comet_id'] == comet_id, 'coma_diameter'] = '{:.1f}\''.format(coma_diameter) if coma_diameter else '-'
                    all_comets.loc[all_comets['comet_id'] == comet_id, 'cur_ra'] = comet.cur_ra_str_short()
                    all_comets.loc[all_comets['comet_id'] == comet_id, 'cur_dec'] = comet.cur_dec_str_short()
                    constell = Constellation.get_constellation_by_id(comet.cur_constell_id)
                    all_comets.loc[all_comets['comet_id'] == comet_id, 'cur_constell'] = constell.iau_code if constell is not None else ''
                    all_comets.loc[all_comets['comet_id'] == comet_id, 'real_mag'] = real_mag
                except Exception:
                    pass

    return include_manual_comets(all_comets)


def find_mpc_comet(comet_id):
    manual = Comet.query.filter_by(comet_id=comet_id, is_manual=True).first()
    if manual:
        return manual_comet_row(manual)
    if comet_id.startswith('manual-'):
        return None
    all_comets = get_all_comets()
    c = all_comets.loc[all_comets['comet_id'] == comet_id]
    if len(c) > 0:
        return c.iloc[0]
    comet = Comet.query.filter_by(comet_id=comet_id).first()
    return manual_comet_row(comet) if comet is not None else None


def get_mpc_comet_position(mpc_comet, dt):
    ts = load.timescale(builtin=True)
    t = ts.from_datetime(dt.replace(tzinfo=utc))
    eph = load('de421.bsp')
    sun, earth = eph['sun'], eph['earth']

    c = sun + mpc.comet_orbit(mpc_comet, ts, GM_SUN)

    comet_ra_ang, comet_dec_ang, distance = earth.at(t).observe(c).radec()
    return comet_ra_ang, comet_dec_ang


def load_all_mpc_comets(reload_comets):
    with load.open(mpc.COMET_URL, reload=reload_comets) as f:
        all_mpc_comets = load_comets_dataframe(f.read())
        all_mpc_comets = (all_mpc_comets.sort_values('reference')
                          .groupby('designation', as_index=False).last()
                          .set_index('designation', drop=False))
        all_mpc_comets['comet_id'] = np.where(all_mpc_comets['designation_packed'].isnull(), all_mpc_comets['designation'], all_mpc_comets['designation_packed'])
        all_mpc_comets['comet_id'] = all_mpc_comets['comet_id'].str.replace('/','')
        all_mpc_comets['comet_id'] = all_mpc_comets['comet_id'].str.replace(' ', '')
        return all_mpc_comets


def _save_comets(comets, show_progress, progress_title):
    try:
        line_cnt = 1
        for comet in comets:
            if show_progress:
                progress(line_cnt, len(comets), progress_title)
            line_cnt += 1
            db.session.add(comet)
        if show_progress:
            print('')
        db.session.commit()
    except IntegrityError as err:
        current_app.logger.error('\nIntegrity error {}'.format(err))
        db.session.rollback()


def import_update_comets(all_mpc_comets, show_progress=False):
    comets = []

    ts = load.timescale(builtin=True)
    eph = load('de421.bsp')
    t = ts.now()

    sun, earth = eph['sun'], eph['earth']
    constellation_at = load_constellation_map()

    for index, mpc_comet in all_mpc_comets.iterrows():
        comet_id = mpc_comet['comet_id']
        
        comet = Comet.query.filter_by(comet_id=comet_id).first()
        if comet is not None and comet.is_manual:
            continue
        if comet is None:
            comet = Comet()
            comet.comet_id = comet_id

            skf_comet = sun + mpc.comet_orbit(mpc_comet, ts, GM_SUN)
            dist_earth = earth.at(t).observe(skf_comet).distance().au
            dist_sun = sun.at(t).observe(skf_comet).distance().au
            m = mpc_comet['magnitude_g'] + 5.0*np.log10(dist_earth) + 2.5*mpc_comet['magnitude_k']*np.log10(dist_sun)
            comet.eval_mag = m

            comet_ra_ang, comet_dec_ang, distance = earth.at(t).observe(skf_comet).radec()
            comet.cur_ra = comet_ra_ang.radians
            comet.cur_dec = comet_dec_ang.radians
            const_code = constellation_at(position_from_radec(comet_ra_ang.radians / np.pi * 12.0, comet_dec_ang.radians / np.pi * 180.0))
            comet.cur_constell_id = Constellation.get_constellation_by_iau_code(const_code).id
            comet.is_disintegrated = False

        comet.designation = mpc_comet['designation']
        comet.number = mpc_comet['number']
        comet.orbit_type = mpc_comet['orbit_type']
        comet.designation_packed = mpc_comet['designation_packed']
        comet.perihelion_year = mpc_comet['perihelion_year']
        comet.perihelion_month = mpc_comet['perihelion_month']
        comet.perihelion_day = mpc_comet['perihelion_day']
        comet.perihelion_distance_au = mpc_comet['perihelion_distance_au']
        comet.eccentricity = mpc_comet['eccentricity']
        comet.argument_of_perihelion_degrees = mpc_comet['argument_of_perihelion_degrees']
        comet.longitude_of_ascending_node_degrees = mpc_comet['longitude_of_ascending_node_degrees']
        comet.inclination_degrees = mpc_comet['inclination_degrees']
        comet.perturbed_epoch_year = mpc_comet['perturbed_epoch_year']
        comet.perturbed_epoch_month = mpc_comet['perturbed_epoch_month']
        comet.perturbed_epoch_day = mpc_comet['perturbed_epoch_day']
        comet.magnitude_g = mpc_comet['magnitude_g']
        comet.magnitude_k = mpc_comet['magnitude_k']
        comet.reference = mpc_comet['reference']
        comets.append(comet)
    _save_comets(comets, show_progress, 'Importing comets...')
    current_app.logger.info('Comets\' updated.')


def update_evaluated_comet_brightness(all_mpc_comets=None, show_progress=False, reload_comets=True):
    if all_mpc_comets is None:
        all_mpc_comets = load_all_mpc_comets(reload_comets)
    all_mpc_comets = include_manual_comets(all_mpc_comets)
    ts = load.timescale(builtin=True)
    eph = load('de421.bsp')
    sun, earth = eph['sun'], eph['earth']
    t = ts.now()

    comets = []
    for index, mpc_comet in all_mpc_comets.iterrows():
        m = 22.0
        try:
            skf_comet = sun + mpc.comet_orbit(mpc_comet, ts, GM_SUN)
            dist_earth = earth.at(t).observe(skf_comet).distance().au
            dist_sun = sun.at(t).observe(skf_comet).distance().au
            m = evaluate_comet_magnitude(mpc_comet, dist_earth, dist_sun)
            current_app.logger.info('Comet: {} de={} ds={} m={} g={}'.format(mpc_comet['designation'], dist_earth, dist_sun, m, mpc_comet['magnitude_k']))
            comet = Comet.query.filter_by(comet_id=mpc_comet['comet_id']).first()
            if comet:
                comet.eval_mag = m
                if comet.is_manual:
                    comet.mag = comet.real_mag if comet.real_mag is not None else m
                comets.append(comet)
        except Exception as err:
            current_app.logger.error('\nError {}'.format(err))
            pass

    _save_comets(comets, show_progress, 'Saving comets...')
    current_app.logger.info('Comets\' evaluated brightness updated.')


def update_comets_cobs_observations():
    r = requests.get('https://cobs.si/recent/')

    soup = BeautifulSoup(r.content, 'html.parser')

    all_comets_text = soup.select('p.text-info')

    month_2_index = { month.lower(): index for index, month in enumerate(calendar.month_abbr) if month }

    for comet_text in all_comets_text:
        parts = comet_text.find_all('strong', recursive=False)
        year_observs = comet_text.select('code', recursive=False)
        if parts and year_observs:
            comet_name = parts[0].select_one('a')
            if not comet_name:
                continue
            comet_name = comet_name.text
            for i in range(1, len(parts)):
                year = parts[i].text
                if (i - 1) < len(year_observs):
                    yo = year_observs[i-1]
                    if year and yo:
                        observs = ' '.join(yo.decode_contents().split()).split('<br/>')
                        month = None
                        for obs in observs:
                            obs_parts = obs.split('(', 1)
                            if len(obs_parts) == 2:
                                obs_items = obs_parts[0].split(',')
                                if len(obs_items) >= 3:
                                    date_month = obs_items[0].split()
                                    if len(date_month) == 2:
                                        month = date_month[0]
                                        day_tms = date_month[1]
                                    else:
                                        day_tms = date_month[0]
                                    mags = re.findall(r'-?\d+(?:\.\d*)?', obs_items[1])
                                    mag = float(mags[0]) if len(mags) > 0 else None
                                    diams = obs_items[2].strip()
                                    notes = obs_parts[1][:obs_parts[1].index(';')-1]

                                    if COBS_EXCLUDED_NOTE_FRAGMENT.casefold() in notes.casefold():
                                        continue

                                    coma_diameter = None
                                    if diams != '':
                                        coma_diameters = re.findall(r'\d+(?:\.\d*)?', diams)
                                        coma_diameter = float(coma_diameters[0]) if len(coma_diameters) > 0 else None
                                        if diams.endswith('"'):
                                            coma_diameter = coma_diameter * 60.0

                                    try:
                                        day_tm = float(day_tms)
                                        day = int(float(day_tm))
                                        hour_tm = (day_tm % 1) * 24
                                        hour = int(hour_tm)
                                        minute_tm = (hour_tm % 1) * 60
                                        minute = int(minute_tm)
                                        second_tm = (minute_tm % 1) * 60
                                        second = int(second_tm)
                                        date = datetime(year=int(year), month=month_2_index[month.lower()], day=day, hour=hour, minute=minute, second=second)
                                    except ValueError:
                                        current_app.logger.error('Can\'t create datetime comet={} year={} month={} day={}'.format(comet_name, year, month, day_tms))
                                        continue

                                    if date is not None:
                                        comet = find_comet_by_cobs_name(comet_name)
                                        if comet:
                                            comet_observation = CometObservation.query.filter_by(comet_id=comet.id, date=date, mag=mag).first()
                                            if not comet_observation:
                                                comet_observation = CometObservation(
                                                    comet_id=comet.id,
                                                    date=date,
                                                    mag=mag,
                                                    coma_diameter=coma_diameter,
                                                    notes=notes
                                                )
                                                try:
                                                    db.session.add(comet_observation)
                                                    db.session.commit()
                                                except IntegrityError as err:
                                                    current_app.logger.error('\nIntegrity error {}'.format(err))
                                                    db.session.rollback()
                                        else:
                                            current_app.logger.warn('Can\'t find comet={}'.format(_strip_cobs_comet_name(comet_name)))

    # update brightness from COBS
    try:
        db.session.commit()
        after = datetime.today() - timedelta(days=31)
        for comet in Comet.query.filter_by().all():
            observs = CometObservation.query.filter_by(comet_id=comet.id) \
                                            .filter(CometObservation.date >= after) \
                                            .order_by(CometObservation.date.desc()) \
                                            .all()[:5]

            if len(observs) > 0:
                mag, coma_diameter = get_mag_coma_from_observations(observs)
                comet.mag = mag
                comet.real_mag = mag
                comet.real_coma_diameter = coma_diameter
                db.session.add(comet)
            else:
                comet.mag = comet.eval_mag
                comet.real_mag = None
                comet.real_coma_diameter = None
                db.session.add(comet)
        db.session.commit()
    except IntegrityError as err:
        current_app.logger.error('\nIntegrity error {}'.format(err))
        db.session.rollback()

    current_app.logger.info('Comets\' cobs observations loaded.')


def update_comets_positions(all_mpc_comets=None, show_progress=False, reload_comets=True):
    if all_mpc_comets is None:
        all_mpc_comets = load_all_mpc_comets(reload_comets)
    all_mpc_comets = include_manual_comets(all_mpc_comets)

    ts = load.timescale(builtin=True)
    eph = load('de421.bsp')
    t = ts.now()

    sun, earth = eph['sun'], eph['earth']
    constellation_at = load_constellation_map()
    sun_ra_ang, sun_dec_ang, _ = earth.at(t).observe(sun).radec()
    sun_ra = sun_ra_ang.radians
    sun_dec = sun_dec_ang.radians

    comets = []

    for db_comet in Comet.query.all():
        c = all_mpc_comets.loc[all_mpc_comets['comet_id'] == db_comet.comet_id]
        mpc_comet = c.iloc[0] if len(c) > 0 else None
        if mpc_comet is not None:
            try:
                skf_comet = sun + mpc.comet_orbit(mpc_comet, ts, GM_SUN)
                ra_ang, dec_ang, distance = earth.at(t).observe(skf_comet).radec()
            except Exception:
                current_app.logger.exception('Position of comet {} failed.'.format(db_comet.comet_id))
                continue
            db_comet.cur_ra = ra_ang.radians
            db_comet.cur_dec = dec_ang.radians
            db_comet.cur_tail_pa = pos_angle(db_comet.cur_ra, db_comet.cur_dec, sun_ra, sun_dec)
            const_code = constellation_at(position_from_radec(ra_ang.radians / np.pi * 12.0, dec_ang.radians / np.pi * 180.0))
            constellation = Constellation.get_constellation_by_iau_code(const_code) if const_code else None
            db_comet.cur_constell_id = constellation.id if constellation else None

            comets.append(db_comet)

    _save_comets(comets, show_progress, 'Saving comets...')
    current_app.logger.info('Comets\' positions updated.')
