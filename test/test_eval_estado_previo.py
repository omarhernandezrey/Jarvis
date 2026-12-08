"""La batería siembra el listado de empleos que el turno anterior habría dejado.

Sin él, «ábreme la segunda» no tenía qué abrir y el agente volvía a buscar
(`buscar_empleo,abrir_oferta_empleo`): un fallo de la batería, no de Jarvis.
"""
from __future__ import annotations

import pytest

from jarvis_local.eval.cases import CONTEXTUALES, OFERTAS_PREVIAS, estado_previo
from jarvis_local.intent.parser import parse_intent
from jarvis_local.tools import jobs


def test_cada_caso_sembrado_es_un_caso_contextual():
    entradas = {entrada for _h, entrada, _e in CONTEXTUALES}
    assert set(OFERTAS_PREVIAS) <= entradas


def test_siembra_el_listado_y_la_frase_abre_la_oferta():
    with estado_previo("abreme la segunda"):
        assert len(jobs._last_results) == OFERTAS_PREVIAS["abreme la segunda"]
        r = parse_intent("abreme la segunda")
        assert r.tool == "open_job"
    assert jobs._last_results == []


def test_un_caso_sin_estado_no_hereda_listado():
    with estado_previo("ahora abre whatsapp"):
        assert jobs._last_results == []


def test_vacia_el_listado_aunque_el_caso_falle():
    with pytest.raises(RuntimeError), estado_previo("abreme la segunda"):
        raise RuntimeError("caso roto")
    assert jobs._last_results == []
