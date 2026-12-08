"""Una petición de varias operaciones no se resuelve a medias (PLAN_CEREBRO §5.10).

Hallado con el banco T3/T5 (claude_real): el parser elegía UNA intención y
descartaba el resto en silencio. La regla usa el propio parser y el selector
del agente como detectores; no añade vocabulario.
"""
from unittest.mock import MagicMock

import pytest

from jarvis_local.intent.cobertura import cobertura_incompleta, trozos_sin_cubrir

T3 = ("Dime cuántos núcleos tiene mi computador, cuánto espacio libre queda en el "
      "disco y qué clima hace en Bogotá")
T5_CLAUSULA = ("Abre Chrome, busca en Wikipedia quién fue Ada Lovelace, toma una nota con "
               "un resumen de una línea de lo que encuentres, pon el volumen al 40 %")


def test_t3_las_preguntas_de_sistema_quedan_fuera_del_clima():
    fuera = trozos_sin_cubrir(T3)
    assert [h for _t, h in fuera][:1] == ["estado_del_sistema"]
    assert len(fuera) == 2


def test_t5_chrome_wiki_y_nota_quedan_fuera_del_volumen():
    assert {h for _t, h in trozos_sin_cubrir(T5_CLAUSULA)} >= {
        "abrir_aplicacion", "wikipedia", "tomar_nota"}


@pytest.mark.parametrize("frase", [
    "hola jarvis, cual es el clima en Bogota",       # vocativo
    "pon el volumen en 30, que está muy bajo",       # justificación
    "por favor, abre chrome",                         # cortesía
    "recuerda que vivo en Bogotá y trabajo en Globant",  # todo es el dato
    "busca en wikipedia python y rust",
    "abre chrome",
    "abre Chrome", "pon música",                     # cláusulas de P2
    "qué tal el equipo, está pesado?",
])
def test_una_sola_peticion_sigue_cubierta(frase):
    assert not cobertura_incompleta(frase), trozos_sin_cubrir(frase)


def test_si_el_parser_no_la_resuelve_no_opina():
    assert trozos_sin_cubrir("explícame qué es una api rest y dame un ejemplo") == []


def _jarvis(con_claude: bool):
    from jarvis_local import jarvis as jmod
    j = jmod.Jarvis.__new__(jmod.Jarvis)
    j.agent_enabled = True
    j.client = MagicMock()
    return j, con_claude


@pytest.mark.parametrize("frase", [T3, T5_CLAUSULA + " y dime qué clima hace en Medellín"])
def test_la_frase_entera_va_al_agente(frase, monkeypatch):
    j, _ = _jarvis(True)
    monkeypatch.setattr("jarvis_local.agent.loop.resuelve_compuestas", lambda c: True)
    assert j._compuesta_para_el_agente(frase) is True


def test_sin_quien_encadene_sigue_la_cascada_de_siempre(monkeypatch):
    j, _ = _jarvis(False)
    monkeypatch.setattr("jarvis_local.agent.loop.resuelve_compuestas", lambda c: False)
    assert j._compuesta_para_el_agente(T3) is False


def test_dos_ordenes_que_el_parser_resuelve_se_siguen_partiendo(monkeypatch):
    j, _ = _jarvis(True)
    monkeypatch.setattr("jarvis_local.agent.loop.resuelve_compuestas", lambda c: True)
    assert j._compuesta_para_el_agente("abre Chrome y pon música") is False
