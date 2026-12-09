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

from jarvis_local import actividad, emocion
from jarvis_local.ui.robot.puente import RobotBridge
from jarvis_local.ui.robot.vision import VisionPantalla, obtener_vision

log = logging.getLogger(__name__)

# Estados del ViewModel -> los cuatro que el robot sabe actuar.
ESTADO_ROBOT = {
    "idle": "idle",
    "listening": "listening",
    "thinking": "thinking",
    "executing": "working",
    "speaking": "speaking",
    "alert": "idle",
    "offline": "idle",
}


# Gesto de un aviso proactivo cuyo texto no expresa ninguna emoción: llamar la atención
# sin alarmar.
EMOCION_DE_AVISO = "curiosidad"
INTENSIDAD_DE_AVISO = 0.6

# Tras interrumpirlo de viva voz, el robot se queda «escuchando» este tiempo.
ESCUCHA_TRAS_CORTE_MS = 6000
# Tope del hueco «respuesta lista, la voz aún no suena» (síntesis TTS): pasado este plazo el
# robot deja de esperar y vuelve al estado real (el watchdog de THINKING no basta: la escena
# lo reinicia cada 10 s mientras Python siga diciendo «thinking»).
TOPE_SINTESIS_MS = 25_000
MENSAJE_REGRESO = "Bienvenido de vuelta."
META_CANCELADO = "cancelado"    # `ChatService` marca así la respuesta cortada


def estado_robot(estado: str, viendo: bool = False) -> str:
    """Estado del ViewModel -> estado del robot. `executing` con una herramienta de visión
    en curso (F7) es `observing`: mira la pantalla, no «trabaja» (y no saca la tablet)."""
    if estado == "executing" and viendo:
        return "observing"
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
    _apuntar = Signal(float, float)  # Fase 7: mirada hacia la zona señalada en pantalla
    # Cámara (Fase 6): hilo de la cámara -> hilo de Qt.
    _cara = Signal(float, float)
    _observar_continua = Signal(bool)   # F7: la visión continua captura (viene de su hilo)
    _presencia = Signal(str)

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

        # Hueco entre «respuesta lista» y «suena la voz»: el robot sigue pensando (ver
        # `_estado_del_vm`). Lo activa/desactiva `VoiceService.synthesizingChanged`.
        self._sintetizando = False
        self._serie_sint = 0
        # Una herramienta de visión (ver_pantalla) está en curso: `executing` se muestra como
        # `observing`. Lo marca `ChatService.visionChanged`, que llega antes que `executing`.
        self._viendo = False
        # Visión continua capturando (hilo propio): señal -> slot en el hilo de Qt.
        self._observando_continua = False
        vm.stateChanged.connect(self._estado_del_vm)
        voice.audio.connect(lambda nivel, _espectro: bridge.poner_nivel(nivel))
        voice.boca.connect(bridge.poner_boca)
        voice.micStateChanged.connect(bridge.microfono.emit)
        voice.micStateChanged.connect(self._microfono_cambio)
        sintesis = getattr(voice, "synthesizingChanged", None)
        if hasattr(sintesis, "connect"):
            sintesis.connect(self._sintesis_cambio)
        voice.set_busy_check(lambda: chat.busy)
        chat.toolStarted.connect(bridge.poner_trabajo)   # qué hace, en tiempo real
        vision_en_curso = getattr(chat, "visionChanged", None)
        if hasattr(vision_en_curso, "connect"):
            vision_en_curso.connect(self._vision_cambio)
        # Cómo terminó (verificado / falló / incierto): el cuerpo lo comunica. Opcional, como
        # las demás señales nuevas del chat (dobles y versiones viejas no la tienen).
        herramienta_terminada = getattr(chat, "toolFinished", None)
        if hasattr(herramienta_terminada, "connect"):
            herramienta_terminada.connect(self._herramienta_terminada)

        # Escena -> Jarvis
        bridge.clicPedido.connect(alternar_chat)
        bridge.cierrePedido.connect(cerrar_chat)
        bridge.textoEnviado.connect(self._enviar)
        bridge.microfonoPedido.connect(self.alternar_microfono)

        # Jarvis -> tablet
        voice.transcribed.connect(self._enviar_voz)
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
        self._apuntar.connect(self._mirar_zona)
        self._observar_continua.connect(self._observacion_continua)
        self.vision_continua = None
        self.servidor_avisos = None
        self.camara = None
        self._cara.connect(self.bridge.poner_mirada_cara)
        self._presencia.connect(self._cambio_de_presencia)

        # Escucha manos libres: sus señales salen de hilos propios; se conectan a slots
        # de este QObject para que lleguen al hilo de Qt.
        if manos_libres is not None:
            manos_libres.orden.connect(self._orden_por_voz)
            manos_libres.atento.connect(self._atento_por_voz)
            manos_libres.nivel.connect(self._nivel_por_voz)
            manos_libres.aviso.connect(self._aviso_manos_libres)
            duda = getattr(manos_libres, "duda", None)
            if callable(getattr(duda, "connect", None)):
                duda.connect(self._duda_por_voz)

        # Interrumpir a Jarvis de viva voz (barge-in). Todo opcional: una escucha o un
        # chat sin estas señales (dobles, versiones viejas) siguen funcionando.
        self._orden_pendiente = ""
        self._tras_corte = 0
        interrupcion = getattr(manos_libres, "interrupcion", None)
        if hasattr(interrupcion, "connect"):
            interrupcion.connect(self._interrumpido_por_voz)
            cambio_de_estado = getattr(vm, "stateChanged", None)
            if hasattr(cambio_de_estado, "connect"):
                cambio_de_estado.connect(self._mantener_escucha)
        chat_libre = getattr(chat, "busyChanged", None)
        if hasattr(chat_libre, "connect"):
            chat_libre.connect(self._chat_cambio_de_ocupacion)

    @Slot(str)
    def _estado_del_vm(self, estado: str) -> None:
        """Estado de Jarvis -> robot. `alert` (el turno acabó en error) sigue siendo reposo
        para el cuerpo, pero además se comunica como un fallo: el robot lo reconoce.

        Dos huecos que antes se veían inactivos:
        - `thinking` mientras el STT transcribe (la escucha ya acabó, aún no hay texto) =
          `transcribing` (fase `procesar_voz`);
        - `idle` mientras la respuesta se sintetiza (se va a hablar y aún no suena) = sigue
          `thinking` hasta que empiece `speaking` (o la síntesis falle/venza el tope)."""
        if estado == "thinking" and self._transcribiendo():
            self.bridge.poner_estado("transcribing")
        elif estado == "idle" and self._sintetizando:
            self.bridge.poner_estado("thinking")
        else:
            self.bridge.poner_estado(estado_robot(estado, self._viendo))
        if estado == "alert":
            self.bridge.poner_resultado("fallo")

    def _transcribiendo(self) -> bool:
        """El STT trabaja sobre una frase ya capturada y el chat aún no tiene turno."""
        return (getattr(self.voice, "micState", "inactive") == "transcribing"
                and not getattr(self.chat, "busy", False))

    def _estado_de_reposo(self) -> str:
        """Estado del robot cuando termina un hueco (STT o síntesis): el real del VM."""
        estado = getattr(self.vm, "state", "idle")
        if estado == "thinking" and not getattr(self.chat, "busy", False) and not self._sintetizando:
            return "idle"      # nada que esperar: el STT no dio texto o se descartó
        return estado_robot(estado, self._viendo)

    @Slot(bool)
    def _vision_cambio(self, activa: bool) -> None:
        """Una herramienta de visión empieza/termina (ver `ChatService.visionChanged`)."""
        self._viendo = bool(activa)

    @Slot(bool)
    def _observacion_continua(self, activa: bool) -> None:
        """La visión continua captura: el robot se muestra observando un instante, pero solo
        desde el reposo (nunca pisa `listening`, `speaking`, `thinking`...) y sin tocar el
        `observing` de una lectura pedida."""
        if activa:
            if self.bridge.estado_actual == "idle" and not getattr(self.chat, "busy", False):
                self._observando_continua = True
                self.bridge.poner_estado("observing")
        elif self._observando_continua:
            self._observando_continua = False
            if self.bridge.estado_actual == "observing" and not self._viendo:
                self.bridge.poner_estado(self._estado_de_reposo())

    @Slot(str)
    def _microfono_cambio(self, estado: str) -> None:
        """Al acabar el STT (con o sin texto) el robot sale de `transcribing`."""
        if estado != "transcribing" and self.bridge.estado_actual == "transcribing":
            ocupado = getattr(self.chat, "busy", False) or self._sintetizando
            self.bridge.poner_estado("thinking" if ocupado else self._estado_de_reposo())

    @Slot(bool)
    def _sintesis_cambio(self, activa: bool) -> None:
        """`True`: hay una locución sintetizándose (se arma el tope). `False`: ya suena, se
        descartó o falló; si el robot se quedó esperando, vuelve al estado real."""
        self._serie_sint += 1
        self._sintetizando = bool(activa)
        if activa:
            serie = self._serie_sint
            QTimer.singleShot(TOPE_SINTESIS_MS, lambda: self._sintesis_vencio(serie))
        else:
            self._soltar_espera()

    def _sintesis_vencio(self, serie: int) -> None:
        if serie != self._serie_sint or not self._sintetizando:
            return                           # ya se resolvió o llegó otra locución
        self._sintetizando = False
        self._soltar_espera()

    def _soltar_espera(self) -> None:
        """Si el robot sigue «pensando» solo por la síntesis y nada más lo justifica, reposa."""
        if self.bridge.estado_actual != "thinking":
            return
        if getattr(self.chat, "busy", False) or getattr(self.vm, "state", "idle") in ("thinking", "executing"):
            return
        self.bridge.poner_estado(self._estado_de_reposo())

    @Slot(str, bool, object, bool)
    def _herramienta_terminada(self, _nombre: str, ok: bool, verificado, comprobado: bool) -> None:
        """Una herramienta terminó: su desenlace llega al cuerpo (salvo `hecho`: una lectura
        lograda no se celebra)."""
        desenlace = actividad.desenlace(ok, verificado, comprobado)
        if desenlace != "hecho":
            self.bridge.poner_resultado(desenlace)

    def _enviar_voz(self, texto: str) -> None:
        """Frase dictada con el micrófono: igual que `_enviar`, pero con la
        confianza del STT para que Jarvis no ejecute a ciegas (D2)."""
        self._enviar(texto, voz=True)

    def _enviar(self, texto: str, voz: bool = False) -> None:
        """Texto del usuario -> chat; salvo una orden de no molestar, que atiende el
        servicio proactivo y se contesta sin pasar por el modelo."""
        if self.proactivo is not None:
            respuesta = self.proactivo.manejar_texto(texto)
            if respuesta is not None:
                self.bridge.poner_mensaje("usuario", texto)
                self.bridge.poner_mensaje("jarvis", respuesta)
                if self._voz_activada():
                    self.voice.speak(respuesta)
                self._cerrar_turno_sin_chat(voz)
                return
        if self._atender_orden_de_voz(texto):
            self._cerrar_turno_sin_chat(voz)
            return
        self._mandar_al_chat(texto, voz)

    def _cerrar_turno_sin_chat(self, voz: bool) -> None:
        """Un turno resuelto SIN pasar por el chat (orden de no molestar, de cambio de voz...)
        no tiene `ChatService._run` que, al acabar, devuelva el VM a `idle`. Si venía de una
        frase dictada, `VoiceService` ya lo dejó en `thinking` (stop_recording) y, como hubo
        texto, `_on_transcripcion_lista` no lo suelta («el chat es dueño del estado»): el VM
        quedaba en `thinking` y, con la voz apagada, nada lo corregía hasta que saltaban los
        watchdogs. Se suelta aquí, DESPUÉS de pedir la locución: si hay síntesis, el robot
        sigue `thinking` hasta que suene (ver `_estado_del_vm`)."""
        if getattr(self.chat, "busy", False):
            return                            # hay un turno de chat vivo: él cerrará el estado
        if not voz and self._transcribiendo():
            return                            # texto tecleado mientras el STT aún transcribe
        if getattr(self.vm, "state", "idle") != "thinking":
            return
        poner = getattr(self.vm, "set_state", None)
        if callable(poner):
            poner("idle")

    def _mandar_al_chat(self, texto: str, voz: bool) -> None:
        if not voz:
            self.chat.send(texto)
            return
        from jarvis_local.intent.entrada import tomar_calidad_voz
        from jarvis_local.voice.stt import load_voice_config
        try:
            cfg = load_voice_config()
        except Exception:  # noqa: BLE001 — sin config, umbral por defecto
            cfg = {}
        self.chat.send(texto, calidad=tomar_calidad_voz(texto, cfg))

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
        self._mandar_al_chat(texto, voz=True)

    # ── interrupción de viva voz ────────────────────────────────────────
    @Slot(str)
    def _interrumpido_por_voz(self, orden: str) -> None:
        """El usuario habló encima («Jarvis», «para», «Jarvis, mejor dime el clima»):
        calla, deja de generar, pasa a escuchar y, si hubo orden, la atiende."""
        self.voice.stop_speech()
        self.chat.cancel()                   # corta los tokens que falten
        self._tras_corte += 1
        serie = self._tras_corte
        self.bridge.poner_estado("listening")
        QTimer.singleShot(ESCUCHA_TRAS_CORTE_MS, lambda: self._fin_de_escucha(serie))
        orden = (orden or "").strip()
        if not orden:
            return
        if getattr(self.chat, "busy", False):
            self._orden_pendiente = orden    # el chat la rechazaría: aún cierra el turno
        else:
            self._orden_por_voz(orden)

    @Slot(bool)
    def _chat_cambio_de_ocupacion(self, ocupado: bool) -> None:
        if ocupado or not self._orden_pendiente:
            return
        orden, self._orden_pendiente = self._orden_pendiente, ""
        self._orden_por_voz(orden)

    @Slot(str)
    def _mantener_escucha(self, estado: str) -> None:
        """Al cortarlo, la voz y el chat sueltan «idle»; el robot sigue escuchando
        hasta que pase algo (piensa, habla) o venza el plazo."""
        if not self._tras_corte:
            return
        if estado == "idle":
            self.bridge.poner_estado("listening")
        else:
            self._tras_corte = 0

    def _fin_de_escucha(self, serie: int) -> None:
        if self._tras_corte != serie:
            return                           # hubo otro corte o ya cambió de estado
        self._tras_corte = 0
        self.bridge.poner_estado(estado_robot(getattr(self.vm, "state", "idle")))

    @Slot()
    def _atento_por_voz(self) -> None:
        self.bridge.poner_estado("listening")
        if self._voz_activada():
            self.voice.speak("Te escucho.")

    @Slot(float)
    def _nivel_por_voz(self, nivel: float) -> None:
        self.bridge.poner_nivel(nivel)

    @Slot(str)
    def _duda_por_voz(self, pregunta: str) -> None:
        """Whisper oyó mal: Jarvis lo pregunta en voz alta en vez de actuar."""
        self._decir_aviso(pregunta, "")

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
        # emoción por palabras (sin etiqueta, herramientas).
        texto, emo, intensidad = emocion.de_respuesta(texto or "")
        self.bridge.finRespuesta.emit(texto)
        if emo:
            self.bridge.poner_emocion(emo, intensidad)
        # Solo se habla la respuesta del modelo (no la salida cruda de una herramienta),
        # y nunca una que el usuario acaba de cortar.
        if tipo == "chat" and texto and _meta != META_CANCELADO and self._voz_activada():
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

    @Slot(float, float)
    def _mirar_zona(self, x: float, y: float) -> None:
        """El robot mira hacia donde está la zona señalada y suelta la mirada a los 4 s
        (si el cursor se mueve antes, la mirada vuelve a seguirlo sola)."""
        self.bridge.cursor.emit(x, y)
        QTimer.singleShot(4000, self.bridge.sinCursor.emit)

    def instalar_vision(self) -> None:
        """Fase 7: la zona que Claude señala en la pantalla va a la tablet (tarjeta de imagen)
        y el robot mira hacia ella; arranca la visión continua si `vision.continua` está activa."""
        from jarvis_local.ui.robot import vision, zona

        def _zona_senalada(z: zona.Zona, captura: bytes) -> None:
            self._apuntar.emit(*zona.mirada_hacia(z))
            tarjeta = zona.tarjeta_zona(captura, z)
            if tarjeta is not None:
                self._tarjeta.emit(tarjeta)

        vision._zona_hook = _zona_senalada  # noqa: SLF001
        self._arrancar_vision_continua()

    def _arrancar_vision_continua(self) -> None:
        from jarvis_local.config import get_config
        from jarvis_local.llm_client import claude_usage
        from jarvis_local.ui.robot import vision, vision_continua

        try:
            cfg = vision_continua.cargar_config(get_config().get("vision"))
            if not cfg["continua"] or not isinstance(self.vision, vision.VisionClaude):
                return
            self.vision_continua = vision_continua.VisionContinua(
                self.vision, vision.capturar_pantalla, intervalo=cfg["intervalo"],
                presupuesto_excedido=claude_usage.excedido,
                al_observar=self._observar_continua.emit)
            self.vision_continua.iniciar()
        except Exception:  # un extra opcional: nunca tumba el robot
            log.exception("No se pudo iniciar la visión continua")

    def instalar_camara(self, config: dict | None = None, *, fabrica=None) -> bool:
        """Cámara opcional (`vision.camara`, apagada por defecto): la mirada va a tu cara
        cuando el cursor no se mueve y al volver tras una ausencia larga saluda. Sin OpenCV
        o sin cámara: un aviso accionable y el robot sigue solo con el cursor. Devuelve si
        quedó activa."""
        if config is None:
            try:
                from jarvis_local.config import get_config
                config = get_config().get("vision")
            except Exception:
                log.exception("No se pudo leer vision.camara")
                return False
        if not isinstance(config, dict) or config.get("camara") is not True:
            return False
        from jarvis_local.ui.robot.camara import CamaraCaras, CamaraNoDisponible
        try:
            camara = (fabrica or CamaraCaras)(self._cara.emit, self._presencia.emit)
            camara.iniciar()
        except CamaraNoDisponible as exc:
            log.warning("Cámara no disponible: %s", exc)
            self.bridge.poner_mensaje("aviso", f"Cámara desactivada: {exc} Sigo con el cursor.")
        except Exception:  # la cámara es un extra: nunca tumba el robot
            log.exception("No se pudo iniciar la cámara")
            self.bridge.poner_mensaje(
                "aviso", "Cámara desactivada: error inesperado (mira el log). Sigo con el cursor.")
        else:
            self.camara = camara
            return True
        return False

    @Slot(str)
    def _cambio_de_presencia(self, evento: str) -> None:
        """`regreso` (más de 5 min fuera): animación con el clip Saludo y "bienvenido de
        vuelta". No molestar lo silencia todo; con la voz apagada solo se escribe."""
        if evento != "regreso":
            return
        if self.proactivo is not None and self.proactivo.no_molestar_activo():
            return
        self.bridge.poner_ritual()
        self.bridge.poner_mensaje("jarvis", MENSAJE_REGRESO)
        if self._voz_activada():
            self._hablar(MENSAJE_REGRESO)

    def instalar_recordatorios(self) -> None:
        from jarvis_local.tools import reminders
        reminders._notify_hook = self._recordatorio.emit  # noqa: SLF001 — gancho pensado para esto

    def cerrar(self) -> None:
        from jarvis_local.ui.robot import tarjetas
        tarjetas.desinstalar()
        from jarvis_local.ui.robot import vision
        vision._zona_hook = None  # noqa: SLF001
        if self.vision_continua is not None:
            self.vision_continua.detener()
        if self.camara is not None:
            self.camara.detener()
            self.camara = None
        if self.proactivo is not None:
            self.proactivo.detener()
        if self.servidor_avisos is not None:
            self.servidor_avisos.detener()
        if self.manos_libres is not None:
            self.manos_libres.detener()
        self._orden_pendiente = ""
        self.chat.cancel()
        cerrar_chat = getattr(self.chat, "cerrar", None)
        if callable(cerrar_chat):
            cerrar_chat()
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
    runtime.instalar_vision()
    runtime.instalar_camara()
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
