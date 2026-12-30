"""Current state, visibility in the night, next oppositions and light curve of a minor planet for its overview."""
from datetime import timedelta

import numpy as np

from app.commons.light_curve_utils import minor_planet_light_curve
from app.commons.minor_planet_utils import get_minor_planet_body
from app.commons.night_events import get_ephemeris, get_timescale
from app.commons.planet_events import course_graph, local_extremes, separation_deg, visible_ranges, wrap_deg, zero_crossings
from app.commons.planet_moon_events import current_night, night_start
from app.commons.planet_overview import altitude_path, body_nights

# Main belt asteroids have an opposition at least every 19 months.
EVENT_DAYS = 800
MAX_OPPOSITIONS = 2
# The greatest brightness is searched around the opposition, which itself can be already over.
PEAK_WINDOW_DAYS = 60
# A smaller shift from the opposition is not worth of mentioning.
MIN_PEAK_SHIFT_DAYS = 4


def _observe(body, start, days):
    datetimes = [start + timedelta(days=i) for i in range(days + 1)]
    earth = get_ephemeris()['earth'].at(get_timescale().from_datetimes(datetimes))
    return earth.observe(body), earth.observe(get_ephemeris()['sun'])


def _magnitudes(minor_planet, mpc_minor_planet, dates):
    if minor_planet.magnitude_H is None:
        return None
    return minor_planet_light_curve(mpc_minor_planet, minor_planet.magnitude_H, minor_planet.magnitude_G, dates,
                                    minor_planet=minor_planet)


def _sky_state(minor_planet, mpc_minor_planet, body, dt, latitude):
    position = get_ephemeris()['earth'].at(get_timescale().from_datetime(dt)).observe(body)
    ra, dec, _ = position.radec()
    # One more date only because the brightness is evaluated for arrays
    magnitudes = _magnitudes(minor_planet, mpc_minor_planet, [dt, dt + timedelta(days=1)])
    return {
        'ra': float(ra.radians),
        'dec': float(dec.radians),
        'mag': float(magnitudes[0]) if magnitudes is not None and np.isfinite(magnitudes[0]) else None,
        'max_altitude': 90.0 - abs(latitude - float(dec.degrees)),
    }


def _events(minor_planet, mpc_minor_planet, body, dt, latitude):
    start = dt - timedelta(days=PEAK_WINDOW_DAYS)
    days = EVENT_DAYS + PEAK_WINDOW_DAYS
    position, sun = _observe(body, start, days)
    from_sun = wrap_deg(position.ecliptic_latlon()[1].degrees - sun.ecliptic_latlon()[1].degrees)
    magnitudes = _magnitudes(minor_planet, mpc_minor_planet, [start + timedelta(days=i) for i in range(days + 1)])

    oppositions = zero_crossings(wrap_deg(from_sun - 180.0))
    found = [('opposition', index) for index in oppositions]
    if magnitudes is not None and np.isfinite(magnitudes).all():
        minima = local_extremes(magnitudes, -1)
        if oppositions:
            for opposition in oppositions:
                near = [x for x in minima if abs(x[0] - opposition) <= PEAK_WINDOW_DAYS]
                peak = min(near, key=lambda x: x[1])[0] if near else opposition
                if abs(peak - opposition) >= MIN_PEAK_SHIFT_DAYS:
                    found.append(('brightest', peak))
        elif minima:
            found.append(('brightest', min(minima, key=lambda x: x[1])[0]))
    # Only one conjunction, the dates without a chance to see the minor planet are less important.
    found += [('conjunction', index) for index in zero_crossings(from_sun) if index >= PEAK_WINDOW_DAYS][:1]

    events = []
    counts = {}
    for kind, index in sorted(found, key=lambda x: x[1]):
        event_dt = start + timedelta(days=float(index))
        if event_dt.date() < dt.date() or counts.get(kind, 0) >= MAX_OPPOSITIONS:
            continue
        counts[kind] = counts.get(kind, 0) + 1
        event = {'type': kind, 'dt': event_dt}
        if kind != 'conjunction':
            event.update(_sky_state(minor_planet, mpc_minor_planet, body, event_dt, latitude))
        events.append(event)
    return events


def _light_curve(minor_planet, mpc_minor_planet, body, dt, half_range, latitude, longitude):
    """Values for the graph of the brightness from half_range days before the date to half_range days after it."""
    start = dt.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=half_range)
    days = 2 * half_range
    magnitudes = _magnitudes(minor_planet, mpc_minor_planet, [start + timedelta(days=i) for i in range(days + 1)])
    if magnitudes is None or not np.isfinite(magnitudes).all():
        return None, None
    magnitudes = [round(float(x), 2) for x in magnitudes]
    position, sun = _observe(body, start, days)
    from_sun = wrap_deg(position.ecliptic_latlon()[1].degrees - sun.ecliptic_latlon()[1].degrees)
    course = {
        'start': start,
        'days': days,
        'now': half_range,
        'mag': magnitudes,
        'visible': visible_ranges(body, start.date(), days, latitude, longitude),
    }
    graph = course_graph(magnitudes, is_inverted=True, min_span=1.0)
    graph['marks'] = [(index / days * 100, graph['to_percent'](magnitudes[round(index)]))
                      for index in zero_crossings(wrap_deg(from_sun - 180.0))]
    return course, graph


def describe_minor_planet(minor_planet, mpc_minor_planet, dt, half_range, latitude, longitude):
    """Everything computed for the overview; dt is an aware UTC datetime, half_range is in days."""
    eph = get_ephemeris()
    body = get_minor_planet_body(minor_planet, get_timescale(), eph['sun'], eph['earth'], mpc_minor_planet)

    t = get_timescale().from_datetime(dt)
    position, sun = (eph['earth'].at(t).observe(target) for target in (body, eph['sun']))
    night = body_nights({'body': body}, latitude, longitude, night_start(current_night(dt, longitude), longitude))
    course, graph = _light_curve(minor_planet, mpc_minor_planet, body, dt, half_range, latitude, longitude)
    item = {
        **night['bodies']['body'],
        **_sky_state(minor_planet, mpc_minor_planet, body, dt, latitude),
        'altitude_path': altitude_path(night['bodies']['body']['altitudes'], 300, 60),
        'distance_au': float(position.distance().au),
        'sun_distance_au': float(np.linalg.norm(body.at(t).position.au - eph['sun'].at(t).position.au)),
        'elongation': float(separation_deg(position, sun)),
    }
    return {
        'item': item,
        'night': night,
        'events': _events(minor_planet, mpc_minor_planet, body, dt, latitude),
        'course': course,
        'graph': graph,
    }
