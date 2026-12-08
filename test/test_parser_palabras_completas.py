"""El parser compara verbos y exclusiones por PALABRA completa, no por subcadena.

Hallado con el banco de razonamiento (Z16, Z20, Z7 de bench_escenarios):
«palabra» contenía «abra» y ejecutaba open_app; «Martin» contenía «ti» y
no iba a Wikipedia; «¿Quién es la menor?» tras un enunciado consultaba la
tonalidad «La menor» en Wikipedia.
"""
import pytest

from jarvis_local.intent.parser import _tiene_palabra, parse_intent


@pytest.mark.parametrize("texto", [
    "Responde solo con una palabra en mayúsculas: ¿de qué color es el cielo despejado de día?",
    "¿Cuántas veces aparece la letra r en la palabra ferrocarril?",
    "cuántas sílabas tiene la palabra casa",
    "pesa esto en la balanza",
])
def test_subcadena_de_un_verbo_no_abre_apps(texto):
    i = parse_intent(texto)
    assert i.tool not in ("open_app", "open_website")
    assert i.kind != "ambiguous"


@pytest.mark.parametrize("texto,app", [
    ("abre chrome", "chrome"),
    ("iniciame chrome", "chrome"),
    ("lanza android studio", "android studio"),
])
def test_verbos_reales_siguen_abriendo(texto, app):
    i = parse_intent(texto)
    assert (i.tool, i.arguments.get("app")) == ("open_app", app)


@pytest.mark.parametrize("texto,tema", [
    ("¿Quién fue Martin Luther King?", "Martin Luther King"),
    ("quien es Tupac", "Tupac"),
    ("hablame de la iniciativa privada", "la iniciativa privada"),
    ("dime quien es Messi", "Messi"),
])
def test_wiki_no_descarta_temas_por_subcadena(texto, tema):
    i = parse_intent(texto)
    assert (i.tool, i.arguments.get("topic")) == ("wiki", tema)


def test_hablame_de_ti_sigue_sin_ir_a_wiki():
    assert parse_intent("hablame de ti").tool != "wiki"


def test_pregunta_que_depende_del_enunciado_previo_no_va_a_wiki():
    i = parse_intent("Ana es mayor que Beto y Beto es mayor que Carla. ¿Quién es la menor?")
    assert i.tool != "wiki"


def test_tiene_palabra():
    assert _tiene_palabra("ábrela ya", ("abre",), cliticos=True)
    assert not _tiene_palabra("palabra", ("abra",), cliticos=True)
    assert _tiene_palabra("cambia nombre del archivo", ("cambia nombre",))
    assert not _tiene_palabra("intercambia nombre", ("cambia nombre",))


def test_el_ruteo_de_chat_queda_en_el_log(caplog):
    import logging

    from jarvis_local.llm_client.brain import ClaudeBrain
    b = ClaudeBrain.__new__(ClaudeBrain)
    b.clasificador = False
    with caplog.at_level(logging.INFO):
        b.iniciar_turno("hola")
        b.iniciar_turno("compara paso a paso dos algoritmos de ordenación")
    textos = [r.getMessage() for r in caplog.records if "Ruteo chat" in r.getMessage()]
    assert textos == ["Ruteo chat: rápido→fast_model (charla/dato/orden)",
                      "Ruteo chat: razonar→model (necesita_razonar)"]
