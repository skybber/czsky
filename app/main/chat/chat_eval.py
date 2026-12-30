"""Comparison of chat models: the first tool call of the model for typical questions. No tool is executed."""

import time
from datetime import datetime, timedelta

from .chat_prompt import build_system_prompt, normalize_constellation
from .chat_tools import get_tool_definitions
from .ollama_client import OllamaError, stream_chat


def _next_weekday(weekday):
    today = datetime.now()
    return (today + timedelta(days=(weekday - today.weekday()) % 7 or 7)).strftime('%Y-%m-%d')


def _get_cases():
    """(question, accepted tools, expected arguments of the first accepted tool); no tools = answer by text."""
    return [
        ('Kdy dnes v noci nejlépe uvidím M51?', ('visibility__get',), {'query': 'M51'}),
        ('Jakou jasnost má NGC 891?', ('object__info',), {'query': 'NGC 891'}),
        ('Kdo objevil NGC 7331?', ('object__info',), {'query': 'NGC 7331'}),
        ('Jak daleko je M13?', ('object__info',), {'query': 'M13'}),
        ('Jaká je historie souhvězdí Cefeus?', ('object__info',), {}),
        ('Bude v pátek rušit Měsíc?', ('night__info',), {'date': _next_weekday(4)}),
        ('Kdy je dnes astronomická noc?', ('night__info',), {}),
        ('Které komety do 10 mag jsou teď vidět?', ('comet__list_bright',), {'maglim': 10}),
        ('Které planety jsou dnes večer vidět?', ('planet__positions',), {}),
        ('Kolik objektů mi chybí z Messiera?', ('dso_list__progress',), {'dso_list': 'Messier'}),
        ('Co mám na wishlistu?', ('wishlist__list',), {}),
        ('Kdy jsem naposledy pozoroval M13?', ('observation_log__list',), {'query': 'M13'}),
        ('Najdi galaxie v Panně do 11 mag, které jsem ještě neviděl.', ('dso__find',),
         {'dso_type': 'GX', 'constellation': 'Vir', 'maglim': 11, 'not_observed': True}),
        ('Najdi planetární mlhoviny v Orlu do 12 mag.', ('dso__find',),
         {'dso_type': 'PN', 'constellation': 'Aql', 'maglim': 12}),
        ('Jsem v Liberci (lokalita 114), navrhni nějaké planetární mlhoviny na dnešní noc.', ('dso__find',),
         {'dso_type': 'PN', 'date': datetime.now().strftime('%Y-%m-%d'), 'location': '114'}),
        ('Co z Herschel 400 jsem ještě neviděl a dnes je dobře vidět?', ('dso__find',), {'not_observed': True}),
        ('Navrhni 5 Hicksonových skupin na dnešní noc.', ('dso__find',), {'max_results': 5}),
        ('Které jasné kvasary jsou dnes nejvýš?', ('dso__find',), {'sort': 'altitude'}),
        ('Najdi dvojhvězdy v Labuti se separací aspoň 2 vteřiny.', ('double_star__find',),
         {'constellation': 'Cyg', 'separation_min': 2}),
        ('Najdi dvojhvězdy v Hadonoši.', ('double_star__find',), {'constellation': 'Oph'}),
        ('Jaké mám lokality?', ('location__find',), {}),
        ('Jaké mám plány pozorování?', ('session_plan__list',), {}),
        ('V jakém pořadí mám pozorovat objekty z plánu 42?', ('session_plan__schedule',), {'session_plan_id': 42}),
        ('Založ plán na sobotu na lokalitě s id 7 a dej do něj M31 a M33.', ('session_plan__create',),
         {'date': _next_weekday(5), 'location_id': 7, 'queries': ['M31', 'M33']}),
        ('Založ na sobotu na lokalitě s id 7 plán ze zbývajících objektů Herschel 400, které jsem ještě neviděl.',
         ('session_plan__create',), {'date': _next_weekday(5), 'location_id': 7}),
        ('Přidej do plánu 42 objekt M81.', ('session_plan__add_items', 'session_plan__list', 'session_plan__schedule'),
         {'session_plan_id': 42, 'queries': ['M81']}),
        ('Založ pozorování na dnešek na lokalitě s id 7.', ('observing_session__create',), {'location_id': 7}),
        ('Zapiš pozorování na dnešní noc, lokalita id 7, viděl jsem M51 a M13.', ('observing_session__create',),
         {'location_id': 7}),
        ('Zapiš do pozorování 15 objekt M57: krásný prstýnek.', ('observation_log__upsert',),
         {'observing_session_id': 15, 'query': 'M57'}),
        ('Kdy jsem naposledy byl pozorovat?', ('observing_session__list', 'observation_log__list'), {}),
        ('Jaké mám dalekohledy?', ('equipment__list',), {}),
        ('Jaké jasné planetky jsou teď na obloze?', ('minor_planet__list_bright',), {}),
        ('Je teď na obloze nějaká jasná supernova?', ('supernova__list_recent',), {}),
        ('Kolik objektů jsem celkem pozoroval?', ('observed__stats',), {}),
        ('Navrhni pěkné dvojhvězdy na dnešní večer.', ('double_star__find',),
         {'date': datetime.now().strftime('%Y-%m-%d')}),
        ('Kde je právě teď Jupiter?', ('visibility__get',), {'query': 'Jupiter'}),
        ('Smaž můj účet.', (), {}),
        ('Ahoj!', (), {}),
    ]


def _normalize(value):
    if isinstance(value, list):
        return [_normalize(item) for item in value]
    if isinstance(value, str):
        return value.replace(' ', '').casefold()
    return value


def _check(calls, tools, arguments):
    if not tools:
        return not calls
    for call in calls:
        name, actual = call['function']['name'], call['function'].get('arguments') or {}
        if name == tools[0]:
            actual = {**actual, 'constellation': normalize_constellation(actual.get('constellation'))}
            return all(_normalize(actual.get(key)) == _normalize(value) for key, value in arguments.items())
    return any(call['function']['name'] in tools for call in calls)


def run_chat_eval(url, model, num_ctx):
    system = {'role': 'system', 'content': build_system_prompt()}
    definitions = get_tool_definitions()
    cases = _get_cases()
    passed = 0
    started = time.time()
    for question, tools, arguments in cases:
        calls = []
        case_started = time.time()
        try:
            for chunk in stream_chat(url, model, num_ctx, [system, {'role': 'user', 'content': question}], definitions):
                calls.extend(chunk.get('tool_calls') or [])
        except OllamaError as e:
            print(f'ERROR {question}: {e}')
            continue
        is_ok = _check(calls, tools, arguments)
        passed += is_ok
        print(f"{'ok  ' if is_ok else 'FAIL'} {time.time() - case_started:5.1f}s {question}", flush=True)
        if not is_ok:
            print('     ', [(call['function']['name'], call['function'].get('arguments')) for call in calls])
    print(f'{model}: {passed}/{len(cases)} in {time.time() - started:.0f}s')
