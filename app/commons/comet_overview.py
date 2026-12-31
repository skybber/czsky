"""Current state, visibility in the night, next events and light curve of a comet for its overview."""
import math
from datetime import datetime, timedelta, timezone

import numpy as np
from skyfield.constants import GM_SUN_Pitjeva_2005_km3_s2 as GM_SUN
from skyfield.data import mpc

from app.commons.comet_utils import COMET_ORBIT_FIELDS
from app.commons.light_curve_utils import comet_light_curve
from app.commons.night_events import get_ephemeris, get_timescale, skyfield_observer
from app.commons.planet_events import course_graph, local_extremes, visible_ranges
from app.commons.planet_moon_events import current_night, night_start
from app.commons.planet_overview import body_nights, describe_body, observe_days

EVENT_DAYS = 400
# A fading comet can have a small secondary maximum, which is not interesting.
MIN_BRIGHTENING_MAG = 0.2

# The prediction is shifted to the recent observations, which are often fainter or brighter by a few magnitudes.
SHIFT_DAYS = 30
SHIFT_MIN_OBSERVATIONS = 3
SHIFT_MIN_OBSERVERS = 2
# The shifted prediction is not reliable for a longer time, comets seldom keep the predicted trend.
SHIFT_FORECAST_DAYS = 90


def _has_numbers(mpc_comet, fields):
    values = [getattr(mpc_comet, field, None) for field in fields]
    return all(value is not None and math.isfinite(value) for value in values)


def has_comet_orbit(mpc_comet):
    return mpc_comet is not None and _has_numbers(mpc_comet, COMET_ORBIT_FIELDS)


def _magnitudes(mpc_comet, dates):
    if not _has_numbers(mpc_comet, ('magnitude_g', 'magnitude_k')):
        return None
    magnitudes = comet_light_curve(mpc_comet, dates)
    return magnitudes if np.isfinite(magnitudes).all() else None


def _observer_name(notes):
    """COBS notes begin with the name of the observer: "T. Yusa, 0.05-m Refractor + CCD"."""
    return (notes or '').split(',')[0].strip().casefold()


def get_prediction_shift(mpc_comet, observations, dt):
    """
    Difference of the recent observations (tuples of an aware datetime, magnitude and notes) and the prediction.

    Each observation is compared with the prediction for its own date. The result is the median of the medians of the
    observers, so neither an outlier nor one diligent observer decides. None if there are not enough observations.
    """
    recent = [x for x in observations if x[1] is not None and dt - timedelta(days=SHIFT_DAYS) <= x[0] <= dt]
    if len(recent) < SHIFT_MIN_OBSERVATIONS:
        return None
    # The brightness is evaluated for arrays, there are always more dates here.
    predicted = _magnitudes(mpc_comet, [x[0] for x in recent])
    if predicted is None:
        return None
    by_observer = {}
    for (_, mag, notes), prediction in zip(recent, predicted):
        by_observer.setdefault(_observer_name(notes), []).append(mag - float(prediction))
    if len(by_observer) < SHIFT_MIN_OBSERVERS:
        return None
    return {
        'mag': float(np.median([np.median(differences) for differences in by_observer.values()])),
        'observations': len(recent),
        'observers': len(by_observer),
    }


def _motion(body, dt, latitude, longitude):
    """Apparent motion in arc minutes per hour and its position angle for the observer."""
    eph = get_ephemeris()
    t = get_timescale().from_datetimes([dt, dt + timedelta(hours=1)])
    ra, dec, _ = (eph['earth'] + skyfield_observer(latitude, longitude)).at(t).observe(body).radec()
    (ra1, ra2), (dec1, dec2) = ra.radians, dec.radians
    east = math.cos(dec2) * math.sin(ra2 - ra1)
    north = math.sin(dec2) * math.cos(dec1) - math.cos(dec2) * math.sin(dec1) * math.cos(ra2 - ra1)
    return {
        'arcmin_per_hour': math.degrees(math.asin(min(1.0, math.hypot(east, north)))) * 60,
        'position_angle': math.degrees(math.atan2(east, north)) % 360,
    }


def perihelion_datetime(mpc_comet):
    day = float(mpc_comet.perihelion_day)
    return (datetime(int(mpc_comet.perihelion_year), int(mpc_comet.perihelion_month), 1, tzinfo=timezone.utc)
            + timedelta(days=day - 1))


def _events(mpc_comet, body, dt, latitude, longitude, shift):
    position, _ = observe_days(body, dt, EVENT_DAYS)
    magnitudes = _magnitudes(mpc_comet, [dt + timedelta(days=i) for i in range(EVENT_DAYS + 1)])

    found = []
    perihelion = perihelion_datetime(mpc_comet)
    if dt <= perihelion <= dt + timedelta(days=EVENT_DAYS):
        found.append(('perihelion', (perihelion - dt) / timedelta(days=1)))
    distances = position.distance().au
    approaches = local_extremes(distances, -1)
    if approaches:
        found.append(('closest', min(approaches, key=lambda x: x[1])[0]))
    if magnitudes is not None:
        peaks = [x for x in local_extremes(magnitudes, -1) if x[1] <= magnitudes[0] - MIN_BRIGHTENING_MAG]
        if peaks:
            found.append(('brightest', min(peaks, key=lambda x: x[1])[0]))

    events = []
    for kind, index in sorted(found, key=lambda x: x[1]):
        event_dt = dt + timedelta(days=float(index))
        event = {'type': kind, 'dt': event_dt, 'mag': None}
        if magnitudes is not None:
            event['mag'] = float(np.interp(index, range(len(magnitudes)), magnitudes))
            if shift is not None and index <= SHIFT_FORECAST_DAYS:
                event['mag'] += shift['mag']
        if kind == 'closest':
            event['distance_au'] = float(np.interp(index, range(len(distances)), distances))
        night = body_nights({'body': body}, latitude, longitude, night_start(current_night(event_dt, longitude), longitude))
        event['window'] = night['bodies']['body']['window']
        ra, dec, _ = get_ephemeris()['earth'].at(get_timescale().from_datetime(event_dt)).observe(body).radec()
        event.update(ra=float(ra.radians), dec=float(dec.radians))
        events.append(event)
    return events


def _light_curve(mpc_comet, body, observations, dt, half_range, latitude, longitude, shift):
    """Values for the graph: the prediction, the prediction shifted to the observations and the observations."""
    start = dt.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=half_range)
    days = 2 * half_range
    magnitudes = _magnitudes(mpc_comet, [start + timedelta(days=i) for i in range(days + 1)])
    if magnitudes is None:
        return None, None
    magnitudes = [round(float(x), 2) for x in magnitudes]

    points = []
    for observed_dt, mag, _ in observations:
        day = (observed_dt - start) / timedelta(days=1)
        if mag is not None and 0 <= day <= days:
            points.append((day, mag))

    shifted, shifted_from = [], None
    if shift is not None:
        shifted_from = max(0, half_range - SHIFT_DAYS)
        shifted = [round(x + shift['mag'], 2) for x in magnitudes[shifted_from:half_range + SHIFT_FORECAST_DAYS + 1]]

    course = {
        'start': start,
        'days': days,
        'now': half_range,
        'mag': magnitudes,
        'shifted': shifted,
        'shifted_from': shifted_from,
        'visible': visible_ranges(body, start.date(), days, latitude, longitude),
    }
    graph = course_graph(magnitudes, is_inverted=True, min_span=1.0, others=[*shifted, *(mag for _, mag in points)])
    to_percent = graph['to_percent']
    if shifted:
        graph['shifted_path'] = 'M' + 'L'.join(f'{shifted_from + i} {to_percent(mag):.1f}' for i, mag in enumerate(shifted))
    # Lines of zero length with round caps are dots, which are not deformed by the stretched graph.
    graph['points_path'] = ''.join(f'M{day:.2f} {to_percent(mag):.1f}h0' for day, mag in points)
    graph['marks'] = []
    perihelion_day = (perihelion_datetime(mpc_comet) - start) / timedelta(days=1)
    if 0 <= perihelion_day <= days:
        graph['marks'].append((perihelion_day / days * 100, to_percent(magnitudes[round(perihelion_day)])))
    return course, graph


def describe_comet(mpc_comet, observations, dt, half_range, latitude, longitude):
    """
    Everything computed for the overview; dt is an aware UTC datetime, half_range is in days, observations are tuples
    of an aware datetime, magnitude and notes.
    """
    eph = get_ephemeris()
    body = eph['sun'] + mpc.comet_orbit(mpc_comet, get_timescale(), GM_SUN)
    item, night = describe_body(body, dt, latitude, longitude)
    shift = get_prediction_shift(mpc_comet, observations, dt)
    course, graph = _light_curve(mpc_comet, body, observations, dt, half_range, latitude, longitude, shift)
    item.update(
        motion=_motion(body, dt, latitude, longitude),
        perihelion=perihelion_datetime(mpc_comet),
        perihelion_distance_au=float(mpc_comet.perihelion_distance_au),
        predicted_mag=course['mag'][half_range] if course else None,
    )
    return {
        'item': item,
        'night': night,
        'events': _events(mpc_comet, body, dt, latitude, longitude, shift),
        'course': course,
        'graph': graph,
        'shift': shift,
    }
