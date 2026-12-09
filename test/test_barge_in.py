"""Interrumpir a Jarvis mientras habla o piensa (barge-in), con dobles de audio.

Cortan: «para» (y demás órdenes de parada), «Jarvis» y «Jarvis, <orden>». NO corta el eco
de su propia voz ni la charla de fondo. La cancelación detiene los tokens del chat.
"""
from __future__ import annotations

import threading
import time
import types

import numpy as np
import pytest
from PySide6.QtCore import QObject, Signal

from jarvis_local.ui.robot.puente import RobotBridge
from jarvis_local.ui.robot.runtime import RobotRuntime
from jarvis_local.voice.manos_libres import (
    BLOQUE,
    PISO_DE_ECO_INICIAL,
    SR,
    UMBRAL_DE_ECO,
    Accion,
    DecisorDeActivacion,
    EscuchaManosLibres,
    Estado,
    SegmentadorDeFrases,
    es_orden_de_parada,
    parecido_con_eco,
)

RNG = np.random.default_rng(11)
HABLADO = ("El clima de hoy en Bogotá es soleado, con dieciocho grados y poca "
           "probabilidad de lluvia para la tarde. Mañana se espera un día nublado.")


def ruido(seg: float, amp: float = 0.0005) -> np.ndarray:
    return (RNG.standard_normal(int(seg * SR)) * amp).astype(np.float32)


def voz(seg: float, amp: float = 0.1) -> np.ndarray:
    t = np.arange(int(seg * SR)) / SR
    return (amp * np.sin(2 * np.pi * 220 * t) * (0.6 + 0.4 * np.sin(2 * np.pi * 3 * t))
            ).astype(np.float32)


# ── órdenes de parada ────────────────────────────────────────────────────
@pytest.mark.parametrize("frase", [
    "para", "Para.", "¡Para ya!", "espera", "Espera un momento", "silencio",
    "Cállate", "cállate ya", "stop", "Jarvis, para", "Jarvis para por favor",
])
def test_orden_de_parada_dicha_sola(frase):
    assert es_orden_de_parada(frase)


@pytest.mark.parametrize("frase", [
    "", "para mañana recuérdame comprar pan", "es para ti", "qué hora es",
    "no pares", "espera que te cuento una cosa muy larga", "Jarvis", "parabrisas",
    "el silencio de los corderos",
])
def test_no_es_parada_por_subcadena_ni_dentro_de_una_frase(frase):
    assert not es_orden_de_parada(frase)


# ── filtro de eco ────────────────────────────────────────────────────────
def test_eco_un_trozo_de_lo_que_dice_se_parece():
    assert parecido_con_eco("hoy en Bogotá es soleado con dieciocho grados", HABLADO) > 0.9
    # Whisper oye mal alguna palabra: sigue siendo eco.
    assert parecido_con_eco("oy en bogota es soleado con diesiocho grados", HABLADO) > UMBRAL_DE_ECO


def test_eco_lo_que_dice_el_usuario_no_se_parece():
    for frase in ("Jarvis, para", "Jarvis, mejor dime el clima de Medellín", "silencio"):
        assert parecido_con_eco(frase, HABLADO) <= UMBRAL_DE_ECO, frase
    assert parecido_con_eco("para", "") == 0.0
    assert parecido_con_eco("", HABLADO) == 0.0


def test_eco_con_progreso_solo_mira_lo_que_esta_diciendo_ahora():
    largo = "para empezar te cuento el plan. " + "uno dos tres cuatro cinco seis siete. " * 8
    # Sin progreso, el «para» del principio haría pasar por eco un «para» del usuario.
    assert parecido_con_eco("para", largo) == 1.0
    assert parecido_con_eco("para", largo, progreso=0.9) <= UMBRAL_DE_ECO
    assert parecido_con_eco("para", largo, progreso=0.9, desde=0.8) <= UMBRAL_DE_ECO
    assert parecido_con_eco("para", largo, progreso=0.05) == 1.0
    assert parecido_con_eco("para", largo, progreso=0.5, desde=0.0) == 1.0


def test_eco_solo_puede_ser_lo_dicho_durante_la_frase():
    # «para» está en el texto (…lluvia para la tarde…), pero Jarvis iba por otro lado.
    assert parecido_con_eco("para", HABLADO, progreso=0.4, desde=0.3) <= UMBRAL_DE_ECO
    assert parecido_con_eco("para", HABLADO, progreso=0.75, desde=0.6) == 1.0


# ── decisor ampliado ─────────────────────────────────────────────────────
class Reloj:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


@pytest.fixture
def dec():
    return DecisorDeActivacion(reloj=Reloj())


@pytest.mark.parametrize("frase", ["para", "Espera.", "silencio", "cállate", "stop",
                                   "Jarvis, para"])
def test_interrupcion_parada_corta_sin_orden(dec, frase):
    d = dec.procesar_interrupcion(frase)
    assert d.accion is Accion.INTERRUMPIR and d.texto == ""
    assert dec.estado is Estado.ESPERANDO


def test_interrupcion_solo_jarvis_corta_y_queda_atento(dec):
    d = dec.procesar_interrupcion("Jarvis")
    assert d.accion is Accion.INTERRUMPIR and d.texto == ""
    assert dec.estado is Estado.ATENTO
    # Lo siguiente que diga, ya con Jarvis callado, es la orden.
    assert dec.procesar("mejor dime el clima") == (Accion.ORDEN, "mejor dime el clima")


def test_interrupcion_con_orden_detras(dec):
    d = dec.procesar_interrupcion("Jarvis, mejor dime qué hora es")
    assert d == (Accion.INTERRUMPIR, "mejor dime qué hora es")


def test_interrupcion_ignora_la_charla_y_no_toca_el_estado(dec):
    dec.respuesta_terminada()
    for frase in ("", "qué buena está la película", "pásame la sal para la sopa"):
        assert dec.procesar_interrupcion(frase).accion is Accion.IGNORAR
    assert dec.estado is Estado.CONVERSACION


# ── segmentador en modo interrupción ─────────────────────────────────────
def _alimentar(seg, audio, **kw):
    frases = []
    for i in range(0, len(audio), BLOQUE):
        f = seg.alimentar(audio[i:i + BLOQUE], **kw)
        if f is not None:
            frases.append(f)
    return frases


def test_piso_ignora_el_eco_y_deja_pasar_la_voz_fuerte():
    seg = SegmentadorDeFrases()
    _alimentar(seg, ruido(2))
    eco = voz(3.0, 0.02)
    assert _alimentar(seg, eco, piso=0.05, aprender_ruido=False) == []
    assert not seg.hablando
    frases = _alimentar(seg, np.concatenate([voz(0.8, 0.3), eco]), piso=0.05, breve=True,
                        aprender_ruido=False)
    assert len(frases) == 1
    # El eco cuenta como silencio: cerró ~0,3 s después de la voz, no a los 3 s.
    assert len(frases[0]) / SR < 0.8 + 0.4 + 0.3 + 0.3


def test_el_eco_no_sube_el_suelo_de_ruido():
    seg = SegmentadorDeFrases()
    _alimentar(seg, ruido(3))
    antes = seg.umbral
    _alimentar(seg, voz(4.0, 0.02), piso=1.0, aprender_ruido=False)
    assert seg.umbral == antes


def test_breve_cierra_antes_que_el_modo_normal():
    audio = np.concatenate([ruido(2), voz(1.0), ruido(0.45)])
    assert len(_alimentar(SegmentadorDeFrases(), audio, breve=True)) == 1
    assert _alimentar(SegmentadorDeFrases(), audio) == []


# ── escucha con dobles de audio ──────────────────────────────────────────
class VozFalsa(QObject):
    def __init__(self):
        super().__init__()
        self.micState = "inactive"
        self.speaking = False
        self.texto_hablado = ""
        self.progreso_habla = 0.0
        self.cortes = 0
        self.atenuaciones: list[bool] = []

    def atenuar(self, activo):
        self.atenuaciones.append(activo)

    def stop_speech(self):
        self.cortes += 1
        self.speaking = False


class Banco:
    def __init__(self, **cfg):
        self.voz = VozFalsa()
        self.ocupado = False
        self.texto = "Jarvis, para"
        self.cfgs: list[dict] = []
        self.t = 1000.0
        self.escucha = EscuchaManosLibres(
            self.voz, lambda: self.ocupado, reloj=lambda: self.t,
            cargar_config=lambda: {"seguimiento_s": 6, "interrumpir": True, **cfg},
            abrir_stream=lambda cb, d: None, transcribir=self._stt)
        self.ordenes: list[str] = []
        self.cortes: list[str] = []
        self.atentos: list[int] = []
        self.niveles: list[float] = []
        self.escucha.orden.connect(self.ordenes.append)
        self.escucha.interrupcion.connect(self.cortes.append)
        self.escucha.atento.connect(lambda: self.atentos.append(1))
        self.escucha.nivel.connect(self.niveles.append)

    def _stt(self, audio, cfg):
        self.cfgs.append(cfg)
        return self.texto

    def inyectar(self, audio):
        cb = self.escucha._callback
        for i in range(0, len(audio), BLOQUE):
            bloque = audio[i:i + BLOQUE]
            cb((bloque * 32768).astype(np.int16).reshape(-1, 1), len(bloque), None, None)

    def hablar(self, texto=HABLADO, progreso=0.5):
        self.voz.speaking = True
        self.voz.texto_hablado = texto
        self.voz.progreso_habla = progreso

    def encima(self, seg=0.9, amp=0.3, hasta=None):
        """El usuario habla fuerte ENCIMA del eco de Jarvis, y luego sigue el eco.
        `hasta`: por dónde va la locución cuando acaba esa frase."""
        self.inyectar(np.concatenate([voz(2.0, 0.02), voz(seg, amp)]))
        if hasta is not None:
            self.voz.progreso_habla = hasta
        self.inyectar(voz(1.0, 0.02))

    def procesar(self):
        n = 0
        while not self.escucha._cola.empty():
            self.escucha.procesar_frase(self.escucha._cola.get_nowait())
            n += 1
        return n


@pytest.fixture
def banco(qapp):
    b = Banco()
    b.inyectar(ruido(2))
    yield b
    b.escucha.detener()


def test_el_eco_de_su_voz_no_abre_frase(banco):
    banco.hablar()
    banco.inyectar(voz(6.0, 0.02))
    assert banco.escucha._cola.empty()
    assert banco.cortes == [] and banco.voz.cortes == 0
    assert banco.niveles == []           # el reactor no late con el micro mientras habla


def test_el_umbral_sale_del_eco_medido_por_el_factor(qapp):
    def piso(factor):
        b = Banco(interrumpir_factor=factor)
        assert b.escucha._piso_de_eco() == PISO_DE_ECO_INICIAL      # aún sin medir
        b.hablar()
        b.inyectar(voz(4.0, 0.02))
        return b.escucha._piso_de_eco()
    p2, p4 = piso(2.0), piso(4.0)
    assert 0.02 * 0.5 < p2 < 0.3             # del orden del eco, no del piso inicial
    assert p4 == pytest.approx(2 * p2)


def test_para_mientras_habla_corta_al_instante(banco):
    banco.hablar()
    banco.encima()
    assert not banco.escucha._cola.empty()
    assert banco.procesar() == 1
    assert banco.cortes == [""] and banco.ordenes == []
    assert banco.voz.cortes == 1 and banco.voz.speaking is False   # cortó en el mismo hilo
    assert banco.cfgs[-1]["stt_beam_size"] == 1                     # transcripción rápida


def test_palabra_de_parada_sola_corta(banco):
    banco.hablar()
    for i, palabra in enumerate(("para", "Espera", "silencio", "Cállate", "stop"), start=1):
        banco.voz.speaking = True
        banco.texto = palabra
        banco.encima()
        banco.procesar()
        assert banco.voz.cortes == i, palabra
    assert banco.cortes == [""] * 5 and banco.ordenes == []


def test_jarvis_solo_corta_y_espera_la_orden(banco):
    banco.hablar()
    banco.texto = "Jarvis"
    banco.encima()
    banco.procesar()
    assert banco.cortes == [""] and banco.atentos == []     # calla, sin «te escucho»
    # Ya en silencio, lo siguiente es la orden (sin repetir «Jarvis»).
    banco.t += 1.0
    banco.texto = "mejor dime el clima"
    banco.inyectar(np.concatenate([ruido(1.5), voz(1.2), ruido(1.2)]))
    banco.procesar()
    assert banco.ordenes == ["mejor dime el clima"]


def test_orden_detras_de_jarvis_corta_y_se_entrega(banco):
    banco.hablar()
    banco.texto = "Jarvis, mejor dime el clima"
    banco.encima(1.4)
    banco.procesar()
    assert banco.cortes == ["mejor dime el clima"] and banco.voz.cortes == 1
    assert banco.ordenes == []           # llega por `interrupcion`, no dos veces


def test_el_eco_transcrito_no_corta_y_sube_el_umbral(banco):
    banco.hablar(progreso=0.1)
    banco.texto = "hoy en Bogotá es soleado con dieciocho grados"
    piso_antes = banco.escucha._piso_de_eco()
    banco.encima(1.5, 0.3, hasta=0.5)    # su propia voz, muy alta en el altavoz
    assert banco.procesar() == 1
    assert banco.cortes == [] and banco.ordenes == [] and banco.voz.cortes == 0
    assert banco.voz.speaking is True
    assert banco.escucha._piso_de_eco() > piso_antes        # aprendió el nivel real


def test_el_final_de_su_frase_tampoco_se_vuelve_orden(banco):
    """La cola de su voz cierra frase cuando ya calló, con la ventana de conversación
    abierta: sin el filtro, Jarvis se contestaría a sí mismo."""
    banco.hablar(progreso=0.7)
    banco.escucha.respuesta_terminada()
    banco.inyectar(np.concatenate([voz(2.0, 0.02), voz(1.2, 0.3)]))
    banco.voz.speaking = False
    banco.voz.progreso_habla = 1.0
    banco.t += 1.0
    banco.inyectar(ruido(1.5))
    banco.texto = "Mañana se espera un día nublado"
    assert banco.procesar() == 1
    assert banco.ordenes == [] and banco.cortes == []


def test_charla_de_fondo_mientras_habla_no_corta(banco):
    banco.hablar()
    banco.texto = "pásame la sal que esto está soso"
    banco.encima(1.5)
    assert banco.procesar() == 1
    assert banco.cortes == [] and banco.ordenes == [] and banco.voz.cortes == 0


def test_para_mientras_piensa_cancela(banco):
    banco.ocupado = True                 # chat generando, aún sin voz
    banco.texto = "para"
    banco.inyectar(np.concatenate([ruido(1.0), voz(0.6), ruido(0.6)]))
    assert banco.procesar() == 1
    assert banco.cortes == [""]
    # Pensando, una frase cualquiera no es una orden nueva.
    banco.texto = "qué hora es"
    banco.inyectar(np.concatenate([ruido(1.0), voz(1.0), ruido(0.6)]))
    banco.procesar()
    assert banco.cortes == [""] and banco.ordenes == []


def test_jarvis_para_en_silencio_no_va_al_chat(banco):
    banco.inyectar(np.concatenate([ruido(1.0), voz(1.0), ruido(1.2)]))
    banco.procesar()
    assert banco.cortes == [""] and banco.ordenes == []


def test_orden_normal_en_silencio_sigue_igual(banco):
    banco.texto = "Jarvis, qué hora es"
    banco.inyectar(np.concatenate([ruido(1.0), voz(1.0), ruido(1.2)]))
    banco.procesar()
    assert banco.ordenes == ["qué hora es"] and banco.cortes == []
    assert "stt_beam_size" not in banco.cfgs[-1]


def test_push_to_talk_sigue_pausando_la_escucha(banco):
    banco.hablar()
    banco.voz.micState = "listening"
    banco.encima()
    assert banco.escucha._cola.empty()


def test_sin_la_opcion_no_se_escucha_mientras_habla(qapp):
    b = Banco(interrumpir=False)
    b.inyectar(ruido(2))
    b.hablar()
    b.encima()
    assert b.escucha._cola.empty()


def test_voz_sin_stop_speech_ni_texto_no_revienta(qapp):
    class Minima(QObject):
        micState = "inactive"
        speaking = True

    cortes = []
    esc = EscuchaManosLibres(Minima(), lambda: False, reloj=lambda: 5.0,
                             cargar_config=lambda: {"interrumpir": True},
                             abrir_stream=lambda cb, d: None,
                             transcribir=lambda a, c: "para")
    esc.interrupcion.connect(cortes.append)
    esc.procesar_frase(voz(1.0))
    assert cortes == [""]


# ── runtime ──────────────────────────────────────────────────────────────
class _Vm(QObject):
    stateChanged = Signal(str)

    def __init__(self):
        super().__init__()
        self.state = "speaking"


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
        self.enviados: list[str] = []
        self.busy = False
        self.cancelado = 0
        self.calidades: list = []

    def send(self, t, calidad=None):
        if not self.busy:
            self.enviados.append(t)
            self.calidades.append(calidad)

    def cancel(self):
        self.cancelado += 1


class _Voz(QObject):
    audio = Signal(float, list)
    micStateChanged = Signal(str)
    boca = Signal(float, float)
    transcribed = Signal(str)
    notice = Signal(str)
    listenNotice = Signal(str)

    def __init__(self):
        super().__init__()
        self.hablado: list[str] = []
        self.cortes = 0

    def set_busy_check(self, fn):
        pass

    def speak(self, t):
        self.hablado.append(t)

    def stop_speech(self):
        self.cortes += 1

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
    b, vm, chat, voz_, manos = RobotBridge(), _Vm(), _Chat(), _Voz(), _Manos()
    r = RobotRuntime(b, vm, chat, voz_, alternar_chat=lambda: None, cerrar_chat=lambda: None,
                     voz_activada=lambda: True, manos_libres=manos,
                     orden_de_voz=lambda t: None)
    estados: list[str] = []
    b.estado.connect(estados.append)
    return r, b, vm, chat, voz_, manos, estados


def test_runtime_para_calla_cancela_y_escucha(rt):
    _r, _b, vm, chat, voz_, manos, estados = rt
    manos.interrupcion.emit("")
    assert voz_.cortes == 1 and chat.cancelado == 1
    assert estados[-1] == "listening" and chat.enviados == []
    # Al cortarse, la voz suelta «idle»: el robot sigue escuchando.
    vm.state = "idle"
    vm.stateChanged.emit("idle")
    assert estados[-1] == "listening"
    # Cuando pase algo de verdad, manda el estado real.
    vm.stateChanged.emit("thinking")
    vm.stateChanged.emit("idle")
    assert estados[-1] == "idle"


def test_runtime_la_escucha_tras_el_corte_caduca(rt):
    r, _b, vm, _chat, _voz, manos, estados = rt
    manos.interrupcion.emit("")
    vm.state = "idle"
    r._fin_de_escucha(r._tras_corte)
    assert estados[-1] == "idle"
    vm.stateChanged.emit("idle")
    assert estados[-1] == "idle"


def test_runtime_orden_detras_se_ejecuta(rt):
    _r, _b, _vm, chat, voz_, manos, _e = rt
    manos.interrupcion.emit("mejor dime el clima")
    assert voz_.cortes == 1 and chat.enviados == ["mejor dime el clima"]


def test_runtime_orden_espera_a_que_el_chat_suelte_el_turno(rt):
    _r, _b, _vm, chat, voz_, manos, _e = rt
    chat.busy = True                     # aún generando la respuesta que se corta
    manos.interrupcion.emit("mejor dime el clima")
    assert chat.cancelado == 1 and chat.enviados == []
    chat.assistantEnd.emit("Hoy en Bogotá  ⏹ cancelado", "cancelado", "chat")
    assert voz_.hablado == []            # la respuesta cortada NO se dice
    chat.busy = False
    chat.busyChanged.emit(False)
    assert chat.enviados == ["mejor dime el clima"]
    chat.busyChanged.emit(False)         # no se reenvía
    assert chat.enviados == ["mejor dime el clima"]


def test_runtime_respuesta_normal_se_sigue_hablando(rt):
    _r, _b, _vm, chat, voz_, _m, _e = rt
    chat.assistantEnd.emit("Son las tres.", "120 ms", "chat")
    assert voz_.hablado == ["Son las tres."]


# ── cancelación del streaming ────────────────────────────────────────────
class _Stream:
    """Iterador de tokens que cuenta cuántos se le pidieron y si lo cerraron."""

    def __init__(self, n=50):
        self.n, self.pedidos, self.cerrado = n, 0, False

    def __iter__(self):
        return self

    def __next__(self):
        if self.cerrado or self.pedidos >= self.n:
            raise StopIteration
        self.pedidos += 1
        return f"t{self.pedidos} "

    def close(self):
        self.cerrado = True


def test_cancelar_detiene_los_tokens_y_cierra_el_stream():
    from jarvis_local.ui.hud.chat_service import _TapClient

    stream = _Stream()

    class Inner:
        def chat(self, messages, model=None, stream=False):
            return stream_

    stream_ = stream
    cancelado = threading.Event()
    vistos: list[str] = []
    gen = _TapClient(Inner(), vistos.append, cancelado).chat([], stream=True)
    assert [next(gen), next(gen)] == ["t1 ", "t2 "]
    cancelado.set()
    assert list(gen) == []
    assert vistos == ["t1 ", "t2 "]
    assert stream.cerrado and stream.pedidos <= 3      # no siguió consumiendo al modelo


def test_chat_service_cancel_corta_la_respuesta_en_curso(qapp):
    from jarvis_local.ui.hud.chat_service import ChatService
    from jarvis_local.ui.hud.conversation_model import ConversationModel
    from jarvis_local.ui.hud.viewmodel import ViewModel

    stream = _Stream(n=10_000)
    primero = threading.Event()

    class Cliente:
        def chat(self, messages, model=None, stream=False):
            return stream_

    stream_ = stream

    class JarvisFalso:
        def __init__(self):
            self.client = Cliente()

        def chat(self, text):
            trozos = []
            for tok in self.client.chat([], stream=True):
                trozos.append(tok)
                primero.set()
                time.sleep(0.002)
            return "".join(trozos)

    svc = ChatService(ViewModel(), ConversationModel())
    svc._ensure_jarvis = lambda: setattr(svc, "_jarvis", JarvisFalso())
    tokens: list[str] = []
    finales: list[tuple] = []
    svc.assistantToken.connect(tokens.append)
    svc.assistantEnd.connect(lambda *a: finales.append(a))

    svc.send("cuéntame algo largo")
    assert primero.wait(3.0)
    svc.cancel()
    fin = time.monotonic() + 5
    while svc.busy and time.monotonic() < fin:
        qapp.processEvents()
        time.sleep(0.01)
    qapp.processEvents()

    assert not svc.busy and stream.cerrado
    assert 0 < stream.pedidos < 10_000           # se cortó a medias
    emitidos = len(tokens)
    time.sleep(0.05)
    qapp.processEvents()
    assert len(tokens) == emitidos               # ni un token más tras cancelar
    assert finales and finales[-1][1] == "cancelado"


# ── VoiceService: lo que dice y el corte ─────────────────────────────────
def test_voice_service_corta_y_no_resucita_la_locucion(qapp, monkeypatch):
    """`stop_speech()` corta aunque llegue un `speak()` nuevo justo después (que vuelve a
    limpiar el evento de parada): la locución vieja no puede seguir sonando."""
    import sys
    import types

    from jarvis_local.ui.hud.viewmodel import ViewModel
    from jarvis_local.ui.hud.voice_service import VoiceService
    from jarvis_local.voice import tts

    sonando = threading.Event()

    class CallbackStop(Exception):
        pass

    class Salida:
        def __init__(self, *, samplerate, channels, dtype, blocksize, callback):
            self._cb, self._bs = callback, blocksize

        def __enter__(self):
            self._cb(np.zeros((self._bs, 1), dtype="float32"), self._bs, None, None)
            sonando.set()
            return self

        def __exit__(self, *a):
            return False

    falso = types.SimpleNamespace(OutputStream=Salida, CallbackStop=CallbackStop,
                                  sleep=lambda ms: time.sleep(0.005))
    monkeypatch.setitem(sys.modules, "sounddevice", falso)
    monkeypatch.setattr(tts, "_cache_get", lambda text: b"MP3")
    monkeypatch.setattr(tts, "_cache_put", lambda text, data: None)
    monkeypatch.setattr(tts, "_mp3_bytes_to_numpy",
                        lambda data: (np.zeros(16000 * 30, dtype="float32"), 16000))

    v = VoiceService(ViewModel())
    hilo = threading.Thread(target=v._speak, args=("Una respuesta muy larga.",))
    hilo.start()
    assert sonando.wait(3.0)
    assert v.speaking and v.texto_hablado == "Una respuesta muy larga."
    assert 0.0 < v.progreso_habla < 1.0

    t0 = time.monotonic()
    v.stop_speech()
    v._stop_speech.clear()               # lo que hace un `speak()` inmediato
    hilo.join(3.0)
    assert not hilo.is_alive() and v.speaking is False
    assert time.monotonic() - t0 < 2.0   # 30 s de audio cortados al momento


def test_la_frase_viaja_con_su_contexto_por_la_cola(banco):
    """Sin diccionario por id(): cada elemento de la cola lleva (audio, contexto)."""
    banco.hablar()
    banco.encima()
    item = banco.escucha._cola.get_nowait()
    audio, contexto = item
    assert len(audio) > 0 and contexto.con_eco
    assert not hasattr(banco.escucha, "_contextos")
    banco.escucha.procesar_frase(item)
    assert banco.cfgs[-1]["stt_beam_size"] == 1


def test_la_voz_baja_en_cuanto_el_vad_oye_al_usuario_y_vuelve_si_no_corta(banco):
    banco.hablar()
    banco.texto = "qué calor hace hoy"          # no es «Jarvis» ni una parada: no corta
    banco.encima()
    assert banco.voz.atenuaciones == [True]      # bajó ANTES de transcribir
    banco.procesar()
    assert banco.voz.cortes == 0
    assert banco.voz.atenuaciones[-1] is False   # y volvió a su nivel


def test_si_corta_la_voz_se_calla_y_no_queda_atenuada(banco):
    banco.hablar()
    banco.encima()
    assert banco.voz.atenuaciones == [True]
    banco.procesar()
    assert banco.voz.cortes == 1
    assert banco.voz.atenuaciones[-1] is False


def test_una_frase_resuelta_no_sube_la_voz_si_ya_hay_otra_abierta(banco):
    """Revisión: el `finally` de la frase 1 devolvía el volumen con el usuario ya
    hablando encima de nuevo (frase 2 abierta)."""
    banco.hablar()
    banco.texto = "qué calor hace hoy"          # no corta
    banco.encima()
    primera = banco.escucha._cola.get_nowait()
    banco.inyectar(np.concatenate([voz(2.0, 0.02), voz(0.9, 0.3)]))   # frase 2, aún abierta
    assert banco.escucha._seg.hablando
    banco.escucha.procesar_frase(primera)
    assert banco.voz.atenuaciones[-1] is True     # sigue baja: el usuario habla
    banco.inyectar(voz(1.0, 0.02))                # cierra la frase 2
    banco.procesar()
    assert banco.voz.atenuaciones[-1] is False


def test_una_frase_tirada_por_pausa_no_deja_la_voz_baja(banco):
    banco.hablar()
    banco.inyectar(np.concatenate([voz(2.0, 0.02), voz(0.9, 0.3)]))   # frase abierta
    assert banco.voz.atenuaciones == [True]
    banco.escucha._mic_ocupado_por_pulsar = lambda: True               # 🎤 pulsado: pausa
    banco.inyectar(voz(0.2, 0.02))
    assert banco.voz.atenuaciones[-1] is False


def test_cerrar_el_micro_no_deja_la_voz_baja(banco):
    banco.hablar()
    banco.inyectar(np.concatenate([voz(2.0, 0.02), voz(0.9, 0.3)]))
    assert banco.voz.atenuaciones == [True]
    banco.escucha._stream = types.SimpleNamespace(stop=lambda: None, close=lambda: None)
    banco.escucha._cerrar_stream()
    assert banco.voz.atenuaciones[-1] is False
