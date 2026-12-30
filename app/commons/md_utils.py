import re

from flask import current_app
from flask import url_for
from markupsafe import Markup
import commonmark

from app.models import DeepskyObject
from .dso_utils import normalize_dso_name
from .img_dir_resolver import resolve_img_path_dir, parse_inline_link
from .sky_object_wrapper import SkyObjectWrapper

EXPAND_IMG_DIR_FUNC = re.compile(r'\!\[(.*?)\]\((\$IMG_DIR(.*?))\)')
NO_EXPAND = re.compile(r'(\[.*?\]\(.*?\))|(src=".*)')
# M 1-4 is a planetary nebula of the Minkowski catalogue, not M 1
EXPANDING_DSOS = re.compile(r'(\W)(M\s*[1-4]-\d+|(M|Abell|NGC|IC|PGC|UGC)\s*\d+)')


def parse_extended_commonmark(md_text, ignore_name, ext_url_params, embed=None):
    parsed_text = _expand_img_dir(md_text)
    parsed_text = _auto_links_in_md_text(parsed_text, ignore_name, ext_url_params, embed)
    return commonmark.commonmark(parsed_text)


def find_dso_links(text):
    """Names of existing DSOs in a plain text mapped to the URLs of their pages."""
    names = {}
    # The pattern needs a character before the name
    for m in re.finditer(EXPANDING_DSOS, ' ' + text):
        names[m.group(2)] = normalize_dso_name(m.group(2))
    if not names:
        return {}
    rows = DeepskyObject.query.filter(DeepskyObject.name.in_(set(names.values()))).with_entities(DeepskyObject.name)
    existing = {row.name for row in rows}
    return {
        text_name: url_for('main_deepskyobject.deepskyobject_seltab', dso_id=dso_name)
        for text_name, dso_name in names.items() if dso_name in existing
    }


def _expand_img_dir(md_text):
    result = ''
    prev_end = 0
    for m in re.finditer(EXPAND_IMG_DIR_FUNC, md_text):
        result += md_text[prev_end:m.start()]
        t = m.group(3)
        if t.startswith('/dso'):
            img_dir = resolve_img_path_dir(t[1:])
            if img_dir[1]:
                result += Markup('<figure class="md-fig-left">')
                result += Markup('<img src="{}"/>'.format(m.group(2).replace('$IMG_DIR', img_dir[0])))
                result += Markup('<figcaption>{}</figcaption>'.format(parse_inline_link(img_dir[1])))
                result += Markup('</figure>\n\n')
            else:
                result += Markup(m.group(0).replace('$IMG_DIR', img_dir[0]))
        else:
            result += Markup(m.group(0))
        prev_end = m.end()
    result += md_text[prev_end:]
    # expand rest of non dso images from default img path
    result = Markup(result.replace('$IMG_DIR', current_app.config.get('DEFAULT_IMG_DIR')))
    return result


def _auto_links_in_md_text(md_text, ignore_name, ext_url_params, embed=None):
    if not md_text:
        return md_text
    result = ''
    prev_end = 0
    cache = {}
    for m in re.finditer(NO_EXPAND, md_text):
        result += _expand_in_subtext(md_text[prev_end: m.start()], ignore_name, cache, ext_url_params, embed)
        result += md_text[m.start():m.end()]
        prev_end = m.end()
    result += _expand_in_subtext(md_text[prev_end:], ignore_name, cache, ext_url_params, embed)
    return result


def _expand_in_subtext(sub_text, ignore_name, cache, ext_url_params, embed=None):
    result = ''
    prev_end = 0
    for m in re.finditer(EXPANDING_DSOS, sub_text):
        result += sub_text[prev_end:m.start()]
        prev_end = m.end()
        dso_name = normalize_dso_name(m.group(2))
        replacement = m.group(0)
        if dso_name != ignore_name:
            if dso_name not in cache:
                dso = DeepskyObject.query.filter_by(name=dso_name).first()
                if dso:
                    endpoint = (
                        'main_deepskyobject.deepskyobject_info'
                        if embed
                        else 'main_deepskyobject.deepskyobject_seltab'
                    )
                    href = url_for(
                        endpoint,
                        dso_id=dso.name,
                        embed=embed,
                    )
                    if ext_url_params:
                        separator = '&' if '?' in href else '?'
                        href += separator + ext_url_params.lstrip('?&')
                    map_url_attr = ''
                    if embed == 'fc':
                        map_url = SkyObjectWrapper(dso, None, 'info').top_url()
                        if map_url:
                            map_url_attr = ' data-embed-map-url="{}"'.format(map_url)
                    replacement = m.group(1) + Markup(
                        '<a class="sw-link" href="{}"{}>{}</a>'.format(
                            href, map_url_attr, m.group(2)
                        )
                    )
                cache[dso_name] = replacement
            else:
                replacement = cache[dso_name]
        result += replacement
    result += sub_text[prev_end:]

    return result
