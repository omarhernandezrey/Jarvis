"""Memoria a largo plazo — madurez (PLAN_CEREBRO §5.9).

Hallado con el banco M1–M5 (claude_real): el dato se guardaba SIN tildes
(«vivo en Bogota») porque el parser normaliza la frase entera para casar sus
patrones; y «recuerda que X» repetido ocupaba un hueco nuevo cada vez.
"""
import logging

import pytest

from jarvis_local.intent.parser import _tramo_original, parse_intent
from jarvis_local.memory_context.recall import AutoRecall
from jarvis_local.storage.memory import MemoryStore, clave_memoria
from jarvis_local.storage.semantic import KeywordIndex


@pytest.mark.parametrize("frase,dato", [
    ("Recuerda que vivo en Bogotá", "vivo en Bogotá"),
    ("recuérdame que ahora vivo en Medellín, me mudé.", "ahora vivo en Medellín, me mudé"),
    ("Ten en cuenta que mi café favorito es el de Señor Ñandú",
     "mi café favorito es el de Señor Ñandú"),
    ("no olvides que el proyecto ATLAS usa Python 3.12!", "el proyecto ATLAS usa Python 3.12"),
])
def test_recordar_conserva_lo_que_escribio_el_usuario(frase, dato):
    i = parse_intent(frase)
    assert (i.tool, i.arguments["text"]) == ("recordar", dato)


def test_tramo_original_sin_coincidencia_devuelve_lo_capturado():
    assert _tramo_original("texto distinto", "otra cosa") == "otra cosa"
    assert _tramo_original("", "") == ""


def test_memoria_sobrevive_a_una_sesion_nueva(tmp_path):
    MemoryStore(tmp_path).add("vivo en Bogotá")
    otra = MemoryStore(tmp_path)              # proceso/sesión nueva: relee disco
    assert [m["text"] for m in otra.list()] == ["vivo en Bogotá"]


def test_duplicado_no_ocupa_otro_hueco(tmp_path):
    mem = MemoryStore(tmp_path)
    a = mem.add("Vivo en Bogotá")
    b = mem.add("  vivo en   bogotá. ")
    assert a is b and len(MemoryStore(tmp_path).list()) == 1


def test_tildes_distinguen_recuerdos(tmp_path):
    mem = MemoryStore(tmp_path)
    mem.add("mi papá se llama Luis")
    mem.add("mi papa favorita es la criolla")
    assert len(mem.list()) == 2
    assert clave_memoria("Papá.") != clave_memoria("papa")


def test_actualizar_un_dato_conserva_ambos_y_el_reciente_va_despues(tmp_path):
    # Comportamiento caracterizado: no hay clave de atributo; el modelo ve los
    # dos recuerdos en orden y resolvió bien «¿en qué ciudad vivo?» (M2, 2/2
    # con Claude real). Si esto cambia, revisar M2.
    mem = MemoryStore(tmp_path)
    mem.add("vivo en Bogotá")
    mem.add("ahora vivo en Medellín, me mudé")
    assert [m["text"] for m in MemoryStore(tmp_path).list()] == [
        "vivo en Bogotá", "ahora vivo en Medellín, me mudé"]


def test_recordar_repetido_por_la_herramienta_no_duplica(tmp_path, monkeypatch):
    from jarvis_local.tools import catalog
    monkeypatch.setattr("jarvis_local.config.BASE_DIR", tmp_path)
    p1 = catalog._remember("mi perro se llama Toby")
    p2 = catalog._remember("Mi perro se llama Toby.")
    assert p1.status.name == p2.status.name == "EXECUTED"
    assert len(MemoryStore(tmp_path / "data").list()) == 1


def test_recall_irrelevante_no_entra_y_queda_en_el_log(tmp_path, caplog):
    mem = MemoryStore(tmp_path)
    mem.add("prefiero el café sin azúcar")
    rec = AutoRecall(mem, KeywordIndex(tmp_path))
    with caplog.at_level(logging.INFO, logger="jarvis_local.memory_context.recall"):
        assert rec.recall("¿cuántos núcleos tiene el procesador?") == []
        assert [m["text"] for m in rec.recall("¿cuánto azúcar le pongo al café?")] == [
            "prefiero el café sin azúcar"]
    logs = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Recall:")]
    assert logs[0].startswith("Recall: 0 de 1") and logs[1].startswith("Recall: 1 de 1")
    assert "café" not in " ".join(logs)       # solo id y score, no el texto
