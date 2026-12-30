"""Links to the pages of the objects named in a text of the chat."""

import re

from flask import url_for

from app.commons.greek import GREEK_TO_LAT
from app.commons.md_utils import find_dso_links
from app.commons.search_sky_object_utils import search_dsos
from app.models import Comet, DoubleStar, MinorPlanet, Planet, Supernova

# Czech names with their usual endings, English names
_PLANETS = {
    'mercury': r'Merkur(?:u|em)?|Mercury',
    'venus': r'Venuš(?:e|i|í)|Venus',
    'mars': r'Mars(?:u|em)?',
    'jupiter': r'Jupiter(?:u|em)?',
    'saturn': r'Saturn(?:u|em)?',
    'uranus': r'Uran(?:u|em|us)?',
    'neptune': r'Neptun(?:u|em|e)?',
    'pluto': r'Plut(?:o|a|u|em)',
}
_PLANET_PATTERNS = {code: re.compile(rf'(?<!\w)(?:{names})(?!\w)') for code, names in _PLANETS.items()}

# C/2025 R2 (SWAN), 12P/Pons-Brooks
_COMET_PATTERN = re.compile(r'(?<!\w)([CPDXAI]/-?\d{1,4} [A-Z]{1,2}\d*(?:-[A-Z]{1,2}\d*)?)( \([^)\n]+\))?')
_PERIODIC_COMET_PATTERN = re.compile(r'(?<!\w)(\d{1,3}[PDI])/[^\W\d_][\w-]*')

_MINOR_PLANET_PATTERN = re.compile(r'\((\d{1,7})\) ([^\W\d_][\w\'-]+)')
# Often written without the number. Other names are too similar to common words and to names of moons.
_KNOWN_MINOR_PLANETS = {'Ceres': 1, 'Pallas': 2, 'Vesta': 4}
_KNOWN_MINOR_PLANET_PATTERN = re.compile(rf'(?<!\w)({"|".join(_KNOWN_MINOR_PLANETS)})(?!\w)')

_SUPERNOVA_PATTERN = re.compile(r'(?<!\w)(?:SN ?)?((?:AT)?\d{4}[A-Za-z]{1,5})(?!\w)')

# Bayer designation in Greek or Latin (γ And, Alp 1,2 CVn), Flamsteed number, name (Albireo), Struve and others
_BAYER_PATTERN = re.compile(
    rf'(?<!\w)({"|".join(GREEK_TO_LAT)}|{"|".join(sorted({name.capitalize() for name in GREEK_TO_LAT.values()}))})'
    r'( ?[\d,]+)? ([A-Z][A-Za-z]{2})(?!\w)')
_NUMBERED_BAYER_PATTERN = re.compile(r'([A-Z][a-z]{1,2}) [\d,]+ ([A-Z][A-Za-z]{2})')
_FLAMSTEED_PATTERN = re.compile(r'(?<!\w)\d{1,3} [A-Z][A-Za-z]{2}(?!\w)')
_STAR_NAME_PATTERN = re.compile(r'(?<!\w)[A-Z][a-z]{3,}(?!\w)')
_DOUBLE_STAR_CATALOGUE_PATTERN = re.compile(r'(?<!\w)(STFA|STFB|STF|STTA|STT|BU|HJ|SHJ|AGC|COU) ?(\d+)(?!\w)')

# Designations of DSOs which the common parser does not know. All of them are checked in the database, but prefixes
# which are common words or abbreviations are left out, e.g. "Do 3" is a cluster and "until 3" in Czech.
_DSO_PATTERNS = (
    # Vy 1-1, Hen 2-459, K 3-35, Sh2-155
    re.compile(r'(?<![\w-])[A-Z][A-Za-z]{0,5} ?\d{1,2}-\d{1,3}[a-z]?(?![\w-])'),
    # PK 194+2.1, PN G138.8+02.8
    re.compile(r'(?<![\w-])(?:PK|PNG|PN G) ?\d{1,3}(?:\.\d+)?[+-]\d{1,2}(?:\.\d+)?(?!\w)'),
    re.compile(r'(?<![\w-])(?:Abell|Antalova|Apriamasvili|Archinal|Arp|ARP|Auner|Ba|Bark|Barnard|Basel|Berk|Biur|'
               r'Blanco|BOBN|Bochum|BV|Ced|Collinder|Cr|CTB|Czernik|Danks|DdDm|DeHt|Djorgovski|DoDz|DWB|EGB|Frolov|'
               r'Graham|Grindlay|Gum|Haffner|Harvard|HbDs|HCG|HDW|HFG|Hogg|HoCr|HtDe|HtTr|IsWe|JaSt|Jn|Jonckheere|'
               r'Kemble|King|Latysev|LBN|LDN|Le ?Gentil|Liller|Lo|Loden|LoTr|Lynga|Markarian|Mayer|Mel|Melotte|Mrk|Mz|Na|'
               r'Pal|Palomar|PB|Pismis|PuWe|RCW|Roslund|Ru|Ruprecht|Sn|Steph|Stock|Ter|Terzan|Tombaugh|Tr|Trumpler|UGCA|'
               r'vdB-Ha|vdBH|vdB|VBRC|VIC|WeSb) ?\d{1,5}[a-z]?(?![\w-])'),
    re.compile(r'(?<![\w-])B \d{1,3}(?![\w-]|[.,]\d)'),
    # Names of quasars: 3C 273, HS 0624+6907, RXS J00066+4342, 4C 29.45
    re.compile(r'(?<![\w-])(?:\d[A-Z]|[A-Z]{2,4}\d?|Mrk|Ton) [JB]?\d{2,}(?:[.+-]\d+)*(?![\w-])'),
)

_double_star_ids = None


def _get_double_star_ids():
    """Names of double stars mapped to their ids, the catalogue does not change while the application runs."""
    global _double_star_ids
    if not _double_star_ids:
        ids = {}
        rows = DoubleStar.query.with_entities(DoubleStar.id, DoubleStar.common_cat_id,
                                              DoubleStar.norm_other_designation).order_by(DoubleStar.id)
        for double_star_id, catalogue_name, names in rows:
            for name in [catalogue_name, *(names or '').split(';')]:
                if name:
                    ids.setdefault(name, double_star_id)
        # "Zet UMa" for "Zet 1,2 UMa", unless it is a name of another star
        for name, double_star_id in list(ids.items()):
            m = _NUMBERED_BAYER_PATTERN.fullmatch(name)
            if m:
                ids.setdefault(f'{m.group(1)} {m.group(2)}', double_star_id)
        _double_star_ids = ids
    return _double_star_ids


def _find_double_stars(text):
    ids = _get_double_star_ids()
    names = {}
    for m in _BAYER_PATTERN.finditer(text):
        letter = GREEK_TO_LAT.get(m.group(1), m.group(1)).capitalize()
        number = f' {m.group(2).strip()}' if m.group(2) else ''
        names[m.group(0)] = f'{letter}{number} {m.group(3)}'
    for m in _DOUBLE_STAR_CATALOGUE_PATTERN.finditer(text):
        names[m.group(0)] = f'{m.group(1)} {m.group(2)}'
    for pattern in (_FLAMSTEED_PATTERN, _STAR_NAME_PATTERN):
        for m in pattern.finditer(text):
            names.setdefault(m.group(0), m.group(0))
    return {name: url_for('main_double_star.double_star_seltab', double_star_id=ids[key])
            for name, key in names.items() if key in ids}


def _find_comets(text):
    links = {}
    for m in _COMET_PATTERN.finditer(text):
        designation = m.group(1)
        comet = Comet.query.filter(
            (Comet.designation == designation) | Comet.designation.startswith(designation + ' (', autoescape=True)
        ).first()
        if comet:
            links[designation] = url_for('main_comet.comet_seltab', comet_id=comet.comet_id)
            if comet.designation == m.group(0):
                links[m.group(0)] = links[designation]
    for m in _PERIODIC_COMET_PATTERN.finditer(text):
        comet = Comet.query.filter(Comet.designation.startswith(m.group(1) + '/', autoescape=True)) \
            .order_by(Comet.id).first()
        if comet:
            links[m.group(0)] = url_for('main_comet.comet_seltab', comet_id=comet.comet_id)
    return links


def _find_minor_planets(text):
    numbers = {m.group(0): int(m.group(1)) for m in _MINOR_PLANET_PATTERN.finditer(text)}
    numbers.update((name, _KNOWN_MINOR_PLANETS[name]) for name in _KNOWN_MINOR_PLANET_PATTERN.findall(text))
    links = {}
    for name, number in numbers.items():
        minor_planet = MinorPlanet.query.filter_by(int_designation=number).first()
        # The number and the name have to belong together
        if minor_planet and name.split(') ')[-1] in minor_planet.designation:
            links[name] = url_for('main_minor_planet.minor_planet_seltab', minor_planet_id=minor_planet.id)
    return links


def _find_planets(text):
    return {name: url_for('main_planet.planet_seltab', planet_iau_code=code)
            for code, pattern in _PLANET_PATTERNS.items() if pattern.search(text) and Planet.get_by_iau_code(code)
            for name in set(pattern.findall(text))}


def _find_supernovae(text):
    names = {m.group(0): m.group(1) for m in _SUPERNOVA_PATTERN.finditer(text)}
    if not names:
        return {}
    rows = Supernova.query.filter(Supernova.designation.in_(set(names.values()))).with_entities(Supernova.designation)
    existing = {row.designation for row in rows}
    return {name: url_for('main_supernova.supernova_seltab', designation=designation)
            for name, designation in names.items() if designation in existing}


def _find_dsos(text):
    names = {m.group(0) for pattern in _DSO_PATTERNS for m in pattern.finditer(text)}
    if not names:
        return {}
    return {name: url_for('main_deepskyobject.deepskyobject_seltab', dso_id=dso.name)
            for name, dso in search_dsos(names).items() if dso}


def find_object_links(text):
    """Names of existing objects in the text mapped to the URLs of their pages."""
    links = {}
    for find in (_find_double_stars, _find_supernovae, _find_planets, _find_minor_planets, _find_comets, _find_dsos,
                 find_dso_links):
        links.update(find(text))
    return links
