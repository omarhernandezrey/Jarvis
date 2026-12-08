"""F4 — fases ciegas del robot: transcribir (STT) y sintetizar (TTS) ya no se ven inactivas.

- STT: tras la escucha y antes de tener texto el robot está `transcribing` (fase `procesar_voz`).
- TTS: con respuesta que se va a hablar el robot sigue `thinking` hasta `speaking`; si no se habla
  (o la síntesis falla / vence el tope) va a `idle` como siempre.
"""
from __future__ import annotations

import sys
import threading
import time
import types

import numpy as np
import pytest
from PySide6.QtCore import QObject, Signal

from jarvis_local.ui.robot.puente import ESTADOS, RobotBridge
from jarvis_local.ui.robot.runtime import TOPE_SINTESIS_MS, RobotRuntime


class _Vm(QObject):
    stateChanged = Signal(str)

    def __init__(self):
        super().__init__()
        self.state = "idle"

    def poner(self, estado: str) -> None:
        """Como `ViewModel.set_state`: cambia y avisa solo si de verdad cambió."""
        if estado != self.state:
            self.state = estado
            self.stateChanged.emit(estado)


class _Chat(QObject):
    userTurn = Signal(str)
    assistantToken = Signal(str)
    assistantEnd = Signal(str, str, str)
    cerebroChanged = Signal(str)
    toolStarted = Signal(str)
    errorTurn = Signal(str)
    busyChanged = Signal(bool)

    def __init__(self):
        super().__init__()
        self.busy = False
        self.enviados: list[str] = []

    def send(self, t, calidad=None):
        self.enviados.append(t)

    def cancel(self):
        pass


class _Voz(QObject):
    audio = Signal(float, list)
    micStateChanged = Signal(str)
    boca = Signal(float, float)
    transcribed = Signal(str)
    notice = Signal(str)
    listenNotice = Signal(str)
    synthesizingChanged = Signal(bool)

    def __init__(self):
        super().__init__()
        self.micState = "inactive"
        self.hablado: list[str] = []

    def set_busy_check(self, fn):
        pass

    def speak(self, t):
        self.hablado.append(t)

    def stop_speech(self):
        pass

    def shutdown(self):
        pass


class _Manos(QObject):
    orden = Signal(str)
    interrupcion = Signal(str)
    atento = Signal()
    nivel = Signal(float)
    aviso = Signal(str)

    def iniciar(self):
        pass

    def detener(self):
        pass

    def respuesta_terminada(self):
        pass


@pytest.fixture
def rt(qapp):
    b, vm, chat, voz, manos = RobotBridge(), _Vm(), _Chat(), _Voz(), _Manos()
    r = RobotRuntime(b, vm, chat, voz, alternar_chat=lambda: None, cerrar_chat=lambda: None,
                     voz_activada=lambda: True, manos_libres=manos, orden_de_voz=lambda t: None)
    estados: list[str] = []
    b.estado.connect(estados.append)
    return types.SimpleNamespace(r=r, b=b, vm=vm, chat=chat, voz=voz, manos=manos, estados=estados)


def _empieza_stt(x):
    """Lo que hace `VoiceService.stop_recording`: micrófono `transcribing` y VM `thinking`."""
    x.vm.poner("listening")
    x.voz.micState = "transcribing"
    x.voz.micStateChanged.emit("transcribing")
    x.vm.poner("thinking")


def test_el_puente_conoce_transcribing():
    assert "transcribing" in ESTADOS
    b = RobotBridge()
    vistos: list[str] = []
    b.estado.connect(vistos.append)
    b.poner_estado("transcribing")
    assert vistos == ["transcribing"]


# ── 1. transcribir ────────────────────────────────────────────────────────
def test_stt_en_curso_es_transcribing_y_con_texto_pasa_a_thinking(rt):
    rt.vm.poner("listening")
    assert rt.estados[-1] == "listening"
    _empieza_stt(rt)
    assert rt.estados[-1] == "transcribing"
    # Llega el texto: el chat toma el turno (busy) y recién después el STT suelta el micrófono.
    rt.chat.busy = True
    rt.voz.transcribed.emit("qué hora es")
    rt.voz.micState = "inactive"
    rt.voz.micStateChanged.emit("inactive")
    assert rt.estados == ["listening", "transcribing", "thinking"]


def test_stt_sin_texto_vuelve_a_idle_sin_pasar_por_thinking(rt):
    _empieza_stt(rt)
    rt.voz.micState = "inactive"
    rt.voz.micStateChanged.emit("inactive")          # descartado: chat sin turno
    assert rt.estados[-1] == "idle"
    rt.vm.poner("idle")                              # `_on_transcripcion_lista` lo confirma
    assert rt.estados == ["listening", "transcribing", "idle"]


def test_stt_cancelado_no_deja_transcribing(rt):
    _empieza_stt(rt)
    rt.voz.micState = "inactive"
    rt.voz.micStateChanged.emit("inactive")
    rt.vm.poner("idle")
    assert rt.b.estado_actual == "idle"


def test_thinking_sin_stt_sigue_siendo_thinking(rt):
    rt.chat.busy = True
    rt.vm.poner("thinking")
    assert rt.estados == ["thinking"]


def test_thinking_con_stt_pero_chat_ocupado_es_thinking(rt):
    rt.voz.micState = "transcribing"
    rt.chat.busy = True
    rt.vm.poner("thinking")
    assert rt.estados == ["thinking"]


# ── 2. sintetizar ─────────────────────────────────────────────────────────
def test_respuesta_hablada_mantiene_thinking_hasta_speaking(rt):
    rt.chat.busy = True
    rt.vm.poner("thinking")
    # Orden real de señales: assistantEnd (habla -> síntesis) ANTES del idle del finally.
    rt.voz.synthesizingChanged.emit(True)
    rt.chat.busy = False
    rt.vm.poner("idle")
    assert rt.estados == ["thinking"], "no cae a idle mientras se sintetiza"
    rt.vm.poner("speaking")                           # el TTS empieza a sonar
    rt.voz.synthesizingChanged.emit(False)            # y suelta el hueco DESPUÉS de speaking
    assert rt.estados == ["thinking", "speaking"]
    rt.vm.poner("idle")                               # fin de la locución
    assert rt.estados == ["thinking", "speaking", "idle"]


def test_respuesta_no_hablada_va_a_idle_como_siempre(rt):
    rt.chat.busy = True
    rt.vm.poner("thinking")
    rt.chat.busy = False
    rt.vm.poner("idle")
    assert rt.estados == ["thinking", "idle"]


def test_sintesis_que_falla_libera_el_robot(rt):
    rt.chat.busy = True
    rt.vm.poner("thinking")
    rt.voz.synthesizingChanged.emit(True)
    rt.chat.busy = False
    rt.vm.poner("idle")
    assert rt.estados == ["thinking"]
    rt.voz.synthesizingChanged.emit(False)            # TTS sin audio: nunca llegó speaking
    assert rt.estados == ["thinking", "idle"]


def test_tope_de_sintesis_libera_si_nadie_avisa(rt):
    rt.chat.busy = True
    rt.vm.poner("thinking")
    rt.voz.synthesizingChanged.emit(True)
    serie = rt.r._serie_sint
    rt.chat.busy = False
    rt.vm.poner("idle")
    assert rt.b.estado_actual == "thinking"
    rt.r._sintesis_vencio(serie)
    assert rt.b.estado_actual == "idle" and rt.r._sintetizando is False
    assert 0 < TOPE_SINTESIS_MS <= 30_000


def test_tope_viejo_no_libera_una_sintesis_nueva(rt):
    rt.voz.synthesizingChanged.emit(True)
    vieja = rt.r._serie_sint
    rt.voz.synthesizingChanged.emit(False)
    rt.voz.synthesizingChanged.emit(True)
    rt.r._sintesis_vencio(vieja)
    assert rt.r._sintetizando is True


def test_liberar_la_sintesis_no_pisa_un_turno_nuevo(rt):
    rt.voz.synthesizingChanged.emit(True)
    rt.chat.busy = True
    rt.vm.poner("thinking")                           # otro turno ya piensa
    rt.voz.synthesizingChanged.emit(False)
    assert rt.b.estado_actual == "thinking"


def test_barge_in_durante_la_sintesis_sigue_escuchando(rt):
    rt.chat.busy = True
    rt.vm.poner("thinking")
    rt.voz.synthesizingChanged.emit(True)
    rt.chat.busy = False
    rt.vm.poner("idle")
    rt.manos.interrupcion.emit("")                    # «Jarvis, para»
    assert rt.b.estado_actual == "listening"
    rt.voz.synthesizingChanged.emit(False)            # la síntesis cortada termina después
    assert rt.b.estado_actual == "listening"


def test_orden_de_voz_hablada_tras_stt_no_cae_a_idle(rt):
    """Orden atendida sin modelo (chat sin turno): se habla; el STT suelta el micro con la
    síntesis ya en marcha -> sigue pensando, no idle."""
    _empieza_stt(rt)
    rt.voz.synthesizingChanged.emit(True)             # `_enviar` -> `_hablar` -> speak
    rt.voz.micState = "inactive"
    rt.voz.micStateChanged.emit("inactive")
    assert rt.b.estado_actual == "thinking"
    rt.vm.poner("speaking")
    rt.voz.synthesizingChanged.emit(False)
    assert rt.estados[-1] == "speaking"


# ── VoiceService real: orden de señales ───────────────────────────────────
def _voz_real(monkeypatch, audio=None, sr=16000):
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
    monkeypatch.setattr(tts, "_mp3_bytes_to_numpy", lambda data: (audio, sr))
    return VoiceService(ViewModel())


def _esperar(qapp, cond, s=5.0):
    t0 = time.monotonic()
    while not cond() and time.monotonic() - t0 < s:
        qapp.processEvents()
        time.sleep(0.005)
    qapp.processEvents()
    return cond()


def test_voz_real_suelta_la_sintesis_justo_despues_de_speaking(qapp, monkeypatch):
    audio = (np.sin(np.linspace(0, 2000, 8000)) * 0.3).astype("float32")
    v = _voz_real(monkeypatch, audio)
    orden: list = []
    v.synthesizingChanged.connect(lambda a: orden.append(("sint", a)))
    v.wantState.connect(lambda e: orden.append(("estado", e)))
    v.speak("Hola, qué tal.")
    assert _esperar(qapp, lambda: ("sint", False) in orden)
    assert orden[0] == ("sint", True)
    assert orden.index(("estado", "speaking")) < orden.index(("sint", False))
    assert orden.count(("sint", False)) == 1                # una sola vez (no otra en el finally)


def test_voz_real_sin_audio_tambien_suelta(qapp, monkeypatch):
    v = _voz_real(monkeypatch, np.zeros(10, dtype="float32"))
    monkeypatch.setattr(v, "_resolve_samples", lambda text: (None, 0))   # TTS caído
    orden: list = []
    v.synthesizingChanged.connect(orden.append)
    v.speak("Hola.")
    assert _esperar(qapp, lambda: orden == [True, False])


def test_voz_real_texto_vacio_tras_limpiar_no_deja_pendiente(qapp, monkeypatch):
    v = _voz_real(monkeypatch, np.zeros(10, dtype="float32"))
    orden: list = []
    v.synthesizingChanged.connect(orden.append)
    v.speak("🚀 ---")                                        # `a_hablado` lo deja vacío
    assert _esperar(qapp, lambda: orden == [True, False])


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_voz_real_excepcion_en_speak_suelta(qapp, monkeypatch):
    v = _voz_real(monkeypatch, np.zeros(10, dtype="float32"))

    def _roto(text, emocion=""):
        raise RuntimeError("boom")
    monkeypatch.setattr(v, "_speak", _roto)
    orden: list = []
    v.synthesizingChanged.connect(orden.append)
    v.speak("Hola.")
    assert _esperar(qapp, lambda: orden == [True, False])


def test_voz_real_dos_locuciones_solo_notifican_los_extremos(qapp, monkeypatch):
    v = _voz_real(monkeypatch, np.zeros(10, dtype="float32"))
    puerta = threading.Event()
    monkeypatch.setattr(v, "_speak", lambda text, emocion="": puerta.wait(5))
    orden: list = []
    v.synthesizingChanged.connect(orden.append)
    v.speak("Uno.")
    v.speak("Dos.")
    qapp.processEvents()
    assert orden == [True]
    puerta.set()
    assert _esperar(qapp, lambda: orden == [True, False])


def test_voz_real_no_sintetiza_si_el_usuario_dicta(qapp, monkeypatch):
    v = _voz_real(monkeypatch, np.zeros(10, dtype="float32"))
    v._mic_state = "listening"
    orden: list = []
    v.synthesizingChanged.connect(orden.append)
    v.speak("Hola.")
    qapp.processEvents()
    assert orden == []


def test_voz_real_stt_emite_transcribing_antes_de_thinking(qapp, monkeypatch):
    from jarvis_local.ui.hud.viewmodel import ViewModel
    from jarvis_local.ui.hud.voice_service import VoiceService

    v = VoiceService(ViewModel())
    monkeypatch.setattr(v, "_transcribe", lambda gen=None: None)
    v._mic_state = "listening"
    orden: list = []
    v.micStateChanged.connect(lambda e: orden.append(("mic", e)))
    v.wantState.connect(lambda e: orden.append(("estado", e)))
    v.stop_recording()
    assert orden == [("mic", "transcribing"), ("estado", "thinking")]
    assert v.micState == "transcribing"
