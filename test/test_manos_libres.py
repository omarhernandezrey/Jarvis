"""Escucha manos libres: segmentador, decisor y escucha con dobles (sin micro ni Whisper)."""
from __future__ import annotations

import json
import time

import numpy as np
import pytest
from PySide6.QtCore import QObject, Qt, Signal

from jarvis_local.ui.robot.puente import RobotBridge
from jarvis_local.ui.robot.runtime import RobotRuntime
from jarvis_local.voice.manos_libres import (
    BLOQUE,
    SR,
    Accion,
    DecisorDeActivacion,
    EscuchaManosLibres,
    Estado,
    SegmentadorDeFrases,
)

RNG = np.random.default_rng(7)


def ruido(seg: float, amp: float = 0.0005) -> np.ndarray:
    return (RNG.standard_normal(int(seg * SR)) * amp).astype(np.float32)


def voz(seg: float, amp: float = 0.1) -> np.ndarray:
    t = np.arange(int(seg * SR)) / SR
    return (amp * np.sin(2 * np.pi * 220 * t) * (0.6 + 0.4 * np.sin(2 * np.pi * 3 * t))
            ).astype(np.float32)


def alimentar(seg: SegmentadorDeFrases, audio: np.ndarray) -> list[np.ndarray]:
    frases = []
    for i in range(0, len(audio), BLOQUE):
        f = seg.alimentar(audio[i:i + BLOQUE])
        if f is not None:
            frases.append(f)
    return frases


# ── segmentador ──────────────────────────────────────────────────────────
def test_frase_con_pre_roll_y_sin_cortar_el_principio():
    seg = SegmentadorDeFrases()
    frases = alimentar(seg, np.concatenate([ruido(3), voz(1.5), ruido(2)]))
    assert len(frases) == 1
    dur = len(frases[0]) / SR
    assert 1.5 + 0.3 <= dur <= 1.5 + 0.4 + 0.7 + 0.2     # voz + pre-roll + silencio de cierre
    assert float(np.max(np.abs(frases[0][:int(0.3 * SR)]))) < 0.01   # arranca en silencio
    assert float(np.max(np.abs(frases[0][int(0.3 * SR):int(0.6 * SR)]))) > 0.02  # y ya incluye la voz


def test_dos_frases_separadas():
    seg = SegmentadorDeFrases()
    audio = np.concatenate([ruido(2), voz(1.0), ruido(1.5), voz(1.2), ruido(1.5)])
    assert len(alimentar(seg, audio)) == 2


def test_pausa_corta_dentro_de_la_frase_no_la_parte():
    seg = SegmentadorDeFrases()
    audio = np.concatenate([ruido(2), voz(0.8), ruido(0.4), voz(0.8), ruido(1.5)])
    assert len(alimentar(seg, audio)) == 1


def test_ruido_constante_no_dispara():
    seg = SegmentadorDeFrases()
    assert alimentar(seg, ruido(20, amp=0.01)) == []
    assert not seg.hablando


def test_ruido_alto_pero_estable_no_dispara_tras_adaptarse():
    seg = SegmentadorDeFrases()
    assert alimentar(seg, ruido(10, amp=0.02)) == []


def test_golpe_corto_se_descarta():
    seg = SegmentadorDeFrases()
    audio = np.concatenate([ruido(2), voz(0.2, 0.3), ruido(2)])
    assert alimentar(seg, audio) == []


def test_tope_de_duracion_corta_la_frase():
    seg = SegmentadorDeFrases(tope_s=5.0)
    frases = alimentar(seg, np.concatenate([ruido(2), voz(7.0)]))
    assert len(frases) == 1
    assert len(frases[0]) / SR <= 5.0 + 0.1


def test_reiniciar_descarta_frase_a_medias():
    seg = SegmentadorDeFrases()
    alimentar(seg, np.concatenate([ruido(2), voz(1.0)]))
    assert seg.hablando
    seg.reiniciar()
    assert not seg.hablando
    assert alimentar(seg, ruido(2)) == []


# ── decisor ──────────────────────────────────────────────────────────────
class Reloj:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


@pytest.fixture
def dec():
    r = Reloj()
    return DecisorDeActivacion(atento_s=8, seguimiento_s=6, reloj=r), r


def test_esperando_ignora_lo_que_no_lleva_jarvis(dec):
    d, _ = dec
    assert d.procesar("qué hora es").accion is Accion.IGNORAR
    assert d.estado is Estado.ESPERANDO


def test_esperando_con_comando_emite_orden(dec):
    d, _ = dec
    r = d.procesar("Jarvis, ¿qué hora es?")
    assert r.accion is Accion.ORDEN and "hora" in r.texto
    assert d.estado is Estado.ESPERANDO


def test_solo_jarvis_pasa_a_atento_y_la_siguiente_frase_es_la_orden(dec):
    d, r = dec
    assert d.procesar("Jarvis.").accion is Accion.ATENTO
    assert d.estado is Estado.ATENTO
    r.t += 5
    out = d.procesar("abre la calculadora")
    assert out == (Accion.ORDEN, "abre la calculadora")
    assert d.estado is Estado.ESPERANDO


def test_atento_caduca(dec):
    d, r = dec
    d.procesar("Jarvis")
    r.t += 9
    assert d.procesar("abre la calculadora").accion is Accion.IGNORAR


def test_atento_con_otro_jarvis_no_repite_te_escucho(dec):
    d, _ = dec
    d.procesar("Jarvis")
    assert d.procesar("Jarvis").accion is Accion.IGNORAR
    assert d.estado is Estado.ATENTO


def test_conversacion_permite_seguir_sin_jarvis_y_caduca(dec):
    d, r = dec
    d.respuesta_terminada()
    assert d.estado is Estado.CONVERSACION
    r.t += 3
    assert d.procesar("y mañana?").accion is Accion.ORDEN
    d.respuesta_terminada()
    r.t += 7
    assert d.procesar("y mañana?").accion is Accion.IGNORAR


def test_conversacion_con_jarvis_y_comando_usa_el_comando(dec):
    d, _ = dec
    d.respuesta_terminada()
    assert d.procesar("Jarvis, sube el volumen") == (Accion.ORDEN, "sube el volumen") \
        or d.estado is Estado.ESPERANDO


def test_reiniciar_ventana_cuenta_desde_que_calla(dec):
    d, r = dec
    d.respuesta_terminada()
    r.t += 5
    d.reiniciar_ventana()
    r.t += 5
    assert d.procesar("gracias").accion is Accion.ORDEN


def test_seguimiento_cero_desactiva_la_conversacion():
    d = DecisorDeActivacion(seguimiento_s=0, reloj=Reloj())
    d.respuesta_terminada()
    assert d.estado is Estado.ESPERANDO


# ── escucha con stream y STT falsos ──────────────────────────────────────
class VozFalsa(QObject):
    def __init__(self):
        super().__init__()
        self.micState = "inactive"
        self.speaking = False


class StreamFalso:
    def __init__(self, cb):
        self.cb = cb
        self.cerrado = False

    def start(self):
        pass

    def stop(self):
        pass

    def close(self):
        self.cerrado = True


class Banco:
    """Escucha con micro/Whisper falsos: se le inyecta audio a mano."""

    def __init__(self, texto="Jarvis, qué hora es"):
        self.voz = VozFalsa()
        self.ocupado = False
        self.texto = texto
        self.streams: list[StreamFalso] = []
        self.transcritos = 0
        self.t = 1000.0
        self.escucha = EscuchaManosLibres(
            self.voz, lambda: self.ocupado, reloj=lambda: self.t,
            cargar_config=lambda: {"seguimiento_s": 6},
            abrir_stream=self._abrir, transcribir=self._stt)
        self.ordenes: list[str] = []
        self.atentos = 0
        self.escucha.orden.connect(self.ordenes.append)
        self.escucha.atento.connect(lambda: setattr(self, "atentos", self.atentos + 1))

    def _abrir(self, cb, dispositivo):
        s = StreamFalso(cb)
        self.streams.append(s)
        return s

    def _stt(self, audio, cfg):
        self.transcritos += 1
        return self.texto

    def inyectar(self, audio):
        """Pasa audio por el callback como lo haría PortAudio (int16)."""
        cb = self.escucha._callback
        for i in range(0, len(audio), BLOQUE):
            bloque = audio[i:i + BLOQUE]
            cb((bloque * 32768).astype(np.int16).reshape(-1, 1), len(bloque), None, None)

    def frase(self):
        self.inyectar(np.concatenate([ruido(2), voz(1.2), ruido(1.2)]))

    def esperar(self, cond, t=3.0):
        fin = time.monotonic() + t
        while time.monotonic() < fin:
            if cond():
                return True
            time.sleep(0.02)
        return cond()


@pytest.fixture
def banco(qapp):
    b = Banco()
    yield b
    b.escucha.detener()


def _procesar_directo(b: Banco):
    """Vacía la cola de frases en el hilo de la prueba (determinista, sin hilos)."""
    while not b.escucha._cola.empty():
        b.escucha.procesar_frase(b.escucha._cola.get_nowait())


def test_frase_con_jarvis_emite_orden(banco):
    banco.frase()
    _procesar_directo(banco)
    assert banco.ordenes == ["qué hora es"]


def test_solo_jarvis_emite_atento(banco):
    banco.texto = "Jarvis"
    banco.frase()
    _procesar_directo(banco)
    assert banco.atentos == 1 and banco.ordenes == []


def test_no_procesa_audio_mientras_jarvis_habla(banco):
    banco.voz.speaking = True
    banco.frase()
    assert banco.escucha._cola.empty()
    banco.voz.speaking = False
    banco.frase()
    assert banco.escucha._cola.empty()  # aún dentro de la gracia de 0,5 s tras callar
    banco.t += 1.0
    banco.frase()
    assert not banco.escucha._cola.empty()


def test_no_procesa_con_push_to_talk_ni_chat_ocupado(banco):
    banco.voz.micState = "listening"
    banco.frase()
    banco.voz.micState = "inactive"
    banco.ocupado = True
    banco.frase()
    assert banco.escucha._cola.empty()


def test_frase_transcrita_con_chat_ocupado_se_descarta(banco):
    banco.frase()
    banco.ocupado = True
    _procesar_directo(banco)
    assert banco.ordenes == []


def test_supervisor_abre_cierra_stream_con_push_to_talk(banco):
    banco.escucha.iniciar()
    assert banco.esperar(lambda: len(banco.streams) == 1)
    banco.voz.micState = "listening"
    assert banco.esperar(lambda: banco.streams[0].cerrado)
    banco.voz.micState = "inactive"
    assert banco.esperar(lambda: len(banco.streams) == 2)


def test_error_de_micro_avisa_una_vez_y_no_revienta(qapp):
    avisos = []

    def malo(cb, d):
        raise OSError("sin micro")
    esc = EscuchaManosLibres(VozFalsa(), lambda: False, cargar_config=lambda: {},
                             abrir_stream=malo, transcribir=lambda a, c: "")
    esc.aviso.connect(avisos.append)
    assert esc._abrir() is False
    assert esc._abrir() is False
    assert len(avisos) == 1 and "micrófono" in avisos[0]


def test_stt_roto_avisa_y_sigue_vivo(banco):
    avisos = []
    banco.escucha.aviso.connect(avisos.append, Qt.ConnectionType.DirectConnection)

    def roto(a, c):
        raise RuntimeError("whisper caído")
    banco.escucha._transcribir = roto
    banco.escucha.iniciar()
    banco.frase()
    assert banco.esperar(lambda: bool(avisos))
    assert banco.escucha.activa


# ── runtime ──────────────────────────────────────────────────────────────
class _Vm(QObject):
    stateChanged = Signal(str)


class _Chat(QObject):
    userTurn = Signal(str)
    assistantToken = Signal(str)
    assistantEnd = Signal(str, str, str)
    cerebroChanged = Signal(str)
    toolStarted = Signal(str)
    errorTurn = Signal(str)

    def __init__(self):
        super().__init__()
        self.enviados: list[str] = []
        self.busy = False
        self.cancelado = False

    def send(self, t, calidad=None):
        self.calidades = [*getattr(self, "calidades", []), calidad]
        self.enviados.append(t)

    def cancel(self):
        self.cancelado = True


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

    def set_busy_check(self, fn):
        pass

    def speak(self, t):
        self.hablado.append(t)

    def shutdown(self):
        pass


class _Manos(QObject):
    orden = Signal(str)
    atento = Signal()
    nivel = Signal(float)
    aviso = Signal(str)

    def __init__(self):
        super().__init__()
        self.llamadas: list[str] = []

    def iniciar(self):
        self.llamadas.append("iniciar")

    def detener(self):
        self.llamadas.append("detener")

    def respuesta_terminada(self):
        self.llamadas.append("respuesta")


@pytest.fixture
def rt(qapp):
    b, chat, voz, manos = RobotBridge(), _Chat(), _Voz(), _Manos()
    r = RobotRuntime(b, _Vm(), chat, voz, alternar_chat=lambda: None, cerrar_chat=lambda: None,
                     voz_activada=lambda: True, manos_libres=manos)
    return r, b, chat, voz, manos


def test_runtime_orden_por_voz_llega_al_chat(rt):
    _r, _b, chat, _v, manos = rt
    manos.orden.emit("qué hora es")
    assert chat.enviados == ["qué hora es"]
    # sin anotación de confianza: voz sin medida, no dudosa (no se inventa)
    assert chat.calidades[-1].origen == "voz" and not chat.calidades[-1].dudosa


def test_runtime_atento_habla_y_pone_el_robot_a_escuchar(rt):
    _r, b, _c, voz, manos = rt
    estados = []
    b.estado.connect(estados.append)
    manos.atento.emit()
    assert voz.hablado == ["Te escucho."] and estados[-1] == "listening"


def test_runtime_fin_de_respuesta_abre_ventana_y_cerrar_detiene(rt):
    r, _b, chat, voz, manos = rt
    chat.assistantEnd.emit("Son las tres.", "", "chat")
    assert voz.hablado == ["Son las tres."] and "respuesta" in manos.llamadas
    r.cerrar()
    assert manos.llamadas[-1] == "detener"


def test_runtime_aviso_y_nivel_llegan_al_robot(rt):
    _r, b, _c, _v, manos = rt
    msgs, niveles = [], []
    b.mensaje.connect(lambda rol, t: msgs.append((rol, t)))
    b.nivel.connect(niveles.append)
    manos.aviso.emit("sin micro")
    manos.nivel.emit(0.5)
    assert ("aviso", "sin micro") in msgs and niveles == [0.5]


def test_runtime_sin_manos_libres_sigue_funcionando(qapp):
    chat = _Chat()
    r = RobotRuntime(RobotBridge(), _Vm(), chat, _Voz(), alternar_chat=lambda: None,
                     cerrar_chat=lambda: None, voz_activada=lambda: True)
    r.iniciar_manos_libres()
    chat.assistantEnd.emit("hola", "", "chat")
    r.cerrar()
    assert chat.cancelado


def test_crear_runtime_respeta_escucha_continua(qapp, monkeypatch):
    import jarvis_local.voice.stt as stt
    from jarvis_local.ui.robot import runtime as rtmod
    creados = []

    class Falsa(_Manos):
        def __init__(self, voice, ocupado, parent=None):
            super().__init__()
            creados.append(self)
    monkeypatch.setattr("jarvis_local.voice.manos_libres.EscuchaManosLibres", Falsa)
    monkeypatch.setattr(stt, "precargar_modelo", lambda: True)
    monkeypatch.setattr("jarvis_local.ui.hud.voice_service.VoiceService", lambda vm, parent=None: _Voz())
    monkeypatch.setattr("jarvis_local.ui.hud.chat_service.ChatService", lambda *a, **k: _Chat())
    monkeypatch.setattr("jarvis_local.ui.hud.viewmodel.ViewModel", lambda parent=None: _Vm())
    monkeypatch.setattr("jarvis_local.ui.hud.conversation_model.ConversationModel", lambda p=None: None)
    monkeypatch.setattr(rtmod.RobotRuntime, "instalar_recordatorios", lambda self: None)

    class Ventana(QObject):
        def __init__(self):
            super().__init__()
            self.bridge = RobotBridge()

        def alternar_chat(self):
            pass

        def cerrar_chat(self):
            pass

    for valor, esperados in ((True, 1), (False, 0)):
        creados.clear()
        monkeypatch.setattr(stt, "load_voice_config", lambda v=valor: {"escucha_continua": v})
        r = rtmod.crear_runtime(Ventana())
        assert len(creados) == esperados
        assert (r.manos_libres is not None) is bool(valor)
        if valor:
            assert creados[0].llamadas == ["iniciar"]


# ── PLAN_CEREBRO D2/D5: la orden lleva su confianza y deja traza ────────


def test_la_orden_anota_su_confianza_y_queda_en_voz_jsonl(qapp, tmp_path, monkeypatch):
    from jarvis_local.intent import entrada
    from jarvis_local.voice import escucha as escucha_mod

    registro = tmp_path / "voz.jsonl"
    monkeypatch.setattr(escucha_mod, "ruta_registro", lambda: registro)
    entrada._pendientes.clear()
    b = Banco()
    b.escucha._confianza = lambda: -0.7          # entre «dudosa» y «adivinó»
    try:
        b.frase()
        _procesar_directo(b)
    finally:
        b.escucha.detener()
    assert b.ordenes == ["qué hora es"]
    cal = entrada.tomar_calidad_voz("qué hora es")
    assert cal.confianza == -0.7 and cal.dudosa
    linea = json.loads(registro.read_text(encoding="utf-8").splitlines()[-1])
    assert linea["origen"] == "manos_libres" and linea["accion"] == "orden"
    assert linea["confianza"] == -0.7 and linea["texto"] == "Jarvis, qué hora es"
