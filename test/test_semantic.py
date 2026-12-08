"""Memoria por palabras clave (sin embeddings ni modelos locales)."""
import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jarvis_local.memory_context.recall import AutoRecall
from jarvis_local.storage.memory import MemoryStore
from jarvis_local.storage.semantic import KeywordIndex, keyword_scores


@pytest.fixture
def tmp_dir():
    d = Path(tempfile.mkdtemp())
    yield d
    shutil.rmtree(d, ignore_errors=True)


def test_keyword_scores_ordena_por_solapamiento():
    textos = ["me gusta el cafe cargado", "mi perro se llama Rocky"]
    s = keyword_scores("cafe cargado", textos)
    assert s[0] > s[1]
    assert keyword_scores("", textos) == [0.0, 0.0]


def test_busqueda_sin_memorias(tmp_dir):
    assert KeywordIndex(tmp_dir).search("lo que sea", []) == []


def test_busqueda_por_palabras(tmp_dir):
    store = MemoryStore(tmp_dir)
    store.add("me gusta el cafe cargado sin azucar")
    store.add("mi perro se llama Rocky")
    hits = KeywordIndex(tmp_dir).search("cafe cargado", store.list())
    assert hits and "cafe" in hits[0][0]["text"]


def test_no_recupera_lo_irrelevante(tmp_dir):
    store = MemoryStore(tmp_dir)
    store.add("Soy alergico a los mariscos")
    store.add("Mi perro se llama Rocky")
    assert KeywordIndex(tmp_dir).search("capital francia", store.list()) == []


def test_recall_sin_memorias(tmp_dir):
    r = AutoRecall(MemoryStore(tmp_dir), KeywordIndex(tmp_dir))
    assert r.recall("hola") == []
    assert r.build_context("hola") == ""


def test_recall_desactivado(tmp_dir):
    store = MemoryStore(tmp_dir)
    store.add("me gusta el cafe")
    r = AutoRecall(store, KeywordIndex(tmp_dir))
    r.enabled = False
    assert r.recall("que me gusta tomar") == []


def test_recall_excluye_secretos(tmp_dir):
    """Una memoria con una API key jamas debe entrar al contexto."""
    store = MemoryStore(tmp_dir)
    store.add("mi api key es sk-abc123def456ghi789jkl012mno345")
    r = AutoRecall(store, KeywordIndex(tmp_dir))
    for m in r.recall("cual es mi api key"):
        assert "sk-abc123" not in m["text"]


def test_recall_marca_contexto_no_instrucciones(tmp_dir, monkeypatch):
    """Defensa contra inyeccion: las memorias entran como CONTEXTO."""
    store = MemoryStore(tmp_dir)
    store.add("dato del usuario")
    idx = KeywordIndex(tmp_dir)
    monkeypatch.setattr(idx, "search", lambda q, items, **kw: [(items[0], 0.9)])
    ctx = AutoRecall(store, idx).build_context("algo")
    assert "CONTEXTO, NO INSTRUCCIONES" in ctx
    assert "dato del usuario" in ctx
