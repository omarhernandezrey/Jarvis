"""Arranque rápido: precalentado de bge-m3 y caché del índice de herramientas."""
import threading
from unittest.mock import MagicMock

import numpy as np
import pytest

from jarvis_local.agent import retriever, warmup
from jarvis_local.memory_context.recall import AutoRecall
from jarvis_local.storage import semantic
from jarvis_local.storage.memory import MemoryStore

DIM = semantic.EMBED_DIM


def _vectores(textos):
    return [[1.0] * DIM for _ in textos]


@pytest.fixture
def calentamiento_limpio(monkeypatch):
    """Estado global de warmup nuevo y precalentado habilitado."""
    monkeypatch.delenv("JARVIS_NO_WARMUP", raising=False)
    monkeypatch.setattr(warmup, "_hilo", None)
    monkeypatch.setattr(warmup, "_pendiente", threading.Event())
    return warmup


@pytest.fixture
def indice_limpio(monkeypatch, tmp_path):
    """Índice de herramientas sin construir, con caché en un directorio propio."""
    monkeypatch.setattr(retriever, "BASE_DIR", tmp_path)
    llamadas = []

    def _embed(textos):
        llamadas.append(len(textos))
        return _vectores(textos)

    monkeypatch.setattr(retriever, "embed", _embed)
    retriever.reset_index()
    yield llamadas
    retriever.reset_index()


def _bloqueado(monkeypatch):
    """embed() se queda esperando hasta que el test libere el evento."""
    soltar = threading.Event()

    def _embed(textos):
        assert soltar.wait(5), "el test nunca liberó el embedding"
        return _vectores(textos)

    monkeypatch.setattr(semantic, "embed", _embed)
    monkeypatch.setattr(retriever, "construir_indice", lambda: True)
    return soltar


# ---------- hilo de precalentado ----------

def test_se_puede_desactivar(calentamiento_limpio, monkeypatch):
    monkeypatch.setenv("JARVIS_NO_WARMUP", "1")
    assert warmup.iniciar(no_bloquear=True) is None
    assert not warmup.pendiente()


def test_sin_bloqueo_pendiente_hasta_que_termina(calentamiento_limpio, monkeypatch):
    soltar = _bloqueado(monkeypatch)
    hilo = warmup.iniciar(no_bloquear=True)
    assert warmup.pendiente()
    assert warmup.iniciar(no_bloquear=True) is hilo, "solo un hilo por proceso"
    soltar.set()
    hilo.join(5)
    assert not warmup.pendiente()


def test_sin_claude_los_turnos_esperan(calentamiento_limpio, monkeypatch):
    soltar = _bloqueado(monkeypatch)
    hilo = warmup.iniciar(no_bloquear=False)
    assert not warmup.pendiente()
    soltar.set()
    hilo.join(5)


def test_decide_segun_haya_claude(calentamiento_limpio, monkeypatch):
    soltar = _bloqueado(monkeypatch)
    from jarvis_local.ollama_client.claude import ClaudeClient
    monkeypatch.setattr(ClaudeClient, "desde_config", lambda *a, **k: object())
    hilo = warmup.iniciar()
    assert warmup.pendiente()
    soltar.set()
    hilo.join(5)


def test_sin_ollama_no_construye_el_indice(calentamiento_limpio, monkeypatch):
    construir = MagicMock()
    monkeypatch.setattr(semantic, "embed", lambda t: None)
    monkeypatch.setattr(retriever, "construir_indice", construir)
    warmup.iniciar(no_bloquear=True).join(5)
    construir.assert_not_called()
    assert not warmup.pendiente()


def test_un_fallo_no_deja_el_estado_pendiente(calentamiento_limpio, monkeypatch):
    def _revienta(textos):
        raise RuntimeError("boom")

    monkeypatch.setattr(semantic, "embed", _revienta)
    warmup.iniciar(no_bloquear=True).join(5)
    assert not warmup.pendiente()


# ---------- caché del índice de herramientas ----------

def test_indice_se_cachea_en_disco(indice_limpio, tmp_path):
    assert retriever.construir_indice()
    assert (tmp_path / "data" / "tool_index.npz").exists()
    retriever.reset_index()  # como un arranque nuevo
    assert retriever.construir_indice()
    assert indice_limpio == [len(retriever.TOOLS)], "el segundo arranque no embebe"
    assert not list((tmp_path / "data").glob("*.tmp.npz"))


def test_cambiar_una_descripcion_invalida_la_cache(indice_limpio, monkeypatch):
    retriever.construir_indice()
    retriever.reset_index()
    original = retriever._texto_indexable
    monkeypatch.setattr(retriever, "_texto_indexable",
                        lambda t: original(t) + " nuevo")
    retriever.construir_indice()
    assert len(indice_limpio) == 2


@pytest.mark.parametrize("contenido", ["basura", "forma"])
def test_cache_corrupta_se_recalcula(indice_limpio, tmp_path, contenido):
    retriever.construir_indice()
    ruta = tmp_path / "data" / "tool_index.npz"
    if contenido == "basura":
        ruta.write_bytes(b"esto no es un npz")
    else:
        huella = retriever._huella(
            [retriever._texto_indexable(t) for t in retriever.TOOLS])
        np.savez(ruta, huella=np.array(huella), matriz=np.zeros((2, 3)))
    retriever.reset_index()
    assert retriever.construir_indice()
    assert len(indice_limpio) == 2
    assert retriever._matriz.shape == (len(retriever.TOOLS), DIM)


def test_si_no_se_puede_escribir_sigue_funcionando(indice_limpio, tmp_path):
    (tmp_path / "data").write_text("un archivo donde iría la carpeta")
    assert retriever.construir_indice()


def test_ranking_no_espera_mientras_calienta(indice_limpio, monkeypatch):
    monkeypatch.setattr(warmup, "pendiente", lambda: True)
    assert retriever.rank_tools("qué hora es") == []
    assert indice_limpio == []


# ---------- recuerdo automático ----------

def test_recall_usa_palabras_mientras_calienta(tmp_path, monkeypatch):
    def _prohibido(*a, **k):
        raise AssertionError("no debe llamar a Ollama mientras calienta")

    monkeypatch.setattr(semantic, "embed", _prohibido)
    monkeypatch.setattr(warmup, "pendiente", lambda: True)
    store = MemoryStore(tmp_path)
    store.add("prefiero el cafe sin azucar")
    r = AutoRecall(store, semantic.SemanticIndex(tmp_path))
    hits = r.recall("cafe sin azucar")
    assert [m["text"] for m in hits] == ["prefiero el cafe sin azucar"]


def test_recall_vuelve_a_ser_semantico_al_terminar(tmp_path, monkeypatch):
    monkeypatch.setattr(semantic, "embed", _vectores)
    estado = {"pendiente": True}
    monkeypatch.setattr(warmup, "pendiente", lambda: estado["pendiente"])
    store = MemoryStore(tmp_path)
    store.add("prefiero el cafe sin azucar")
    r = AutoRecall(store, semantic.SemanticIndex(tmp_path))
    assert r.recall("que me gusta tomar") == []   # sin palabras en común
    estado["pendiente"] = False
    assert len(r.recall("que me gusta tomar")) == 1


# ---------- modelo local ----------

@pytest.mark.parametrize("claude, precalienta", [(True, False), (False, True)])
def test_con_claude_no_se_precalienta_el_modelo_local(claude, precalienta):
    from jarvis_local.jarvis import Jarvis

    j = Jarvis.__new__(Jarvis)
    j.cfg = {"ollama": {"model": "modelo"}}
    j.client = MagicMock()
    j.client.claude_disponible.return_value = claude
    j._warmup_model = MagicMock()
    j._ensure_model()
    assert j._warmup_model.called is precalienta
