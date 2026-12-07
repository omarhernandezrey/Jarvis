"""«¿cómo está el dólar hoy?» llega a WolframAlpha por el selector léxico.

Antes el selector no conocía «dólar» y el agente ni se intentaba: el chat
respondía «no dispongo de la cotización».
"""
from __future__ import annotations

import pytest

from jarvis_local.agent import retriever, selector

FRASES = ["¿cómo está el dólar hoy?", "a cuánto está el euro", "cotización del bitcoin"]


@pytest.mark.parametrize("frase", FRASES)
def test_lexico_reconoce_divisas(frase):
    assert "preguntar_wolframalpha" in selector.selected_names(frase)


@pytest.mark.parametrize("frase", FRASES)
def test_el_retriever_ofrece_wolframalpha_para_divisas(frase):
    assert "preguntar_wolframalpha" in retriever.selected_names(frase)


def test_sin_palabra_clave_sigue_vacio():
    assert retriever.selected_names("jajaja qué bien") == []
