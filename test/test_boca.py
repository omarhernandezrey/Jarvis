"""Sincronía labial: forma de la boca a partir del audio que suena."""
from __future__ import annotations

import math
import sys
import threading
import time
import types

import numpy as np

from jarvis_local.ui.robot.puente import RobotBridge
from jarvis_local.voice.boca import forma_boca

SR = 16000


def _seno(hz, db, n=1024):
    t = np.arange(n) / SR
    return (10 ** (db / 20) * np.sqrt(2) * np.sin(2 * np.pi * hz * t)).astype(np.float32)


def test_silencio_es_boca_cerrada():
    assert forma_boca(np.zeros(1024, dtype=np.float32), SR) == (0.0, 0.0)


def test_vocal_oscura_fuerte_abre_y_redondea():
    ap, red = forma_boca(_seno(400, -12), SR)
    assert ap > 0.95 and red > 0.6


def test_sonido_agudo_abre_sin_redondear():
    x = _seno(1500, -15) + _seno(2500, -15)
    ap, red = forma_boca(x, SR)
    assert ap > 0.5 and red < 0.3


def test_bajo_el_umbral_la_apertura_es_cero():
    assert forma_boca(_seno(400, -60), SR) == (0.0, 0.0)


def test_apertura_lineal_en_db():
    ap, _ = forma_boca(_seno(400, -30), SR)   # a mitad entre -45 y -15
    assert abs(ap - 0.5) < 0.05


def test_entradas_raras_no_revientan():
    assert forma_boca(np.array([], dtype=np.float32), SR) == (0.0, 0.0)
    assert forma_boca(np.full(64, np.nan, dtype=np.float32), SR) == (0.0, 0.0)
    assert forma_boca(np.full(64, np.inf, dtype=np.float32), SR) == (0.0, 0.0)
    assert forma_boca(_seno(400, -12), 0) == (0.0, 0.0)
    assert forma_boca(None, SR) == (0.0, 0.0)  # type: ignore[arg-type]
    ap, red = forma_boca(_seno(400, -12, n=1), SR)
    assert 0.0 <= ap <= 1.0 and 0.0 <= red <= 1.0


def test_puente_boca_se_acota_y_descarta_no_finitos():
    b = RobotBridge()
    vistos = []
    b.boca.connect(lambda a, r: vistos.append((a, r)))
    for par in ((0.5, 0.2), (7, -1), (math.nan, 0.5), (0.5, math.inf), ("x", 0), (None, None)):
        b.poner_boca(*par)
    assert vistos == [(0.5, 0.2), (1.0, 0.0)]


def _montar_voz(monkeypatch, audio, emitir_en_micro=False):
    from jarvis_local.ui.hud.viewmodel import ViewModel
    from jarvis_local.ui.hud.voice_service import VoiceService
    from jarvis_local.voice import tts

    class CallbackStop(Exception):
        pass

    class Salida:
        def __init__(self, *, samplerate, channels, dtype, blocksize, callback):
            self._cb, self._bs = callback, blocksize

        def __enter__(self):
            try:
                for _ in range(len(audio) // self._bs):
                    self._cb(np.zeros((self._bs, 1), dtype="float32"), self._bs, None, None)
            except CallbackStop:
                pass
            return self

        def __exit__(self, *a):
            return False

    falso = types.SimpleNamespace(OutputStream=Salida, CallbackStop=CallbackStop,
                                  sleep=lambda ms: time.sleep(0.001))
    monkeypatch.setitem(sys.modules, "sounddevice", falso)
    monkeypatch.setattr(tts, "_cache_get", lambda text: b"MP3")
    monkeypatch.setattr(tts, "_cache_put", lambda text, data: None)
    monkeypatch.setattr(tts, "_mp3_bytes_to_numpy", lambda data: (audio, SR))
    return VoiceService(ViewModel())


def test_voice_service_emite_boca_al_hablar_y_cierra_al_final(qapp, monkeypatch):
    audio = _seno(400, -12, n=SR // 2)
    v = _montar_voz(monkeypatch, audio)
    vistos = []
    v.boca.connect(lambda a, r: vistos.append((a, r)))
    hilo = threading.Thread(target=v._speak, args=("Hola, qué tal.",))
    hilo.start()
    hilo.join(5.0)
    assert not hilo.is_alive()
    qapp.processEvents()
    assert any(a > 0.9 for a, _ in vistos)
    assert vistos[-1] == (0.0, 0.0)
    assert sum(1 for p in vistos if p == (0.0, 0.0)) == 1


def test_el_microfono_no_emite_boca(qapp, monkeypatch):
    from jarvis_local.ui.hud.viewmodel import ViewModel
    from jarvis_local.ui.hud.voice_service import VoiceService

    capturado = {}

    class Entrada:
        def __init__(self, **kw):
            capturado["cb"] = kw["callback"]

        def start(self):
            pass

        def stop(self):
            pass

        def close(self):
            pass

    monkeypatch.setitem(sys.modules, "sounddevice", types.SimpleNamespace(InputStream=Entrada))
    v = VoiceService(ViewModel())
    vistos, niveles = [], []
    v.boca.connect(lambda a, r: vistos.append((a, r)))
    v.audio.connect(lambda n, e: niveles.append(n))
    v.start_recording()
    cb = capturado.get("cb")
    assert cb is not None
    pcm = (_seno(400, -12) * 32767).astype("int16").reshape(-1, 1)
    for _ in range(3):
        cb(pcm, len(pcm), None, None)
    v.shutdown()
    assert niveles, "el micrófono sí debe mover el nivel"
    assert vistos == []
