"""Cableado de Jarvis con el robot: chat, voz, estados y recordatorios.

Reutiliza los servicios de siempre (`ChatService`, `VoiceService`, `ViewModel`) y los
conecta al `RobotBridge`: el estado de Jarvis anima al robot, el nivel de voz hace latir
el reactor y la tablet muestra la conversación. `RobotRuntime` recibe los servicios ya
construidos (los tests le pasan dobles); `crear_runtime()` construye los reales.
"""
from __future__ import annotations

import logging
from collections.abc import Callable

from PySide6.QtCore import QObject, QTimer, Signal, Slot

from jarvis_local import emocion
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


# Gesto de un aviso proactivo cuyo texto no expresa ninguna emoción: llamar la atención
# sin alarmar.
EMOCION_DE_AVISO = "curiosidad"
INTENSIDAD_DE_AVISO = 0.6


def estado_robot(estado: str) -> str:
    return ESTADO_ROBOT.get(estado, "idle")


def _orden_de_voz(texto: str) -> str | None:
    from jarvis_local.voice import voces
    return voces.manejar_texto(texto)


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
    # Avisos proactivos (hilo del servicio -> hilo de Qt): hablado o solo visual.
    _aviso_hablado = Signal(str)
    _aviso_visual = Signal(str)
    # Avisos externos (`jarvis-avisa`): llegan desde el hilo del servidor. `avisoEmocion`
    # lleva su emoción al puente (gesto y cara del robot).
    _aviso = Signal(str, str)
    avisoEmocion = Signal(str)  # noqa: N815
    # Tarjetas de la tablet (Fase 8): las herramientas corren en hilos de trabajo.
    _tarjeta = Signal(object)

    def __init__(self, bridge: RobotBridge, vm, chat, voice, *,
                 alternar_chat: Callable[[], None], cerrar_chat: Callable[[], None],
                 voz_activada: Callable[[], bool] = _voz_activada,
                 vision: VisionPantalla | None = None, manos_libres=None,
                 orden_de_voz: Callable[[str], str | None] | None = None,
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        # "cambia tu voz", "qué voces tienes", "clona mi voz": se atienden sin el modelo.
        self._orden_de_voz = orden_de_voz or _orden_de_voz
        self.bridge, self.vm, self.chat, self.voice = bridge, vm, chat, voice
        self.manos_libres = manos_libres
        self.vision = vision or obtener_vision()
        self._voz_activada = voz_activada
        self.proactivo = None

        vm.stateChanged.connect(lambda e: bridge.poner_estado(estado_robot(e)))
        voice.audio.connect(lambda nivel, _espectro: bridge.poner_nivel(nivel))
        voice.micStateChanged.connect(bridge.microfono.emit)
        voice.set_busy_check(lambda: chat.busy)

        # Escena -> Jarvis
        bridge.clicPedido.connect(alternar_chat)
        bridge.cierrePedido.connect(cerrar_chat)
        bridge.textoEnviado.connect(self._enviar)
        bridge.microfonoPedido.connect(self.alternar_microfono)

        # Jarvis -> tablet
        voice.transcribed.connect(self._enviar)
        chat.userTurn.connect(lambda t: bridge.poner_mensaje("usuario", t))
        chat.assistantToken.connect(bridge.token.emit)
        chat.assistantEnd.connect(self._fin_respuesta)
        chat.cerebroChanged.connect(bridge.poner_cerebro)  # icono ☁ en la tablet
        chat.errorTurn.connect(lambda m: bridge.poner_mensaje("error", m))
        voice.notice.connect(lambda m: bridge.poner_mensaje("error", m))
        voice.listenNotice.connect(lambda m: bridge.poner_mensaje("aviso", m))

        self._recordatorio.connect(self._avisar_recordatorio)
        self._aviso_hablado.connect(self._avisar_recordatorio)
        self._aviso_visual.connect(self._avisar_visual)
        self._aviso.connect(self._decir_aviso)
        self.avisoEmocion.connect(lambda e: bridge.poner_emocion(e, 1.0))
        self._tarjeta.connect(self.bridge.poner_tarjeta)
        self.servidor_avisos = None

        # Escucha manos libres: sus señales salen de hilos propios; se conectan a slots
        # de este QObject para que lleguen al hilo de Qt.
        if manos_libres is not None:
            manos_libres.orden.connect(self._orden_por_voz)
            manos_libres.atento.connect(self._atento_por_voz)
            manos_libres.nivel.connect(self._nivel_por_voz)
            manos_libres.aviso.connect(self._aviso_manos_libres)

    def _enviar(self, texto: str) -> None:
        """Texto del usuario -> chat; salvo una orden de no molestar, que atiende el
        servicio proactivo y se contesta sin pasar por el modelo."""
        if self.proactivo is not None:
            respuesta = self.proactivo.manejar_texto(texto)
            if respuesta is not None:
                self.bridge.poner_mensaje("usuario", texto)
                self.bridge.poner_mensaje("jarvis", respuesta)
                if self._voz_activada():
                    self.voice.speak(respuesta)
                return
        if self._atender_orden_de_voz(texto):
            return
        self.chat.send(texto)

    def _atender_orden_de_voz(self, texto: str) -> bool:
        """Cambio / lista de voces / clonación (que no existe: se dice por qué)."""
        try:
            respuesta = self._orden_de_voz(texto)
        except Exception:  # una orden de voz rota no debe impedir chatear
            log.exception("Falló la orden de cambio de voz")
            return False
        if respuesta is None:
            return False
        self.bridge.poner_mensaje("usuario", texto)
        self.bridge.poner_mensaje("jarvis", respuesta)
        _limpio, emo, intensidad = emocion.de_respuesta(respuesta)
        if emo:
            self.bridge.poner_emocion(emo, intensidad)
        if self._voz_activada():
            self._hablar(respuesta, emo)      # ya con la voz nueva, si se cambió
        return True

    def _hablar(self, texto: str, emo: str | None = None) -> None:
        """Habla con la prosodia de la emoción, si el servicio de voz la admite."""
        poner = getattr(self.voice, "poner_emocion", None)
        if callable(poner):
            poner(emo or "")
        self.voice.speak(texto)

    # ── manos libres ────────────────────────────────────────────────────
    def iniciar_manos_libres(self) -> None:
        """Abre la escucha continua y avisa en la tablet de cómo usarla."""
        if self.manos_libres is None:
            return
        self.manos_libres.iniciar()
        QTimer.singleShot(3000, lambda: self.bridge.poner_mensaje(
            "aviso", 'Di "Jarvis" y tu orden.'))

    @Slot(str)
    def _orden_por_voz(self, texto: str) -> None:
        # Pasa por el chat: la orden aparece en la tablet, el robot piensa y la
        # respuesta se dice en voz (`_fin_respuesta`), con la tablet abierta o no.
        if self._atender_orden_de_voz(texto):
            if self.manos_libres is not None:
                self.manos_libres.respuesta_terminada()
            return
        self.chat.send(texto)

    @Slot()
    def _atento_por_voz(self) -> None:
        self.bridge.poner_estado("listening")
        if self._voz_activada():
            self.voice.speak("Te escucho.")

    @Slot(float)
    def _nivel_por_voz(self, nivel: float) -> None:
        self.bridge.poner_nivel(nivel)

    @Slot(str)
    def _aviso_manos_libres(self, mensaje: str) -> None:
        self.bridge.poner_mensaje("aviso", mensaje)

    def alternar_microfono(self) -> None:
        estado = getattr(self.voice, "micState", "inactive")
        if estado == "listening":
            self.voice.stop_recording()
        elif estado != "transcribing":
            self.voice.stop_speech()     # hablarle a Jarvis lo calla
            self.voice.start_recording()

    def _fin_respuesta(self, texto: str, _meta: str, tipo: str) -> None:
        # La etiqueta `[emocion:...]` ya la quitó el cliente de Claude; `de_respuesta`
        # la vuelve a buscar por si llegó por otro camino y, sin etiqueta, deduce la
        # emoción por palabras (Ollama, herramientas).
        texto, emo, intensidad = emocion.de_respuesta(texto or "")
        self.bridge.finRespuesta.emit(texto)
        if emo:
            self.bridge.poner_emocion(emo, intensidad)
        # Solo se habla la respuesta del modelo (no la salida cruda de una herramienta).
        if tipo == "chat" and texto and self._voz_activada():
            self._hablar(texto, emo)
        if self.manos_libres is not None:
            self.manos_libres.respuesta_terminada()

    def _gesto_de_aviso(self, mensaje: str) -> str:
        """Un aviso proactivo siempre hace gesto: el que diga su texto o, si es neutro,
        el de llamar la atención."""
        emo = emocion.clasificar(mensaje) or EMOCION_DE_AVISO
        self.bridge.poner_emocion(emo, INTENSIDAD_DE_AVISO)
        return emo

    def _avisar_recordatorio(self, mensaje: str) -> None:
        self.bridge.poner_mensaje("aviso", mensaje)
        self._hablar(mensaje, self._gesto_de_aviso(mensaje))

    def _avisar_visual(self, mensaje: str) -> None:
        """Llamada o pantalla completa: sin voz, solo tablet + notificación de escritorio."""
        self.bridge.poner_mensaje("aviso", mensaje)
        self._gesto_de_aviso(mensaje)
        try:
            from jarvis_local.tools.notify import send_notification
            send_notification(mensaje, urgencia="normal")
        except Exception:  # notify-send ausente no debe romper el aviso
            log.exception("No se pudo mostrar la notificación de escritorio")

    def instalar_proactivo(self, servicio) -> None:
        """Conecta el servicio proactivo (avisos, no molestar) y le entrega los
        recordatorios para que pasen por el mismo filtro de tacto."""
        from jarvis_local.tools import reminders
        self.proactivo = servicio
        servicio.hablar = self._aviso_hablado.emit
        servicio.visual = self._aviso_visual.emit
        reminders._notify_hook = servicio.recordatorio  # noqa: SLF001
        servicio.iniciar()

    @Slot(str, str)
    def _decir_aviso(self, texto: str, emo: str) -> None:
        self.bridge.poner_mensaje("aviso", texto)
        self._hablar(texto, emo)
        if emo:
            self.avisoEmocion.emit(emo)

    def iniciar_avisos(self, servidor=None) -> None:
        """Abre el servidor local de `jarvis-avisa`; un fallo no tumba el robot."""
        from jarvis_local.avisos import ServidorAvisos
        try:
            self.servidor_avisos = servidor or ServidorAvisos(
                lambda texto, emocion: self._aviso.emit(texto, emocion or ""))
            self.servidor_avisos.iniciar()
        except Exception:
            log.exception("No se pudo abrir el servidor de avisos")
            self.servidor_avisos = None

    def instalar_tarjetas(self) -> None:
        """Clima, agenda y memoria pintan su tarjeta en la tablet (`ui/robot/tarjetas.py`)."""
        from jarvis_local.ui.robot import tarjetas
        tarjetas.instalar(self._tarjeta.emit)

    def instalar_recordatorios(self) -> None:
        from jarvis_local.tools import reminders
        reminders._notify_hook = self._recordatorio.emit  # noqa: SLF001 — gancho pensado para esto

    def cerrar(self) -> None:
        from jarvis_local.ui.robot import tarjetas
        tarjetas.desinstalar()
        if self.proactivo is not None:
            self.proactivo.detener()
        if self.servidor_avisos is not None:
            self.servidor_avisos.detener()
        if self.manos_libres is not None:
            self.manos_libres.detener()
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
    from jarvis_local.voice.manos_libres import EscuchaManosLibres
    from jarvis_local.voice.stt import load_voice_config, precargar_modelo

    vm = ViewModel(ventana)
    chat = ChatService(vm, ConversationModel(ventana), parent=ventana)
    voice = VoiceService(vm, parent=ventana)
    manos_libres = None
    try:
        activa = bool(load_voice_config().get("escucha_continua", True))
    except Exception:  # config ilegible: se queda el valor por defecto
        log.exception("No se pudo leer voice.escucha_continua")
        activa = True
    if activa:
        manos_libres = EscuchaManosLibres(voice, lambda: chat.busy, parent=ventana)
    runtime = RobotRuntime(ventana.bridge, vm, chat, voice,
                           alternar_chat=ventana.alternar_chat, cerrar_chat=ventana.cerrar_chat,
                           manos_libres=manos_libres, parent=ventana)
    runtime.instalar_recordatorios()
    runtime.instalar_tarjetas()
    runtime.iniciar_manos_libres()
    _instalar_proactivo(runtime)
    # Whisper tarda en cargar: se precarga para que la primera frase no lo pague.
    threading.Thread(target=precargar_modelo, name="stt-precarga", daemon=True).start()
    return runtime


def _instalar_proactivo(runtime: RobotRuntime) -> None:
    """Arranca el servicio proactivo si config.yaml (`proactivo.enabled`) lo permite."""
    try:
        from jarvis_local.config import get_config
        from jarvis_local.proactivo import ServicioProactivo, cargar_config
        cfg = cargar_config(get_config().get("proactivo"))
        if cfg["enabled"]:
            runtime.instalar_proactivo(
                ServicioProactivo(hablar=lambda _t: None, visual=lambda _t: None, config=cfg))
    except Exception:  # lo proactivo es un extra: nunca tumba el robot
        log.exception("No se pudo iniciar el servicio proactivo")
