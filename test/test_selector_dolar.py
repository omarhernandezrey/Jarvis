"""«¿cómo está el dólar hoy?» llega a WolframAlpha con o sin embeddings.

Antes, sin embeddings listos, el selector léxico no conocía «dólar» y el agente
ni se intentaba: el chat respondía «no dispongo de la cotización».
"""
from __future__ import annotations

import pytest

from jarvis_local.agent import retriever, selector

FRASES = ["¿cómo está el dólar hoy?", "a cuánto está el euro", "cotización del bitcoin"]


@pytest.mark.parametrize("frase", FRASES)
def test_lexico_reconoce_divisas(frase):
    assert "preguntar_wolframalpha" in selector.selected_names(frase)


@pytest.mark.parametrize("frase", FRASES)
def test_palabra_clave_se_suma_aunque_los_embeddings_no_la_pongan_arriba(frase, monkeypatch):
    monkeypatch.setattr(retriever, "rank_tools",
                        lambda m: [("noticias", 0.46), ("calcular", 0.41)])
    assert "preguntar_wolframalpha" in retriever.selected_names(frase)


def test_sin_palabra_clave_y_bajo_umbral_sigue_vacio(monkeypatch):
    monkeypatch.setattr(retriever, "rank_tools", lambda m: [("noticias", 0.01)])
    assert retriever.selected_names("jajaja qué bien") == []
