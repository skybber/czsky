from functools import lru_cache

from .. import db

from flask_babel import lazy_gettext
from skyfield.api import load

BODY_KEY_DICT = {
    'mercury': 'MERCURY',
    'venus': 'VENUS',
    'mars': 'MARS',
    'jupiter': 'JUPITER_BARYCENTER',
    'saturn': 'SATURN_BARYCENTER',
    'uranus': 'URANUS_BARYCENTER',
    'neptune': 'NEPTUNE_BARYCENTER',
    'pluto': 'PLUTO_BARYCENTER'
}

# The names have to be written out, Babel drops translations of texts which it does not find in the code.
PLANET_NAMES = {
    'mercury': lazy_gettext('mercury'),
    'venus': lazy_gettext('venus'),
    'mars': lazy_gettext('mars'),
    'jupiter': lazy_gettext('jupiter'),
    'saturn': lazy_gettext('saturn'),
    'uranus': lazy_gettext('uranus'),
    'neptune': lazy_gettext('neptune'),
    'pluto': lazy_gettext('pluto'),
}

ALL_LOCALE_NAMES = [
    ['mercury', ['merkur']],
    ['venus', ['venuse','venuše']],
    ['mars', ['mars']],
    ['jupiter', ['jupiter']],
    ['saturn', ['saturn']],
    ['uranus', ['uran']],
    ['neptune', ['neptun']],
    ['pluto', ['pluto']],
]


@lru_cache(maxsize=1)
def _get_planet_ephemeris():
    return load('de421.bsp')


class Planet(db.Model):
    __tablename__ = 'planets'
    id = db.Column(db.Integer, primary_key=True)
    int_designation = db.Column(db.Integer, index=True)
    iau_code = db.Column(db.String(20))

    _all = None
    _iau_dict = None
    _id_dict = None

    @property
    def eph(self):
        return _get_planet_ephemeris()[BODY_KEY_DICT[self.iau_code.lower()]]

    def get_localized_name(self):
        return str(PLANET_NAMES[self.iau_code.lower()]).capitalize()

    @classmethod
    def get_all(cls):
        if Planet._all is None:
            all_pl = []
            for pl in Planet.query.all():
                db.session.expunge(pl)
                all_pl.append(pl)
            Planet._all = all_pl

        return Planet._all

    @classmethod
    def get_by_iau_code(cls, iau_code):
        if not Planet._iau_dict:
            Planet._iau_dict = {}
            for pl in Planet.get_all():
                Planet._iau_dict[pl.iau_code.upper()] = pl
        return Planet._iau_dict.get(iau_code.upper())

    @classmethod
    def get_by_locale_name(cls, planet_name):
        planet_name = planet_name.lower()
        for iau_code, locale_names in ALL_LOCALE_NAMES:
            if iau_code == planet_name:
                return Planet.get_by_iau_code(iau_code)
            for locale_name in locale_names:
                if locale_name == planet_name:
                    return Planet.get_by_iau_code(iau_code)
        return None

    @classmethod
    def get_planet_by_id(cls, planet_id):
        if not Planet._id_dict:
            Planet._id_dict = {}
            for pl in Planet.get_all():
                Planet._id_dict[pl.id] = pl
        return Planet._id_dict.get(planet_id)
