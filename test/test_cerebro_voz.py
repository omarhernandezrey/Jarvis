"""PLAN_CEREBRO D2 (cableado de interfaces) y D5 (trazabilidad de voz).

La confianza del STT viaja de la voz al chat sin cambiar las señales Qt, y
cada frase de manos libres deja una línea en logs/voz.jsonl. El audio solo
se guarda si el usuario lo pide (JARVIS_GUARDAR_AUDIO=1).
"""
import json
import wave

import numpy as np
import pytest

from jarvis_local.intent import entrada
from jarvis_local.voice import escucha, manos_libres

# ── registro texto -> confianza ─────────────────────────────────────────


@pytest.fixture(autouse=True)
def _limpio():
    entrada._pendientes.clear()
    yield
    entrada._pendientes.clear()


def test_anotar_y_tomar_una_sola_vez():
    entrada.anotar_voz("Abre  Word.", -0.9, ahora=100.0)
    c = entrada.tomar_calidad_voz("abre word.", ahora=101.0)   # espacios/mayúsculas
    assert c.origen == "voz" and c.confianza == -0.9 and c.dudosa
    otra = entrada.tomar_calidad_voz("abre word.", ahora=102.0)
    assert otra.confianza is None and not otra.dudosa


def test_la_anotacion_caduca():
    entrada.anotar_voz("abre word", -0.9, ahora=0.0)
    c = entrada.tomar_calidad_voz("abre word", ahora=entrada._CADUCIDAD_S + 1)
    assert c.confianza is None


def test_las_caducadas_se_purgan_al_anotar():
    entrada.anotar_voz("vieja", -0.9, ahora=0.0)
    entrada.anotar_voz("nueva", -0.1, ahora=entrada._CADUCIDAD_S + 5)
    assert list(entrada._pendientes) == ["nueva"]


def test_el_umbral_de_config_se_aplica_al_tomar():
    entrada.anotar_voz("sube el volumen", -0.7, ahora=1.0)
    c = entrada.tomar_calidad_voz("sube el volumen", {"stt_confianza_dudosa": -0.8},
                                  ahora=2.0)
    assert not c.dudosa


# ── manos libres anota y registra ───────────────────────────────────────


def test_manos_libres_registra_la_frase_en_voz_jsonl(tmp_path, monkeypatch):
    ruta = tmp_path / "voz.jsonl"
    monkeypatch.setattr(escucha, "ruta_registro", lambda: ruta)
    manos_libres._registrar_frase("abre el volumen", -0.62, "orden")
    linea = json.loads(ruta.read_text().splitlines()[-1])
    assert linea["origen"] == "manos_libres"
    assert linea["texto"] == "abre el volumen"
    assert linea["confianza"] == -0.62 and linea["accion"] == "orden"


def test_manos_libres_anota_la_confianza_de_la_orden():
    manos_libres._anotar_calidad("abre el volumen", -0.62)
    assert entrada.tomar_calidad_voz("abre el volumen").confianza == -0.62


# ── audio opt-in ────────────────────────────────────────────────────────


def _tono(s=0.5, sr=16000):
    t = np.arange(int(s * sr)) / sr
    return (0.3 * np.sin(2 * np.pi * 220 * t)).astype("float32")


def test_sin_permiso_no_se_guarda_audio(tmp_path, monkeypatch):
    monkeypatch.setattr(escucha, "ruta_registro", lambda: tmp_path / "voz.jsonl")
    monkeypatch.delenv("JARVIS_GUARDAR_AUDIO", raising=False)
    assert escucha.guardar_audio_si_pedido(_tono(), 16000) is None
    assert not (tmp_path / "voz_audio").exists()


def test_con_permiso_guarda_un_wav_valido(tmp_path, monkeypatch):
    monkeypatch.setattr(escucha, "ruta_registro", lambda: tmp_path / "voz.jsonl")
    monkeypatch.setenv("JARVIS_GUARDAR_AUDIO", "1")
    nombre = escucha.guardar_audio_si_pedido(_tono(), 16000)
    assert nombre and nombre.endswith(".wav")
    with wave.open(str(tmp_path / "voz_audio" / nombre)) as w:
        assert w.getframerate() == 16000 and w.getnchannels() == 1
        assert w.getnframes() == 8000


def test_conserva_solo_los_ultimos(tmp_path, monkeypatch):
    monkeypatch.setattr(escucha, "ruta_registro", lambda: tmp_path / "voz.jsonl")
    monkeypatch.setattr(escucha, "MAX_AUDIOS_GUARDADOS", 3)
    monkeypatch.setenv("JARVIS_GUARDAR_AUDIO", "1")
    for _ in range(6):
        escucha.guardar_audio_si_pedido(_tono(0.05), 16000)
    assert len(list((tmp_path / "voz_audio").glob("*.wav"))) == 3


def test_un_fallo_al_guardar_no_lanza(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_GUARDAR_AUDIO", "1")
    archivo = tmp_path / "no_es_carpeta"
    archivo.write_text("x")
    monkeypatch.setattr(escucha, "ruta_registro", lambda: archivo / "voz.jsonl")
    assert escucha.guardar_audio_si_pedido(_tono(), 16000) is None


# ── ChatService pasa la calidad al núcleo ───────────────────────────────


def test_chat_service_entrega_la_calidad_a_jarvis(qapp):
    from jarvis_local.ui.hud.chat_service import ChatService
    from jarvis_local.ui.hud.conversation_model import ConversationModel
    from jarvis_local.ui.hud.viewmodel import ViewModel

    recibido = {}

    class _J:
        client = object()

        def chat(self, texto, calidad=None):
            recibido["calidad"] = calidad
            return "ok"

    svc = ChatService(ViewModel(), ConversationModel())
    svc._jarvis = _J()
    svc._ensure_jarvis = lambda: None
    svc._publicar_cerebro = lambda _c: None
    cal = entrada.CalidadEntrada(origen="voz", confianza=-0.9)
    svc._run("abre word", cal)
    assert recibido["calidad"] is cal


# ── D3: contexto de Whisper medido ──────────────────────────────────────


def test_el_contexto_de_whisper_nombra_las_apps_y_no_sesga_a_volumen():
    """Con «¿Cómo está el clima…? Sube el volumen» y sin «Word», Whisper oyó
    «abre Word» como «¿cómo está el volumen?» (matriz de PLAN_CEREBRO §5.2)."""
    v = escucha.VOCABULARIO
    for app in ("Word", "WhatsApp", "Chrome"):
        assert app in v
    assert "Cómo está" not in v
