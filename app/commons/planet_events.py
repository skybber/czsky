"""Phenomena of a planet and the course of its brightness and size in the next months."""
import math
from datetime import datetime, timedelta, timezone
from functools import lru_cache

import numpy as np
from skyfield.functions import angle_between
from skyfield.magnitudelib import planetary_magnitude

from app.commons.night_events import NIGHT_LENGTH, get_ephemeris, get_timescale, skyfield_observer
from app.commons.planet_moon_events import MAX_SUN_ALT_DEG, MIN_PLANET_ALT_DEG, night_start
from app.commons.solar_system_chart_utils import AU_TO_KM, PLANET_DATA, get_planet_synodic_period
from app.models import BODY_KEY_DICT

INNER_PLANETS = ('mercury', 'venus')

# The whole synodic period of Venus and Mars has to be covered, otherwise their best time could be missing.
MIN_COURSE_DAYS = 400
COURSE_MARGIN_DAYS = 30

MOON_DAYS = 60
MAX_MOON_SEPARATION_DEG = 6.0
MAX_PLANET_SEPARATION_DEG = 3.0

VISIBILITY_STEP_DAYS = 7
MAX_VISIBILITY_NIGHTS = 120
VISIBILITY_STEP_MINUTES = 20


def wrap_deg(angle):
    return (angle + 180.0) % 360.0 - 180.0


def _times(start, count, step):
    datetimes = [start + step * i for i in range(count)]
    return datetimes, get_timescale().from_datetimes(datetimes)


def separation_deg(a, b):
    return np.degrees(angle_between(a.position.au, b.position.au))


def zero_crossings(values):
    """Fractional indexes where a continuous angle in (-180, 180] passes zero, without the jumps at 180 degrees."""
    result = []
    for i in range(len(values) - 1):
        first, second = values[i], values[i + 1]
        if first * second <= 0 and first != second and abs(first - second) < 90:
            if second == 0 and i < len(values) - 2:
                continue  # reported by the next interval
            result.append(i + first / (first - second))
    return result


def local_extremes(values, sign):
    """Fractional indexes and values of the maxima (sign 1) or minima (sign -1)."""
    result = []
    for i in range(1, len(values) - 1):
        a, b, c = values[i - 1] * sign, values[i] * sign, values[i + 1] * sign
        if b > a and b >= c:
            shift = 0.5 * (a - c) / (a - 2 * b + c)
            result.append((i + shift, float(values[i])))
    return result


def _closest_observable(first, second, around, latitude, longitude):
    """The smallest separation of two bodies within half a day when both are observable, or None."""
    eph = get_ephemeris()
    datetimes, t = _times(around - timedelta(hours=12), 24 * 6 + 1, timedelta(minutes=10))
    observer = (eph['earth'] + skyfield_observer(latitude, longitude)).at(t)
    a, b, sun = (observer.observe(eph[key]).apparent() for key in (first, second, 'sun'))
    is_observable = ((a.altaz()[0].degrees >= MIN_PLANET_ALT_DEG) & (b.altaz()[0].degrees >= MIN_PLANET_ALT_DEG)
                     & (sun.altaz()[0].degrees <= MAX_SUN_ALT_DEG))
    if not is_observable.any():
        return None
    separation = np.where(is_observable, separation_deg(a, b), np.inf)
    index = int(np.argmin(separation))
    ra, dec, _ = a.radec()
    return {'dt': datetimes[index], 'separation': float(separation[index]),
            'ra': float(ra.radians[index]), 'dec': float(dec.radians[index])}


def _approaches(name, other, minima, limit, latitude, longitude):
    key, other_key = BODY_KEY_DICT[name], BODY_KEY_DICT.get(other, other)
    events = []
    for around in minima:
        closest = _closest_observable(key, other_key, around, latitude, longitude)
        if closest is not None and closest['separation'] <= limit:
            events.append({'type': 'approach', 'other': other, **closest})
    return events


def visible_ranges(body, day, days, latitude, longitude):
    """Parts of the course (as pairs of days) when the planet is observable in the night."""
    eph = get_ephemeris()
    step = max(VISIBILITY_STEP_DAYS, math.ceil(days / MAX_VISIBILITY_NIGHTS))
    nights = np.arange(0, days + step, step)
    steps = int(NIGHT_LENGTH / timedelta(minutes=VISIBILITY_STEP_MINUTES))
    start = night_start(day, longitude)
    datetimes = [start + timedelta(days=int(night), minutes=VISIBILITY_STEP_MINUTES * i)
                 for night in nights for i in range(steps)]
    observer = (eph['earth'] + skyfield_observer(latitude, longitude)).at(get_timescale().from_datetimes(datetimes))
    alt, sun_alt = (observer.observe(target).apparent().altaz()[0].degrees for target in (body, eph['sun']))
    is_observable = ((alt >= MIN_PLANET_ALT_DEG) & (sun_alt <= MAX_SUN_ALT_DEG)).reshape(len(nights), steps)
    is_visible = is_observable.any(axis=1)

    ranges = []
    for night, visible in zip(nights, is_visible):
        if not visible:
            continue
        # A sampled night stands for the days around it.
        first = max(0.0, float(night) - step / 2)
        last = min(float(days), float(night) + step / 2)
        if last <= first:
            continue
        if ranges and ranges[-1][1] >= first:
            ranges[-1][1] = last
        else:
            ranges.append([first, last])
    return ranges


@lru_cache(maxsize=256)
def _planet_course_cached(name, day, latitude, longitude):
    eph = get_ephemeris()
    days = max(MIN_COURSE_DAYS, math.ceil(get_planet_synodic_period(name)) + COURSE_MARGIN_DAYS)
    start = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    _, t = _times(start, days + 1, timedelta(days=1))
    earth = eph['earth'].at(t)
    planet, sun = earth.observe(eph[BODY_KEY_DICT[name]]), earth.observe(eph['sun'])
    distance = planet.distance().au
    from_sun = wrap_deg(planet.ecliptic_latlon()[1].degrees - sun.ecliptic_latlon()[1].degrees)
    elongation = separation_deg(planet, sun)

    def to_datetime(index):
        return start + timedelta(days=float(index))

    events = []
    for index in zero_crossings(from_sun):
        kind = 'conjunction'
        if name in INNER_PLANETS:
            is_near = distance[round(index)] < sun.distance().au[round(index)]
            kind = 'inferior_conjunction' if is_near else 'superior_conjunction'
        events.append({'type': kind, 'dt': to_datetime(index)})
    if name in INNER_PLANETS:
        for index, value in local_extremes(elongation, 1):
            kind = 'evening_elongation' if from_sun[round(index)] > 0 else 'morning_elongation'
            events.append({'type': kind, 'dt': to_datetime(index), 'elongation': value})
    else:
        events += [{'type': 'opposition', 'dt': to_datetime(index)} for index in zero_crossings(wrap_deg(from_sun - 180.0))]

    course = None
    if name != 'pluto':  # a point of a constant brightness for amateur telescopes, its approaches are of no interest
        for other in BODY_KEY_DICT:
            if other in (name, 'pluto'):
                continue
            separation = separation_deg(planet, earth.observe(eph[BODY_KEY_DICT[other]]))
            # The separation of the nearest whole day can be larger than the real minimum.
            minima = [to_datetime(i) for i, value in local_extremes(separation, -1) if value < MAX_PLANET_SEPARATION_DEG + 1]
            events += _approaches(name, other, minima, MAX_PLANET_SEPARATION_DEG, latitude, longitude)

        hours, t_moon = _times(start, MOON_DAYS * 24, timedelta(hours=1))
        observer = (eph['earth'] + skyfield_observer(latitude, longitude)).at(t_moon)
        separation = separation_deg(observer.observe(eph[BODY_KEY_DICT[name]]), observer.observe(eph['moon']))
        # The parallax makes more minima around the closest approach, one of them is enough.
        minima = []
        for index, value in local_extremes(separation, -1):
            if value > MAX_MOON_SEPARATION_DEG:
                continue
            if minima and hours[round(index)] - minima[-1][0] < timedelta(days=5):
                if value < minima[-1][1]:
                    minima[-1] = (hours[round(index)], value)
            else:
                minima.append((hours[round(index)], value))
        events += _approaches(name, 'moon', [dt for dt, _ in minima], MAX_MOON_SEPARATION_DEG, latitude, longitude)

        course = {
            'start': start,
            'days': days,
            'mag': [round(float(x), 2) for x in planetary_magnitude(planet)],
            'diameter': [round(float(x), 1) for x in np.degrees(2 * np.arcsin(PLANET_DATA[name][0] / (distance * AU_TO_KM))) * 3600],
            'visible': visible_ranges(eph[BODY_KEY_DICT[name]], day, days, latitude, longitude),
        }
    return {'events': sorted(events, key=lambda event: event['dt']), 'course': course}


def planet_course(name, day, latitude, longitude):
    """Events of the planet from the day on and its course, None as the course of Pluto."""
    return _planet_course_cached(name, day, round(latitude, 1), round(longitude, 1))


def course_graph(values, is_inverted=False, min_span=0.0, from_zero=False, others=()):
    """Line of the values in an SVG 100 units high with one unit per day; brighter magnitudes are higher when inverted.

    others are values of other lines and points, which have to fit in the graph as well.
    """
    low, high = (0.0 if from_zero else min([*values, *others])), max([*values, *others])
    if high - low < min_span:
        middle = (high + low) / 2
        low, high = middle - min_span / 2, middle + min_span / 2
    padding = (high - low) * 0.08
    low, high = (low if from_zero else low - padding), high + padding

    def to_percent(value):
        ratio = (value - low) / (high - low)
        return 100 * (ratio if is_inverted else 1 - ratio)

    return {'path': 'M' + 'L'.join(f'{i} {to_percent(value):.1f}' for i, value in enumerate(values)),
            'low': low, 'high': high, 'to_percent': to_percent}
