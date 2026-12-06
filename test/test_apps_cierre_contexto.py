"""Cierre de apps por contexto: alias de Word, «ciérralo» y «cierra Jarvis»."""
from jarvis_local.intent.parser import parse_intent
from jarvis_local.tools import apps


def test_word_mapea_a_procesos_de_libreoffice():
    assert "soffice.bin" in apps._CLOSE_PROC_MAP["word"]


def test_parser_cierralo_y_cierra_jarvis():
    assert parse_intent("ciérralo").arguments == {"app": "lo"}
    assert parse_intent("cierra jarvis").arguments == {"app": "jarvis"}
    assert parse_intent("ciérrate").arguments == {"app": "jarvis"}


def test_cierralo_usa_la_ultima_app(monkeypatch):
    vistos = []
    monkeypatch.setattr(apps, "_find_target_procs",
                        lambda c, p, k: (vistos.append(c) or ([], [])))
    monkeypatch.setattr(apps, "_ULTIMA_APP", "")
    apps._recordar_app("word")
    plan = apps.close_app("lo")
    assert "word" in vistos[0]
    assert "no parece estar abierto" in plan.result


def test_cierralo_sin_contexto_pregunta(monkeypatch):
    monkeypatch.setattr(apps, "_ULTIMA_APP", "")
    assert "Que aplicacion" in apps.close_app("lo").result


def test_cierra_jarvis_llama_a_la_salida(monkeypatch):
    llamado = []
    monkeypatch.setattr(apps, "_salida_hook", lambda: llamado.append(1))
    plan = apps.close_app("jarvis")
    assert llamado and "Hasta luego" in plan.result


def test_cierra_jarvis_sin_interfaz_no_falla(monkeypatch):
    monkeypatch.setattr(apps, "_salida_hook", None)
    assert "interfaz" in apps.close_app("jarvis").result
