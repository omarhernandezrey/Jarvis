"""Cableado de Jarvis con el robot: chat, voz, estados y recordatorios.

Reutiliza los servicios de siempre (`ChatService`, `VoiceService`, `ViewModel`) y los
conecta al `RobotBridge`: el estado de Jarvis anima al robot, el nivel de voz hace latir
el reactor y la tablet muestra la conversación. `RobotRuntime` recibe los servicios ya
construidos (los tests le pasan dobles); `crear_runtime()` construye los reales.
"""
from __future__ import annotations

import logging
from collections.abc import Callable

from PySide6.QtCore import QObject, Signal

from jarvis_local.ui.robot.puente import RobotBridge
from jarvis_local.ui.robot.vision import VisionPantalla, obtener_vision

log = logging.getLogger(__name__)

# Estados del ViewModel -> los cuatro que el robot sabe actuar.
ESTADO_ROBOT = {
    "idle": "idle",
    "listening": "listening",
    "thinking": "thinking",
    "executing": "thinking",
    "speaking": "speaking",
    "alert": "idle",
    "offline": "idle",
}


def estado_robot(estado: str) -> str:
    return ESTADO_ROBOT.get(estado, "idle")


def _voz_activada() -> bool:
    try:
        from jarvis_local.config import get_config
        return bool(get_config().get("voice", {}).get("tts_enabled", False))
    except Exception:  # config rota: mejor callar que tumbar el robot
        log.exception("No se pudo leer voice.tts_enabled")
        return False


class RobotRuntime(QObject):
    # Los recordatorios llegan desde el hilo del planificador: la señal los pasa al de Qt.
    _recordatorio = Signal(str)

    def __init__(self, bridge: RobotBridge, vm, chat, voice, *,
                 alternar_chat: Callable[[], None], cerrar_chat: Callable[[], None],
                 voz_activada: Callable[[], bool] = _voz_activada,
                 vision: VisionPantalla | None = None, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.bridge, self.vm, self.chat, self.voice = bridge, vm, chat, voice
        self.vision = vision or obtener_vision()
        self._voz_activada = voz_activada

        vm.stateChanged.connect(lambda e: bridge.poner_estado(estado_robot(e)))
        voice.audio.connect(lambda nivel, _espectro: bridge.poner_nivel(nivel))
        voice.micStateChanged.connect(bridge.microfono.emit)
        voice.set_busy_check(lambda: chat.busy)

        # Escena -> Jarvis
        bridge.clicPedido.connect(alternar_chat)
        bridge.cierrePedido.connect(cerrar_chat)
        bridge.textoEnviado.connect(chat.send)
        bridge.microfonoPedido.connect(self.alternar_microfono)

        # Jarvis -> tablet
        voice.transcribed.connect(chat.send)
        chat.userTurn.connect(lambda t: bridge.poner_mensaje("usuario", t))
        chat.assistantToken.connect(bridge.token.emit)
        chat.assistantEnd.connect(self._fin_respuesta)
        chat.errorTurn.connect(lambda m: bridge.poner_mensaje("error", m))
        voice.notice.connect(lambda m: bridge.poner_mensaje("error", m))
        voice.listenNotice.connect(lambda m: bridge.poner_mensaje("aviso", m))

        self._recordatorio.connect(self._avisar_recordatorio)

    def alternar_microfono(self) -> None:
        estado = getattr(self.voice, "micState", "inactive")
        if estado == "listening":
            self.voice.stop_recording()
        elif estado != "transcribing":
            self.voice.stop_speech()     # hablarle a Jarvis lo calla
            self.voice.start_recording()

    def _fin_respuesta(self, texto: str, _meta: str, tipo: str) -> None:
        self.bridge.finRespuesta.emit(texto or "")
        # Solo se habla la respuesta del modelo (no la salida cruda de una herramienta).
        if tipo == "chat" and texto and self._voz_activada():
            self.voice.speak(texto)

    def _avisar_recordatorio(self, mensaje: str) -> None:
        self.bridge.poner_mensaje("aviso", mensaje)
        self.voice.speak(mensaje)

    def instalar_recordatorios(self) -> None:
        from jarvis_local.tools import reminders
        reminders._notify_hook = self._recordatorio.emit  # noqa: SLF001 — gancho pensado para esto

    def cerrar(self) -> None:
        self.chat.cancel()
        self.voice.shutdown()


def crear_runtime(ventana) -> RobotRuntime:
    """Servicios reales de Jarvis cableados a la ventana del robot (hijos de la ventana:
    viven lo mismo que ella)."""
    import threading

    from jarvis_local.ui.hud.chat_service import ChatService
    from jarvis_local.ui.hud.conversation_model import ConversationModel
    from jarvis_local.ui.hud.viewmodel import ViewModel
    from jarvis_local.ui.hud.voice_service import VoiceService
    from jarvis_local.voice.stt import precargar_modelo

    vm = ViewModel(ventana)
    chat = ChatService(vm, ConversationModel(ventana), parent=ventana)
    voice = VoiceService(vm, parent=ventana)
    runtime = RobotRuntime(ventana.bridge, vm, chat, voice,
                           alternar_chat=ventana.alternar_chat, cerrar_chat=ventana.cerrar_chat,
                           parent=ventana)
    runtime.instalar_recordatorios()
    # Whisper tarda en cargar: se precarga para que la primera frase no lo pague.
    threading.Thread(target=precargar_modelo, name="stt-precarga", daemon=True).start()
    return runtime
