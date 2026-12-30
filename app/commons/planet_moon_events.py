"""Orbits of the bright moons of a planet as seen from the Earth and their mutual events with the planet:
transits, shadow transits, occultations and eclipses.

Times are times of observation (UTC), the light time is taken into account. Contacts are those of the
centre of the moon (or of its shadow) with the limb of the flattened planet. Rings are ignored.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import lru_cache

import numpy as np

from app.commons.night_events import get_ephemeris, get_timescale, skyfield_observer
from app.commons.solar_system_chart_utils import (
    C_AU_PER_DAY,
    JUP365_BSP,
    NEP097_BSP,
    PLANET_NORTH_POLE,
    SAT_441_BSP,
    URA111_BSP,
    _ROTATION_MUL,
    _get_ephemeris,
    _rotation_w_deg,
    get_jupiter_grs_offset_rad,
    get_planet_texture_orientation,
)

TRANSIT = 'transit'
SHADOW = 'shadow'
OCCULTATION = 'occultation'
ECLIPSE = 'eclipse'

# The planet is observable when it is above and the Sun below these altitudes.
MIN_PLANET_ALT_DEG = 5.0
MAX_SUN_ALT_DEG = -6.0

_SEARCH_STEP_MIN = 2
_ALTITUDE_STEP_MIN = 10
_BISECTIONS = 8  # 2 minutes / 2^8 is below a second
_SHADOW_TRACK_POINTS = 25


@dataclass(frozen=True)
class MoonSystem:
    ephemeris: str
    center: int
    barycenter: str
    equatorial_radius_km: float
    polar_radius_km: float
    moons: tuple
    has_event_table: bool


MOON_SYSTEMS = {
    'jupiter': MoonSystem(JUP365_BSP, 599, 'JUPITER_BARYCENTER', 71492.0, 66854.0,
                          ('Io', 'Europa', 'Ganymede', 'Callisto'), True),
    # Iapetus and Hyperion are left out, their wide orbits would squeeze the others.
    'saturn': MoonSystem(SAT_441_BSP, 699, 'SATURN_BARYCENTER', 60268.0, 54364.0,
                         ('Enceladus', 'Tethys', 'Dione', 'Rhea', 'Titan'), False),
    'uranus': MoonSystem(URA111_BSP, 799, 'URANUS_BARYCENTER', 25559.0, 24973.0,
                         ('Miranda', 'Ariel', 'Umbriel', 'Titania', 'Oberon'), False),
    'neptune': MoonSystem(NEP097_BSP, 899, 'NEPTUNE_BARYCENTER', 24764.0, 24341.0, ('Triton',), False),
}


def _norm(vectors):
    return np.sqrt((vectors * vectors).sum(axis=0))


def _pole_vector(planet_name):
    ra, dec = PLANET_NORTH_POLE[planet_name]
    return np.array([np.cos(dec) * np.cos(ra), np.cos(dec) * np.sin(ra), np.sin(dec)])


class _Geometry:
    """Positions in the planet centred frame, in equatorial radii of the planet."""

    def __init__(self, planet_name):
        self.system = MOON_SYSTEMS[planet_name]
        self.eph = _get_ephemeris(self.system.ephemeris)
        self.ts = get_timescale()
        self.pole = _pole_vector(planet_name)
        self.stretch = self.system.equatorial_radius_km / self.system.polar_radius_km

    def _spherize(self, vectors, factor):
        """Stretch along the pole; with self.stretch the planet becomes a unit sphere."""
        return vectors + np.outer(self.pole, self.pole @ vectors) * (factor - 1.0)

    def observers(self, tt):
        """Return (retarded time, planet to Earth, planet to Sun)."""
        planet = self.eph[self.system.center]
        radius = self.system.equatorial_radius_km
        earth_pos = self.eph['earth'].at(self.ts.tt_jd(tt)).position
        light_days = _norm(planet.at(self.ts.tt_jd(tt)).position.au - earth_pos.au) / C_AU_PER_DAY
        light_days = _norm(planet.at(self.ts.tt_jd(tt - light_days)).position.au - earth_pos.au) / C_AU_PER_DAY
        t_retarded = self.ts.tt_jd(tt - light_days)
        planet_km = planet.at(t_retarded).position.km
        sun_km = self.eph['sun'].at(t_retarded).position.km
        return t_retarded, (earth_pos.km - planet_km) / radius, (sun_km - planet_km) / radius

    def moon(self, moon_name, t_retarded):
        """Position of the moon at the retarded time; it differs from the planet's by a few seconds at most."""
        vector = self.eph[moon_name.lower()].at(t_retarded).position.km
        return (vector - self.eph[self.system.center].at(t_retarded).position.km) / self.system.equatorial_radius_km

    def _line_state(self, moon, observer):
        """Return masks of the moon (in front of, behind) the disk seen by the observer, and the hit point."""
        moon, observer = self._spherize(moon, self.stretch), self._spherize(observer, self.stretch)
        ray = moon - observer
        ray = ray / _norm(ray)
        along = (moon * ray).sum(axis=0)
        dist2 = (moon * moon).sum(axis=0) - along * along
        is_on_disk = dist2 < 1.0
        # Where the line through the moon enters the planet, still in the stretched space
        hit = moon - ray * (along + np.sqrt(np.maximum(0.0, 1.0 - dist2)))
        return is_on_disk & (along < 0), is_on_disk & (along > 0), hit

    def events_state(self, moon_name, tt):
        t_retarded, to_earth, to_sun = self.observers(tt)
        moon = self.moon(moon_name, t_retarded)
        in_transit, is_occulted, _ = self._line_state(moon, to_earth)
        casts_shadow, is_eclipsed, hit = self._line_state(moon, to_sun)
        # The shadow can fall on the part of the planet turned away from the Earth.
        is_facing_earth = (hit * self._spherize(to_earth, self.stretch)).sum(axis=0) > 1.0
        return {TRANSIT: in_transit, OCCULTATION: is_occulted,
                SHADOW: casts_shadow & is_facing_earth, ECLIPSE: is_eclipsed}

    def project(self, vectors, to_earth):
        """Coordinates on the sky: x along the equator of the planet to the west, y to its north pole."""
        toward = to_earth / _norm(to_earth)
        north = self.pole[:, None] - toward * (self.pole @ toward)
        north = north / _norm(north)
        west = np.cross(north, toward, axis=0)
        return (vectors * west).sum(axis=0), (vectors * north).sum(axis=0)

    def shadow_track(self, moon_name, tt):
        t_retarded, to_earth, to_sun = self.observers(tt)
        _, _, hit = self._line_state(self.moon(moon_name, t_retarded), to_sun)
        return self.project(self._spherize(hit, 1.0 / self.stretch), to_earth)


def _as_tt(ts, dt):
    return ts.from_datetime(dt).tt


def _find_intervals(geometry, moon_name, tt):
    """Return {event type: [(start, end)]}; None marks an end outside of the searched time."""
    states = geometry.events_state(moon_name, tt)
    result = {}
    for event_type, state in states.items():
        edges = np.flatnonzero(state[1:] != state[:-1])
        low, high = tt[edges], tt[edges + 1]
        if len(edges):
            state_before = state[edges]
            for _ in range(_BISECTIONS):
                middle = (low + high) / 2.0
                is_before = geometry.events_state(moon_name, middle)[event_type] == state_before
                low, high = np.where(is_before, middle, low), np.where(is_before, high, middle)
        times = [float(value) for value in high]
        if state[0]:
            times.insert(0, None)
        if len(times) % 2:
            times.append(None)
        result[event_type] = list(zip(times[::2], times[1::2]))
    return result


def _is_inside(intervals, tt):
    return any((start is None or start <= tt) and (end is None or tt <= end) for start, end in intervals)


def _altitudes(system, lat, lon, tt):
    """Altitudes of the planet and of the Sun in degrees."""
    eph = get_ephemeris()
    observer = (eph['earth'] + skyfield_observer(lat, lon)).at(get_timescale().tt_jd(tt))
    return tuple(observer.observe(eph[name]).apparent().altaz()[0].degrees for name in (system.barycenter, 'SUN'))


def _mask_to_intervals(mask, times):
    padded = np.concatenate(([False], mask, [False]))
    edges = np.flatnonzero(padded[1:] != padded[:-1])
    return [(float(times[a]), float(times[b - 1])) for a, b in zip(edges[::2], edges[1::2])]


def compute_moon_events(planet_name, start, days, lat, lon):
    """Return orbits and events of the moons of the planet for the graph, the view and the table.

    Times in the result are minutes from the start (an aware datetime). The result is cached, do not modify it.
    """
    return _compute_moon_events_cached(planet_name, start.astimezone(timezone.utc), days,
                                       round(float(lat), 2), round(float(lon), 2))


@lru_cache(maxsize=32)
def _compute_moon_events_cached(planet_name, start, days, lat, lon):
    geometry = _Geometry(planet_name)
    system = geometry.system
    total_minutes = days * 1440
    tt0 = _as_tt(geometry.ts, start)

    def to_minutes(tt):
        return None if tt is None else round((tt - tt0) * 1440.0, 2)

    # Observability at the location
    alt_minutes = np.arange(0, total_minutes + 1, _ALTITUDE_STEP_MIN, dtype=float)
    planet_alt, sun_alt = _altitudes(system, lat, lon, tt0 + alt_minutes / 1440.0)
    fine_minutes = np.arange(0, total_minutes + 1, _SEARCH_STEP_MIN, dtype=float)
    fine_planet_alt = np.interp(fine_minutes, alt_minutes, planet_alt)
    fine_sun_alt = np.interp(fine_minutes, alt_minutes, sun_alt)
    is_observable = (fine_planet_alt >= MIN_PLANET_ALT_DEG) & (fine_sun_alt <= MAX_SUN_ALT_DEG)

    def observable_at(minutes):
        return minutes is not None and bool(is_observable[min(int(round(minutes / _SEARCH_STEP_MIN)),
                                                               len(is_observable) - 1)])

    # Orbits, sparse enough for the page and dense enough for linear interpolation
    orbit_step = 10 if days <= 14 else 20
    orbit_minutes = np.arange(0, total_minutes + 1, orbit_step, dtype=float)
    orbit_retarded, orbit_to_earth, _ = geometry.observers(tt0 + orbit_minutes / 1440.0)
    from_earth = -orbit_to_earth / _norm(orbit_to_earth)
    planet_ra = np.arctan2(from_earth[1], from_earth[0]) % (2 * np.pi)
    planet_dec = np.arcsin(from_earth[2])
    search_tt = tt0 + fine_minutes / 1440.0

    moons, events = [], []
    for index, moon_name in enumerate(system.moons):
        x, y = geometry.project(geometry.moon(moon_name, orbit_retarded), orbit_to_earth)
        moons.append({'name': moon_name, 'x': np.round(x, 3).tolist(), 'y': np.round(y, 3).tolist()})

        intervals = _find_intervals(geometry, moon_name, search_tt)
        for event_type, event_intervals in intervals.items():
            # The start or the end of an eclipse cannot be seen behind the planet and vice versa.
            hiding = intervals[{OCCULTATION: ECLIPSE, ECLIPSE: OCCULTATION}[event_type]] \
                if event_type in (OCCULTATION, ECLIPSE) else []
            for start_tt, end_tt in event_intervals:
                first, last = to_minutes(start_tt), to_minutes(end_tt)
                is_start_hidden = start_tt is not None and _is_inside(hiding, start_tt)
                is_end_hidden = end_tt is not None and _is_inside(hiding, end_tt)
                begin_index = int((first or 0) // _SEARCH_STEP_MIN)
                end_index = int((total_minutes if last is None else last) // _SEARCH_STEP_MIN) + 1
                start_ok = observable_at(first) and not is_start_hidden
                end_ok = observable_at(last) and not is_end_hidden
                event = {
                    'moon': index, 'type': event_type, 'start': first, 'end': last,
                    'startHidden': is_start_hidden, 'endHidden': is_end_hidden,
                    'startOk': start_ok, 'endOk': end_ok,
                }
                if event_type in (TRANSIT, SHADOW):
                    seen = np.flatnonzero(is_observable[begin_index:end_index])
                    event['visible'] = bool(len(seen))
                    middle = begin_index + (seen[len(seen) // 2] if len(seen) else (end_index - begin_index) // 2)
                    event['view'] = float(min(middle * _SEARCH_STEP_MIN, total_minutes))
                else:
                    event['visible'] = start_ok or end_ok
                    is_end_better = (end_ok and not start_ok) or first is None or (is_start_hidden and not start_ok)
                    event['view'] = last if is_end_better and last is not None else (first or 0.0)
                orbit_index = int(event['view'] // orbit_step)
                event['ra'], event['dec'] = float(planet_ra[orbit_index]), float(planet_dec[orbit_index])
                if event_type == SHADOW:
                    track_tt = np.linspace(tt0 if start_tt is None else start_tt,
                                           search_tt[-1] if end_tt is None else end_tt, _SHADOW_TRACK_POINTS)
                    track_x, track_y = geometry.shadow_track(moon_name, track_tt)
                    event['track'] = [np.round(track_x, 3).tolist(), np.round(track_y, 3).tolist()]
                events.append(event)
    events.sort(key=lambda event: (event['start'] or 0.0, event['end'] or total_minutes))

    toward = orbit_to_earth[:, len(orbit_minutes) // 2]
    sub_earth_lat = float(np.arcsin(geometry.pole @ toward / np.linalg.norm(toward)))
    rotation = _texture_rotation(planet_name, start, start + timedelta(days=days), [
        (float(planet_ra[i]), float(planet_dec[i]), float(_norm(orbit_to_earth[:, i])) * system.equatorial_radius_km)
        for i in (0, -1)])
    return {
        'planet': planet_name,
        'start': int(start.timestamp() * 1000),
        'minutes': total_minutes,
        'step': orbit_step,
        # Half of the apparent polar diameter
        'polar': round(float(np.hypot(system.polar_radius_km / system.equatorial_radius_km * np.cos(sub_earth_lat),
                                      np.sin(sub_earth_lat))), 4),
        'tilt': round(sub_earth_lat, 4),
        'rotation': rotation,
        'moons': moons,
        'events': events,
        'nights': _mask_to_intervals(is_observable, fine_minutes),
    }


def _texture_rotation(planet_name, start, end, positions):
    """Longitude (radians, not wrapped) of the texture of the planet in the middle of the disk at the start
    and at the end; it can be interpolated linearly. Positions are (ra, dec, distance in km) at these times.
    """
    first, last = (get_planet_texture_orientation(planet_name, dt, *position)[0]
                   - (get_jupiter_grs_offset_rad(dt) if planet_name == 'jupiter' else 0.0)
                   for dt, position in zip((start, end), positions))
    # The wrapped angle at the end tells the exact rotation, the rate of the rotation the number of turns.
    days = (end - start).total_seconds() / 86400.0
    expected = _ROTATION_MUL[planet_name] * np.radians(
        _rotation_w_deg(planet_name, days) - _rotation_w_deg(planet_name, 0.0))
    turns = np.round((expected - (last - first)) / (2 * np.pi))
    return [round(float(first), 4), round(float(last + turns * 2 * np.pi), 4)]


def night_start(day, lon):
    """Mean solar noon at the longitude, the start of the observing night of the day (as an aware datetime)."""
    noon = datetime(day.year, day.month, day.day, 12, tzinfo=timezone.utc) - timedelta(hours=lon / 15.0)
    return noon.replace(minute=0, second=0, microsecond=0)


def current_night(now, lon):
    """Date of the observing night which lasts or comes at the time."""
    return (now.astimezone(timezone.utc) + timedelta(hours=lon / 15.0) - timedelta(hours=12)).date()


def event_datetime(data, minutes):
    return datetime.fromtimestamp(data['start'] / 1000.0, tz=timezone.utc) + timedelta(minutes=minutes)
