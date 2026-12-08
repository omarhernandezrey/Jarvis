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


@pytest.mark.parametrize("frase,herramienta", [
    ("reprodue musica de antonio aguilar", "reproducir_en_spotify"),
    ("reprioduce back in black", "reproducir_en_spotify"),
    ("que estas viendo ahora", "ver_pantalla"),
    ("llueve hoy", "clima"),
])
def test_frases_coloquiales_y_con_errores_llegan_a_su_herramienta(frase, herramienta):
    """Sin embeddings, las frases de ejemplo y la tolerancia a errores de
    escritura cubren lo que las pistas exactas no."""
    assert herramienta in selector.selected_names(frase)


@pytest.mark.parametrize("frase", ["hola como estas", "jajaja que bien", "gracias Jarvis"])
def test_la_charla_no_ofrece_herramientas(frase):
    assert selector.selected_names(frase) == []
