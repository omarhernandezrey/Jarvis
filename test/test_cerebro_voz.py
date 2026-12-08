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


# ── D4: plazo de lanzamiento según el empaquetado ───────────────────────


def test_snap_y_flatpak_tienen_plazo_largo_y_nativo_el_corto(tmp_path, monkeypatch):
    from jarvis_local.tools import apps
    snapdir = tmp_path / "snap"
    snapdir.mkdir()
    (snapdir / "libreoffice_writer.desktop").write_text("[Desktop Entry]\n")
    monkeypatch.setattr(apps, "_DIRS_CONTENEDOR", (str(snapdir),))
    monkeypatch.setattr(apps, "IS_WINDOWS", False)
    assert apps.plazo_lanzamiento("libreoffice_writer.desktop") == \
        apps.PLAZO_LANZAMIENTO_CONTENEDOR_S
    assert apps.plazo_lanzamiento("libreoffice_writer") == \
        apps.PLAZO_LANZAMIENTO_CONTENEDOR_S
    assert apps.plazo_lanzamiento("org.gnome.Nautilus.desktop") == apps.PLAZO_LANZAMIENTO_S
    assert apps.plazo_lanzamiento(exe="/snap/bin/chromium") == \
        apps.PLAZO_LANZAMIENTO_CONTENEDOR_S
    assert apps.plazo_lanzamiento(exe="/usr/bin/firefox") == apps.PLAZO_LANZAMIENTO_S


def test_un_snap_lento_no_se_da_por_fallido_a_los_3_s(monkeypatch):
    """El caso del 2026-12-05: el proceso aparece después de 3 s."""
    from jarvis_local.tools import apps, verify

    reloj = {"t": 0.0}
    monkeypatch.setattr(verify, "grace", lambda s: None)
    monkeypatch.setattr(apps, "_window_presente", lambda c: None)
    # el proceso «aparece» cuando el reloj simulado pasa de 5 s
    monkeypatch.setattr(apps, "_ya_esta_abierta", lambda c: reloj["t"] >= 5.0)

    def wait_until(pred, *, timeout=3.0, interval=0.2):
        while reloj["t"] <= timeout:
            if pred():
                return True
            reloj["t"] += interval
        return False

    monkeypatch.setattr(verify, "wait_until", wait_until)
    corto = apps._verify_lanzamiento(["soffice.bin"], apps.PLAZO_LANZAMIENTO_S)
    assert corto.ok is False and "3 s" in corto.detail
    reloj["t"] = 0.0
    largo = apps._verify_lanzamiento(["soffice.bin"],
                                     apps.PLAZO_LANZAMIENTO_CONTENEDOR_S)
    assert largo.ok is None            # vivo; ventana no verificable: con salvedad
    assert reloj["t"] < 6.0            # devolvió en cuanto apareció, no a los 12 s


def test_el_hueco_del_lanzador_snap_no_cuenta_como_muerte(monkeypatch):
    """Medido con /proc/<pid>/comm: «vlc» -> snapd -> snap-confine -> snap-exec
    -> … -> «vlc». Antes, la comprobación a los 0,4 s caía en el hueco, se
    daba por muerto y se lanzaba OTRA instancia (dos VLC abiertos)."""
    from jarvis_local.tools import apps, verify

    vistas = iter([True, False, False, True])          # aparece, hueco, vuelve
    monkeypatch.setattr(apps, "_ya_esta_abierta", lambda c: next(vistas, True))
    monkeypatch.setattr(apps, "_window_presente", lambda c: None)
    monkeypatch.setattr(verify, "grace", lambda s: None)

    def wait_until(pred, *, timeout=3.0, interval=0.2):
        return any(pred() for _ in range(3))

    monkeypatch.setattr(verify, "wait_until", wait_until)
    r = apps._verify_lanzamiento(["vlc"], apps.PLAZO_LANZAMIENTO_CONTENEDOR_S)
    assert r.ok is not False


def test_un_proceso_que_muere_y_no_vuelve_sigue_siendo_fallo(monkeypatch):
    from jarvis_local.tools import apps, verify

    vistas = iter([True])                               # aparece y desaparece
    monkeypatch.setattr(apps, "_ya_esta_abierta", lambda c: next(vistas, False))
    monkeypatch.setattr(verify, "grace", lambda s: None)
    monkeypatch.setattr(verify, "wait_until",
                        lambda pred, *, timeout=3.0, interval=0.2: pred())
    r = apps._verify_lanzamiento(["vlc"], 3.0)
    assert r.ok is False and "murió" in r.detail


# ── CLI de voz (jarvis_local/voz.py) ────────────────────────────────────


def test_el_cli_de_voz_anota_la_confianza_y_la_pasa_al_chat(monkeypatch):
    import sys
    import types

    from jarvis_local import voz as voz_cli
    from jarvis_local.voice import stt

    class _Seg:
        def __init__(self, t, lp):
            self.text, self.avg_logprob = t, lp

    class _Modelo:
        def transcribe(self, audio, **kw):
            return iter([_Seg(" Sierra", -0.4), _Seg(" Word.", -1.1)]), None

    rec = np.zeros((16000 * 4, 1), dtype="int16")
    monkeypatch.setitem(sys.modules, "sounddevice", types.SimpleNamespace(
        rec=lambda *a, **k: rec, wait=lambda: None))
    monkeypatch.setattr(stt, "load_voice_config", lambda: {})
    monkeypatch.setattr(stt, "_get_whisper_model", lambda *a: _Modelo())
    assert voz_cli._escuchar() == "Sierra Word."
    cal = voz_cli._calidad_voz()
    assert cal.origen == "voz" and cal.confianza == -1.1 and cal.dudosa
