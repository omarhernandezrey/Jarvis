"""Robot flotante: paseo, geometría de la tablet, peticiones de la escena y cableado con
Jarvis (chat, voz, estados, recordatorios) con dobles de los servicios."""
from __future__ import annotations

import math
import random

import pytest
from PySide6.QtCore import QObject, Signal

from jarvis_local.ui.robot.paseo import DESCANSO_S, DESCANSO_TRAS_ARRASTRE_S, Paseo, Rect
from jarvis_local.ui.robot.puente import MAX_TEXTO, RobotBridge
from jarvis_local.ui.robot.runtime import RobotRuntime, estado_robot
from jarvis_local.ui.robot.vision import VisionDesactivada, VisionNoDisponible, obtener_vision

AREA = Rect(0, 0, 1920, 1080)
TAM = (240, 320)


def _capturar(senal):
    vistos: list = []
    senal.connect(lambda *a: vistos.append(a))
    return vistos


# ── paseo ────────────────────────────────────────────────────────────────
def _volar(paseo: Paseo, segundos: float, *, bloqueado=False, dt=1 / 30):
    pasos = []
    for _ in range(int(segundos / dt)):
        pasos.append(paseo.paso(dt, bloqueado=bloqueado))
    return pasos


def test_paseo_descansa_y_luego_vuela_dentro_del_area():
    p = Paseo(AREA, TAM, (1600, 700), rng=random.Random(1))
    assert p.paso(1.0, bloqueado=False).vx == 0.0      # empieza descansando
    pasos = _volar(p, DESCANSO_S[1] + 30)
    movidos = [s for s in pasos if s.vx or s.vy]
    assert movidos, "tras el descanso tiene que volar"
    for s in pasos:
        assert 0 <= s.x <= 1920 - 240 and 0 <= s.y <= 1080 - 320
        assert math.hypot(s.vx, s.vy) <= 1.0 + 1e-9
    # Arranca y frena suave: nunca salta de 0 a máxima velocidad en un paso.
    rapideces = [math.hypot(s.vx, s.vy) for s in pasos]
    assert max(abs(a - b) for a, b in zip(rapideces, rapideces[1:], strict=False)) < 0.25


def test_paseo_bloqueado_no_se_mueve():
    p = Paseo(AREA, TAM, (100, 100), rng=random.Random(2))
    pasos = _volar(p, DESCANSO_S[1] + 20, bloqueado=True)
    assert {(s.x, s.y) for s in pasos} == {(100, 100)}
    assert not p.volando


def test_paseo_tras_arrastre_respeta_el_sitio_y_descansa_mas():
    p = Paseo(AREA, TAM, (100, 100), rng=random.Random(3))
    _volar(p, DESCANSO_S[1] + 2)              # ya en vuelo
    p.reubicar(900, 500)
    pasos = _volar(p, DESCANSO_TRAS_ARRASTRE_S - 1)
    assert {(s.x, s.y) for s in pasos} == {(900, 500)}


def test_paseo_sin_sitio_no_vuela_y_dt_raro_no_rompe():
    p = Paseo(Rect(0, 0, 240, 320), TAM, (0, 0), rng=random.Random(4))
    for dt in (math.nan, -5.0, 1e9):
        assert p.paso(dt, bloqueado=False).vx == 0.0
    ultimo = _volar(p, DESCANSO_S[1] + 5)[-1]
    assert (ultimo.x, ultimo.y) == (0, 0)


def test_paseo_cambiar_area_lo_mete_dentro():
    p = Paseo(AREA, TAM, (1800, 1000), rng=random.Random(5))
    p.cambiar_area(Rect(0, 0, 1366, 768), TAM)
    assert p.posicion == (1366 - 240, 768 - 320)


# ── ventana: geometría y máscara (sin abrir QtWebEngine) ──────────────────
def test_geometria_ventana_mantiene_centro_y_suelo():
    from jarvis_local.ui.robot.ventana import geometria_ventana
    g = geometria_ventana(Rect(1000, 600, 240, 320), AREA, (380, 640))
    assert g == Rect(1000 + 120 - 190, 600 + 320 - 640, 380, 640)
    # Pegado a la esquina: se mete en pantalla en vez de salirse.
    g = geometria_ventana(Rect(1680, 760, 240, 320), AREA, (380, 640))
    assert g.x + g.ancho <= 1920 and g.y >= 0
    assert geometria_ventana(g, AREA, (240, 320)).ancho == 240


def test_region_robot_cubre_todo_el_rectangulo(qapp):
    from PySide6.QtCore import QPoint

    from jarvis_local.ui.robot.ventana import region_robot
    r = region_robot(240, 320)
    assert r.contains(QPoint(120, 160))
    # Sin elipse: las esquinas (donde salen manos y tablet) no se recortan.
    assert r.contains(QPoint(2, 2))
    assert r.contains(QPoint(238, 318))


# ── puente: peticiones de la escena ───────────────────────────────────────
def test_puente_valida_lo_que_envia_la_escena(qapp):
    b = RobotBridge()
    textos = _capturar(b.textoEnviado)
    b.enviar("   ")
    b.enviar(None)           # JS puede mandar cualquier cosa
    b.enviar("  hola\x00  ")
    b.enviar("x" * (MAX_TEXTO + 10))
    assert textos[0] == ("hola",)
    assert len(textos[1][0]) == MAX_TEXTO and len(textos) == 2

    pedidos = {n: _capturar(getattr(b, n)) for n in
               ("clicPedido", "arrastrePedido", "microfonoPedido", "cierrePedido")}
    b.clic()
    b.arrastrar()
    b.alternarMicrofono()
    b.cerrarChat()
    assert all(len(v) == 1 for v in pedidos.values())


def test_puente_vuelo_y_mensajes(qapp):
    b = RobotBridge()
    vuelos, mensajes = _capturar(b.vuelo), _capturar(b.mensaje)
    b.poner_vuelo(0.5, -3)
    b.poner_vuelo(0.5, -3)         # repetido: no se reenvía
    b.poner_vuelo(math.nan, 0)
    b.poner_vuelo("x", 0)
    b.poner_vuelo(0, 0)
    assert vuelos == [(0.5, -1.0), (0.0, 0.0)]
    b.poner_mensaje("jarvis", "hola")
    b.poner_mensaje("sistema", "no")
    b.poner_mensaje("aviso", "")
    assert mensajes == [("jarvis", "hola")]


# ── runtime con dobles ────────────────────────────────────────────────────
class _Vm(QObject):
    stateChanged = Signal(str)


class _Chat(QObject):
    userTurn = Signal(str)
    assistantToken = Signal(str)
    assistantEnd = Signal(str, str, str)
    errorTurn = Signal(str)
    cerebroChanged = Signal(str)
    toolStarted = Signal(str)
    toolFinished = Signal(str, bool, object, bool)

    def __init__(self):
        super().__init__()
        self.enviados: list[str] = []
        self.busy = False
        self.cancelado = False

    def send(self, texto, calidad=None):
        self.calidades = [*getattr(self, "calidades", []), calidad]
        self.enviados.append(texto)
        self.userTurn.emit(texto)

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
        self.micState = "inactive"
        self.llamadas: list = []
        self.ocupado = None

    def set_busy_check(self, fn):
        self.ocupado = fn

    def start_recording(self):
        self.llamadas.append("start")

    def stop_recording(self):
        self.llamadas.append("stop")

    def stop_speech(self):
        self.llamadas.append("callar")

    def speak(self, texto):
        self.llamadas.append(("hablar", texto))

    def shutdown(self):
        self.llamadas.append("shutdown")


@pytest.fixture
def montaje(qapp):
    b, vm, chat, voz = RobotBridge(), _Vm(), _Chat(), _Voz()
    ventana = {"alternar": 0, "cerrar": 0}
    voz_activa = {"si": True}
    rt = RobotRuntime(b, vm, chat, voz,
                      alternar_chat=lambda: ventana.__setitem__("alternar", ventana["alternar"] + 1),
                      cerrar_chat=lambda: ventana.__setitem__("cerrar", ventana["cerrar"] + 1),
                      voz_activada=lambda: voz_activa["si"])
    return rt, b, vm, chat, voz, ventana, voz_activa


def test_estado_robot_reduce_a_los_cuatro_que_actua():
    # F2: ejecutar una herramienta ya no se disfraza de «pensando»: el robot actúa `working`.
    assert estado_robot("executing") == "working"
    assert estado_robot("offline") == "idle"
    assert estado_robot("raro") == "idle"
    assert estado_robot("speaking") == "speaking"


def test_runtime_estados_y_nivel_llegan_al_robot(montaje):
    _rt, b, vm, _chat, voz, _v, _va = montaje
    estados, niveles = _capturar(b.estado), _capturar(b.nivel)
    vm.stateChanged.emit("executing")
    vm.stateChanged.emit("speaking")
    voz.audio.emit(0.7, [])
    # F2: `executing` del VM llega al robot como `working` (antes se disfrazaba de thinking).
    assert estados == [("working",), ("speaking",)]
    assert niveles == [(pytest.approx(0.7),)]


def test_runtime_texto_y_voz_van_al_chat(montaje):
    _rt, b, _vm, chat, voz, _v, _va = montaje
    mensajes = _capturar(b.mensaje)
    from jarvis_local.intent.entrada import anotar_voz
    b.enviar(" qué hora es ")
    anotar_voz("abre firefox", -0.8)          # lo que hace VoiceService (D2)
    voz.transcribed.emit("abre firefox")
    assert chat.enviados == ["qué hora es", "abre firefox"]
    # lo tecleado va sin calidad; lo dictado lleva su confianza y es dudosa
    assert chat.calidades[0] is None
    assert chat.calidades[1].origen == "voz" and chat.calidades[1].confianza == -0.8
    assert chat.calidades[1].dudosa
    assert mensajes == [("usuario", "qué hora es"), ("usuario", "abre firefox")]
    chat.busy = True
    assert voz.ocupado() is True


def test_runtime_respuesta_se_muestra_y_se_habla_solo_si_es_chat(montaje):
    _rt, b, _vm, chat, voz, _v, voz_activa = montaje
    tokens, fines = _capturar(b.token), _capturar(b.finRespuesta)
    chat.assistantToken.emit("Ho")
    chat.assistantEnd.emit("Hola", "", "chat")
    chat.assistantEnd.emit("salida cruda", "", "tool")
    voz_activa["si"] = False
    chat.assistantEnd.emit("Sin voz", "", "chat")
    assert tokens == [("Ho",)]
    assert fines == [("Hola",), ("salida cruda",), ("Sin voz",)]
    assert [x for x in voz.llamadas if isinstance(x, tuple)] == [("hablar", "Hola")]


def test_runtime_errores_y_avisos_llegan_a_la_tablet(montaje):
    _rt, b, _vm, chat, voz, _v, _va = montaje
    mensajes = _capturar(b.mensaje)
    chat.errorTurn.emit("Ollama no responde")
    voz.notice.emit("STT roto")
    voz.listenNotice.emit("No te oí")
    assert mensajes == [("error", "Ollama no responde"), ("error", "STT roto"), ("aviso", "No te oí")]


def test_runtime_microfono_alterna(montaje):
    rt, b, _vm, _chat, voz, _v, _va = montaje
    estados_mic = _capturar(b.microfono)
    b.alternarMicrofono()
    assert voz.llamadas == ["callar", "start"]
    voz.micState = "listening"
    voz.micStateChanged.emit("listening")
    rt.alternar_microfono()
    assert voz.llamadas[-1] == "stop"
    voz.micState = "transcribing"
    n = len(voz.llamadas)
    rt.alternar_microfono()
    assert len(voz.llamadas) == n            # transcribiendo: no se toca
    assert estados_mic == [("listening",)]


def test_runtime_clic_y_cierre_mueven_la_tablet(montaje):
    _rt, b, _vm, _chat, _voz, ventana, _va = montaje
    b.clic()
    b.cerrarChat()
    assert ventana == {"alternar": 1, "cerrar": 1}


def test_runtime_recordatorio_avisa_y_habla(montaje, monkeypatch):
    rt, b, _vm, _chat, voz, _v, _va = montaje
    from jarvis_local.tools import reminders
    monkeypatch.setattr(reminders, "_notify_hook", None)
    mensajes = _capturar(b.mensaje)
    rt.instalar_recordatorios()
    reminders._notify_hook("Reunión a las 5")  # noqa: SLF001
    assert mensajes == [("aviso", "Reunión a las 5")]
    assert ("hablar", "Reunión a las 5") in voz.llamadas


def test_runtime_cerrar_suelta_chat_y_voz(montaje):
    rt, _b, _vm, chat, voz, _v, _va = montaje
    rt.cerrar()
    assert chat.cancelado and "shutdown" in voz.llamadas


def test_vision_sin_key_esta_desactivada_con_error_accionable(montaje, monkeypatch):
    from jarvis_local.llm_client.claude import ClaudeClient
    monkeypatch.setattr(ClaudeClient, "desde_config", classmethod(lambda cls: None))
    monkeypatch.setattr("jarvis_local.llm_client.claude.leer_api_key", lambda: "")
    assert isinstance(obtener_vision(), VisionDesactivada)
    with pytest.raises(VisionNoDisponible, match="anthropic.api_key"):
        VisionDesactivada().describir("¿qué hay en pantalla?")


def test_runtime_cerebro_llega_a_la_tablet_y_se_valida(montaje):
    _rt, b, _vm, chat, _voz, _v, _va = montaje
    nombres = _capturar(b.cerebro)
    chat.cerebroChanged.emit("nube")
    chat.cerebroChanged.emit("local")
    chat.cerebroChanged.emit("otro")      # fuera de contrato: no llega
    assert nombres == [("nube",), ("local",)]


# ── F3: el resultado de la herramienta llega al cuerpo ───────────────────
def test_puente_resultado_solo_acepta_los_tres_validos():
    b = RobotBridge()
    vistos = _capturar(b.resultado)
    assert [b.poner_resultado(d) for d in ("verificado", "fallo", "incierto")] == [True] * 3
    for malo in ("hecho", "Fallo", "", "ok", None, 3, ["fallo"]):
        assert b.poner_resultado(malo) is False
    assert vistos == [("verificado",), ("fallo",), ("incierto",)]


@pytest.mark.parametrize(("ok", "verificado", "comprobado", "esperado"), [
    (True, True, True, "verificado"),
    (False, None, False, "fallo"),
    (True, False, True, "fallo"),
    (True, None, True, "incierto"),
    (True, None, False, None),          # `hecho`: una lectura lograda no se celebra
])
def test_runtime_conecta_tool_finished_con_el_resultado(montaje, ok, verificado, comprobado, esperado):
    _rt, b, _vm, chat, _voz, _v, _va = montaje
    vistos = _capturar(b.resultado)
    chat.toolFinished.emit("crear_nota", ok, verificado, comprobado)
    assert vistos == ([] if esperado is None else [(esperado,)])


def test_runtime_alert_es_fallo_y_el_estado_sigue_en_reposo(montaje):
    _rt, b, vm, _chat, _voz, _v, _va = montaje
    resultados, estados = _capturar(b.resultado), _capturar(b.estado)
    vm.stateChanged.emit("executing")
    vm.stateChanged.emit("alert")
    assert resultados == [("fallo",)]
    assert estados == [("working",), ("idle",)]
    vm.stateChanged.emit("idle")
    assert resultados == [("fallo",)]


# ── P5: un turno resuelto sin chat no deja el VM (ni el robot) en «pensando» ──
@pytest.fixture
def montaje_vm_real(qapp):
    """Como `montaje`, pero con el ViewModel real (`state` / `set_state`) y una orden de voz
    que se atiende sin el modelo."""
    from jarvis_local.ui.hud.viewmodel import ViewModel
    b, vm, chat, voz = RobotBridge(), ViewModel(), _Chat(), _Voz()
    voz_activa = {"si": False}
    rt = RobotRuntime(b, vm, chat, voz, alternar_chat=lambda: None, cerrar_chat=lambda: None,
                      voz_activada=lambda: voz_activa["si"],
                      orden_de_voz=lambda t: "Hecho." if "voces" in t else None)
    return rt, b, vm, chat, voz, voz_activa


def test_orden_de_voz_dictada_sin_modelo_devuelve_idle_con_tts_apagado(montaje_vm_real):
    """VoiceService deja el VM en `thinking` al soltar el micrófono y, con texto, no lo suelta
    porque «el chat es dueño del estado». Si la orden se atiende sin chat, nadie lo soltaba."""
    _rt, b, vm, chat, voz, _va = montaje_vm_real
    estados = _capturar(b.estado)
    vm.set_state("thinking")                      # lo que hace VoiceService.stop_recording
    voz.transcribed.emit("qué voces tienes")
    assert chat.enviados == []                    # no pasó por el chat
    assert vm.state == "idle"
    assert estados[-1] == ("idle",)
    assert voz.llamadas == []                     # TTS apagado: no se habló


def test_orden_de_voz_con_tts_pide_la_locucion_antes_de_soltar_el_estado(montaje_vm_real):
    _rt, _b, vm, _chat, voz, voz_activa = montaje_vm_real
    voz_activa["si"] = True
    vm.set_state("thinking")
    voz.transcribed.emit("qué voces tienes")
    assert ("hablar", "Hecho.") in voz.llamadas
    assert vm.state == "idle"


def test_orden_sin_chat_no_pisa_un_turno_de_chat_vivo(montaje_vm_real):
    _rt, _b, vm, chat, voz, _va = montaje_vm_real
    vm.set_state("thinking")
    chat.busy = True                              # otro turno sigue: él cerrará el estado
    voz.transcribed.emit("qué voces tienes")
    assert vm.state == "thinking"


def test_orden_tecleada_mientras_el_stt_transcribe_no_suelta_el_estado(montaje_vm_real):
    _rt, b, vm, _chat, voz, _va = montaje_vm_real
    vm.set_state("thinking")
    voz.micState = "transcribing"                 # aún no ha llegado el texto dictado
    b.enviar("qué voces tienes")                  # tecleado
    assert vm.state == "thinking"


# ── P8: la mirada al observar la pantalla sale de la posición real de la ventana ──
def test_direccion_al_escritorio_desde_la_esquina_inferior_derecha_es_arriba_izquierda():
    from jarvis_local.ui.robot.puente import direccion_al_escritorio
    # Ventana en la esquina de un monitor 1920x1080: lo que antes era la constante (-0.85, -0.35).
    x, y = direccion_al_escritorio((1650, 880), (0, 0, 1920, 1080))
    assert x < -0.8 and -0.5 < y < -0.3
    assert math.hypot(x, y) == pytest.approx(0.95)


def test_direccion_al_escritorio_cambia_con_la_posicion_y_la_pantalla():
    from jarvis_local.ui.robot.puente import direccion_al_escritorio
    pantalla = (0, 0, 1920, 1080)
    x, y = direccion_al_escritorio((200, 150), pantalla)          # arriba a la izquierda
    assert x > 0.5 and y > 0.3                                    # el escritorio queda a la derecha y abajo
    x, y = direccion_al_escritorio((960, 900), pantalla)          # abajo en el centro: mira hacia arriba
    assert abs(x) < 1e-9 and y == pytest.approx(-0.95)
    # Segundo monitor a la derecha: el centro que cuenta es el de SU pantalla, no el del primero.
    x2, _ = direccion_al_escritorio((3700, 880), (1920, 0, 1920, 1080))
    assert x2 < -0.8
    # Ya en el centro no hay «hacia dónde»: de frente.
    assert direccion_al_escritorio((960, 540), pantalla) == (0.0, 0.0)
    assert direccion_al_escritorio((math.nan, 0), pantalla) == (0.0, 0.0)


def test_puente_mirada_escritorio_valida_deduplica_y_se_reenvia_al_conectar():
    b = RobotBridge()
    vistas = _capturar(b.miradaEscritorio)
    assert b.poner_mirada_escritorio(-0.85, -0.42) is True
    assert b.poner_mirada_escritorio(-0.85, -0.42) is False           # igual: no se repite
    assert b.poner_mirada_escritorio(7, -7) is True                   # se acota a -1..1
    for malo in ((math.nan, 0), (0, math.inf), ("x", 0), (None, 0), (True, 0)):
        assert b.poner_mirada_escritorio(*malo) is False
    assert vistas == [(-0.85, -0.42), (1.0, -1.0)]
    b.listo()                                                         # escena recién cargada
    assert vistas[-1] == (1.0, -1.0)


def test_ventana_calcula_la_mirada_con_su_posicion_y_su_pantalla():
    """`RobotWindow._actualizar_mirada_escritorio` usa el centro de la ventana y la zona útil
    de SU pantalla (sin abrir QtWebEngine: se le pasa un doble con lo que lee)."""
    from types import SimpleNamespace

    from PySide6.QtCore import QPoint, QRect

    from jarvis_local.ui.robot.ventana import RobotWindow
    b = RobotBridge()
    vistas = _capturar(b.miradaEscritorio)
    pantalla = SimpleNamespace(availableGeometry=lambda: QRect(0, 0, 1920, 1080))
    marco = QRect(QPoint(1520, 720), QPoint(1799, 1039))              # centro ~ (1660, 880)
    falso = SimpleNamespace(bridge=b, screen=lambda: pantalla, frameGeometry=lambda: marco)
    RobotWindow._actualizar_mirada_escritorio(falso)
    assert len(vistas) == 1
    x, y = vistas[0]
    assert x < -0.8 and -0.5 < y < -0.3
    RobotWindow._actualizar_mirada_escritorio(falso)                  # sin moverse: no se repite
    assert len(vistas) == 1
