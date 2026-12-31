"""Appearance of the planets and their visibility during one night, for the list of planets."""
import math
from datetime import datetime, timedelta, timezone
from functools import lru_cache

import numpy as np

from app.commons.night_events import NIGHT_LENGTH, get_ephemeris, get_timescale, skyfield_observer
from app.commons.planet_moon_events import MAX_SUN_ALT_DEG, MIN_PLANET_ALT_DEG, current_night, night_start
from app.models import BODY_KEY_DICT

# Years covered by the ephemeris with a margin for the events of the next months
EPHEMERIS_YEARS = (1903, 2047)

STEP_MINUTES = 5
# Daylight shown before the sunset and after the sunrise
DAYLIGHT_MARGIN_STEPS = 6

# Refraction at the horizon
HORIZON_ALT_DEG = -34.0 / 60.0

# Scale of the disks, Venus can be 66" wide
DISK_BOX = 72
DISK_PX_PER_ARCSEC = 1.0
MIN_DISK_RADIUS = 1.2

SATURN_RING_INNER = 1.24
SATURN_RING_OUTER = 2.27

COMPASS_POINTS = ('N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW')


def compass_point(azimuth_deg):
    return COMPASS_POINTS[int(round(azimuth_deg / 45.0)) % 8]


def bright_limb_angle(ra, dec, sun_ra, sun_dec):
    """Position angle of the midpoint of the illuminated limb, from the north to the east, in radians."""
    return math.atan2(
        math.cos(sun_dec) * math.sin(sun_ra - ra),
        math.sin(sun_dec) * math.cos(dec) - math.cos(sun_dec) * math.sin(dec) * math.cos(sun_ra - ra),
    ) % (2 * math.pi)


def separation(ra1, dec1, ra2, dec2):
    cos_sep = math.sin(dec1) * math.sin(dec2) + math.cos(dec1) * math.cos(dec2) * math.cos(ra1 - ra2)
    return math.acos(max(-1.0, min(1.0, cos_sep)))


def shadow_path(radius, phase_angle):
    """SVG path of the unlit part of a disk illuminated from above."""
    minor = radius * abs(math.cos(phase_angle))
    sweep = 1 if math.cos(phase_angle) > 0 else 0
    return (f'M{-radius:.2f} 0A{radius:.2f} {radius:.2f} 0 0 0 {radius:.2f} 0'
            f'A{radius:.2f} {minor:.2f} 0 0 {sweep} {-radius:.2f} 0Z')


def describe_appearance(body, sun):
    """Values of a fchart3 solar system body for the drawing (north up, east left) and for the texts."""
    diameter = math.degrees(body.angular_radius) * 2 * 3600
    radius = max(MIN_DISK_RADIUS, diameter / 2 * DISK_PX_PER_ARCSEC)
    ring = None
    if body.ring_tilt is not None:
        ring = {
            'radius': radius * (SATURN_RING_INNER + SATURN_RING_OUTER) / 2,
            'width': radius * (SATURN_RING_OUTER - SATURN_RING_INNER),
            'extent': radius * SATURN_RING_OUTER,
            'flattening': max(0.02, abs(math.sin(body.ring_tilt))),
            # The nearer half is on the south side when we look at the rings from the north.
            'south_in_front': bool(body.ring_tilt > 0),
        }
    return {
        'mag': float(body.mag),
        'diameter': diameter,
        'illuminated': (1 + math.cos(body.phase)) / 2,
        'elongation': math.degrees(separation(body.ra, body.dec, sun.ra, sun.dec)),
        'radius': radius,
        # SVG rotates clockwise, position angles grow counterclockwise with the east on the left.
        'pole_rotation': -math.degrees(body.north_pole_pa or 0.0),
        'shadow_rotation': -math.degrees(bright_limb_angle(body.ra, body.dec, sun.ra, sun.dec)),
        'shadow': shadow_path(radius, body.phase),
        'ring': ring,
    }


def _longest_run(mask):
    """Start and end (inclusive) of the longest run of true values, None without any."""
    best = start = None
    for index, value in enumerate([*mask, False]):
        if value and start is None:
            start = index
        elif not value and start is not None:
            if best is None or index - start > best[1] - best[0] + 1:
                best = (start, index - 1)
            start = None
    return best


def _crossing(altitudes, is_rise):
    """Fractional index where the altitude passes the horizon upwards or downwards, None if it does not."""
    above = altitudes >= HORIZON_ALT_DEG
    for i in np.flatnonzero(above[1:] != above[:-1]):
        if above[i + 1] == is_rise:
            return i + (HORIZON_ALT_DEG - altitudes[i]) / (altitudes[i + 1] - altitudes[i])
    return None


def _time_at(start, index):
    return None if index is None else start + timedelta(minutes=STEP_MINUTES * float(index))


def body_nights(bodies, latitude, longitude, night_start):
    """
    Altitudes of the Sun and of the bodies (a dict of Skyfield bodies) in the night, the time when each of them
    is observable, its rise, culmination and set.
    """
    eph = get_ephemeris()
    steps = int(NIGHT_LENGTH / timedelta(minutes=STEP_MINUTES)) + 1
    datetimes = [night_start + timedelta(minutes=STEP_MINUTES * i) for i in range(steps)]
    observer = (eph['earth'] + skyfield_observer(latitude, longitude)).at(get_timescale().from_datetimes(datetimes))

    sun_alt = observer.observe(eph['sun']).apparent().altaz()[0].degrees
    night_steps = np.flatnonzero(sun_alt < 0)
    first, last = 0, steps - 1
    if len(night_steps):
        first = max(0, int(night_steps[0]) - DAYLIGHT_MARGIN_STEPS)
        last = min(steps - 1, int(night_steps[-1]) + DAYLIGHT_MARGIN_STEPS)

    nights = {}
    for name, body in bodies.items():
        alt, az, _ = observer.observe(body).apparent().altaz()
        run = _longest_run((alt.degrees >= MIN_PLANET_ALT_DEG) & (sun_alt <= MAX_SUN_ALT_DEG))
        window = None
        if run is not None:
            best = run[0] + int(np.argmax(alt.degrees[run[0]:run[1] + 1]))
            window = {
                'from': datetimes[run[0]],
                'to': datetimes[run[1]],
                'best': datetimes[best],
                'best_alt': float(alt.degrees[best]),
                'best_direction': compass_point(float(az.degrees[best])),
            }
        rise, body_set = (_crossing(alt.degrees, is_rise) for is_rise in (True, False))
        culmination = int(np.argmax(alt.degrees))
        nights[name] = {
            'window': window,
            'rise': _time_at(night_start, rise),
            'set': _time_at(night_start, body_set),
            'culmination': datetimes[culmination],
            'culmination_alt': float(alt.degrees[culmination]),
            'altitudes': [round(float(x), 1) for x in alt.degrees[first:last + 1]],
        }

    return {
        'from': datetimes[first],
        'to': datetimes[last],
        'sun_altitudes': [round(float(x), 1) for x in sun_alt[first:last + 1]],
        'bodies': nights,
    }


@lru_cache(maxsize=128)
def _planet_nights_cached(latitude, longitude, night_start):
    eph = get_ephemeris()
    return body_nights({name: eph[key] for name, key in BODY_KEY_DICT.items()}, latitude, longitude, night_start)


def planet_nights(latitude, longitude, night_start):
    """body_nights() of all the planets."""
    return _planet_nights_cached(round(latitude, 2), round(longitude, 2), night_start)


def observe_days(body, start, days):
    """Geocentric positions of the body and of the Sun once a day."""
    eph = get_ephemeris()
    earth = eph['earth'].at(get_timescale().from_datetimes([start + timedelta(days=i) for i in range(days + 1)]))
    return earth.observe(body), earth.observe(eph['sun'])


def describe_body(body, dt, latitude, longitude):
    """Position of a Skyfield body at the time with its visibility in the night, and the night, see body_nights()."""
    eph = get_ephemeris()
    t = get_timescale().from_datetime(dt)
    position, sun = (eph['earth'].at(t).observe(target) for target in (body, eph['sun']))
    ra, dec, distance = position.radec()
    night = body_nights({'body': body}, latitude, longitude, night_start(current_night(dt, longitude), longitude))
    item = {
        **night['bodies']['body'],
        'ra': float(ra.radians),
        'dec': float(dec.radians),
        'altitude_path': altitude_path(night['bodies']['body']['altitudes'], 300, 60),
        'distance_au': float(distance.au),
        'sun_distance_au': float(np.linalg.norm(body.at(t).position.au - eph['sun'].at(t).position.au)),
        'elongation': math.degrees(separation(ra.radians, dec.radians, *(x.radians for x in sun.radec()[:2]))),
    }
    return item, night


def get_ephemeris_datetime(value):
    """Aware UTC datetime of an ISO text, the current time for an invalid one or out of the ephemeris."""
    now = datetime.now(timezone.utc)
    try:
        dt = datetime.fromisoformat((value or '').strip().replace('Z', '+00:00'))
        dt = dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return now
    return dt if EPHEMERIS_YEARS[0] <= dt.year <= EPHEMERIS_YEARS[1] else now


def night_template_values(night, dt, city_name):
    """Values for the drawings of the night in templates/macros/planet_macros.html."""
    return {
        'night': night,
        'sky_stops': sky_stops(night['sun_altitudes']),
        'now_offset': (dt - night['from']) / (night['to'] - night['from']),
        'city_name': city_name,
        'min_alt': MIN_PLANET_ALT_DEG,
        'max_sun_alt': MAX_SUN_ALT_DEG,
    }


def altitude_path(altitudes, width, height):
    """SVG path of the area under the altitude curve, the zenith is at the top."""
    step = width / (len(altitudes) - 1)
    points = 'L'.join(f'{i * step:.1f} {height * (1 - max(0.0, alt) / 90.0):.1f}' for i, alt in enumerate(altitudes))
    return f'M0 {height}L{points}L{width} {height}Z'


def sky_stops(sun_altitudes, max_stops=24):
    """Darkness of the sky (0 day, 1 astronomical night) as (offset in percent, darkness) pairs."""
    last = len(sun_altitudes) - 1
    indexes = sorted({round(i * last / max_stops) for i in range(max_stops + 1)})
    return [(round(100.0 * i / last, 1), round(min(1.0, max(0.0, -sun_altitudes[i] / 18.0)), 2)) for i in indexes]
