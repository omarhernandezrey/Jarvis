"""Driver de conversación — punto de contacto con el núcleo para el chat.

`ChatService` reutiliza `jarvis_local.jarvis.Jarvis` SIN modificarlo: envuelve
`jarvis.client` con un tap que emite cada token del stream tal como llega
(latencia real hasta la primera palabra, tokens/s medidos). El resto de la
cascada del núcleo (respuestas rápidas, parser, agente, memoria, persistencia,
redacción de secretos) queda intacta; sus respuestas no llegan por streaming,
simplemente se muestran completas.

Todo el trabajo pesado corre en un hilo; el modelo de conversación y el
ViewModel se tocan siempre desde el hilo de la GUI (señales en cola).
"""
from __future__ import annotations

import contextlib
import threading
import time

from PySide6.QtCore import Property, QObject, Signal, Slot

from jarvis_local.logging_config import get_logger

logger = get_logger("chat_service")

# La visión de pantalla llama a Claude por fuera del cliente híbrido.
_HERRAMIENTAS_DE_NUBE = ("ver_pantalla", "see_screen")


class _TapClient:
    """Delega todo en el cliente real; en `chat(stream=True)` envuelve el
    iterador para chivar cada token vía `on_token` y para poder cortar la
    generación en curso: si `cancelled` está activo, deja de consumir el stream
    y el núcleo devuelve lo que llevara (sin matar hilos)."""

    def __init__(self, inner, on_token, cancelled: threading.Event) -> None:
        self._inner = inner
        self._on_token = on_token
        self._cancelled = cancelled

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def chat(self, messages, model=None, stream=False):
        result = self._inner.chat(messages, model=model, stream=stream)
        if not stream:
            return result

        def _gen():
            for tok in result:
                if self._cancelled.is_set():
                    # Cerrar el stream de verdad: si no, el modelo sigue generando
                    # (y gastando) una respuesta que ya nadie va a leer.
                    cerrar = getattr(result, "close", None)
                    if callable(cerrar):
                        with contextlib.suppress(Exception):   # cancelar nunca rompe el turno
                            cerrar()
                    return
                if tok:
                    self._on_token(tok)
                yield tok

        return _gen()


class ChatService(QObject):
    # señales -> conexiones en cola al hilo de la GUI
    userTurn = Signal(str)
    assistantBegin = Signal()
    assistantToken = Signal(str)
    assistantEnd = Signal(str, str, str)   # texto, meta, kind
    errorTurn = Signal(str)
    wantState = Signal(str)
    metrics = Signal(dict)
    # HUD pro — actividad de herramienta real: nombre, duración (ms), ok/error.
    toolUsed = Signal(str, float, bool)

    busyChanged = Signal(bool)
    lastCommandChanged = Signal()
    # Indicador de nube: qué cerebro respondió el último turno, "nube"
    # (Claude) o "local" (Ollama o ningún modelo). Se emite en cada turno,
    # antes de `assistantEnd`.
    cerebroChanged = Signal(str)

    def __init__(self, view_model, conversation, parent=None) -> None:
        super().__init__(parent)
        self._vm = view_model
        self._conv = conversation
        self._jarvis = None
        self._jarvis_err: str | None = None
        self._busy = False
        self._cancelled = threading.Event()
        self._last_command = ""
        self._cerebro = "local"

        self.userTurn.connect(conversation.add_user)
        self.assistantBegin.connect(conversation.begin_assistant)
        self.assistantToken.connect(conversation.append_token)
        self.assistantToken.connect(view_model.push_token)     # canal `token`
        self.assistantEnd.connect(conversation.end_assistant)
        self.errorTurn.connect(conversation.add_error)
        self.errorTurn.connect(view_model.push_error)
        self.wantState.connect(view_model.set_state)
        self.metrics.connect(view_model.push_metrics)

        # El núcleo se crea con el primer mensaje, pero los embeddings se
        # precalientan al abrir la ventana para que ese mensaje no los espere.
        from jarvis_local.agent import warmup
        warmup.iniciar()

    # ── ciclo de vida del núcleo ─────────────────────────────────────────
    def _ensure_jarvis(self):
        if self._jarvis is not None or self._jarvis_err is not None:
            return
        try:
            from jarvis_local.config import get_config
            from jarvis_local.jarvis import Jarvis
            self._jarvis = Jarvis()
            # El agente (chat_with_tools con ~46 esquemas, SIN streaming) añade
            # decenas de segundos por turno en CPU: inaceptable para una GUI
            # interactiva. El parser determinista sigue activo ("abre chrome",
            # "clima en Bogotá", "sube el volumen"…). Para recuperar el agente:
            #   config.yaml →  hud:\n  agent: true
            # Con Claude activo el agente responde en ~2-3 s: se enciende
            # también en el HUD aunque hud.agent siga en false.
            _claude = getattr(self._jarvis.client, "claude_disponible", None)
            self._jarvis.agent_enabled = bool(
                get_config().get("hud", {}).get("agent", False)
                or (callable(_claude) and _claude() is True))
        except Exception as e:  # Ollama caído, modelo ausente, etc.
            self._jarvis_err = str(e)

    def _get_busy(self) -> bool:
        return self._busy

    busy = Property(bool, _get_busy, notify=busyChanged)

    def _get_last_command(self) -> str:
        return self._last_command

    lastCommand = Property(str, _get_last_command, notify=lastCommandChanged)

    def _get_cerebro(self) -> str:
        return self._cerebro

    cerebro = Property(str, _get_cerebro, notify=cerebroChanged)

    def _cerebro_del_turno(self, cliente) -> str:
        """"nube" si Claude respondió alguna llamada del turno (o lo hizo la
        visión de pantalla); "local" en cualquier otro caso."""
        valor = getattr(cliente, "cerebro", "local")
        if valor != "nube":
            usadas = str(getattr(self._jarvis, "last_tool_name", "") or "")
            vio = (getattr(self._jarvis, "last_reply_kind", "") == "tool"
                   and getattr(self._jarvis, "last_tool_ok", True) is True
                   and any(h in usadas for h in _HERRAMIENTAS_DE_NUBE))
            valor = "nube" if vio else "local"
        return valor

    def _publicar_cerebro(self, cliente) -> None:
        self._cerebro = self._cerebro_del_turno(cliente)
        logger.info(f"Cerebro del turno: {self._cerebro}"
                    + (" ☁" if self._cerebro == "nube" else ""))
        self.cerebroChanged.emit(self._cerebro)

    @Slot()
    def cancel(self) -> None:
        """Esc: corta la generación en curso. El núcleo devuelve lo generado."""
        if self._busy:
            self._cancelled.set()

    # ── envío ───────────────────────────────────────────────────────────
    @Slot(str)
    def send(self, text: str) -> None:
        text = (text or "").strip()
        if not text or self._busy:
            return
        self._cancelled.clear()
        self._last_command = text
        self.lastCommandChanged.emit()
        self._busy = True
        self.busyChanged.emit(True)
        self.userTurn.emit(text)
        self.assistantBegin.emit()
        self.wantState.emit("thinking")
        threading.Thread(target=self._run, args=(text,),
                         name="chat", daemon=True).start()

    def _run(self, text: str) -> None:
        seen = {"n": 0, "t0": None}
        t_start = time.monotonic()

        def on_token(tok: str) -> None:
            if seen["t0"] is None:
                seen["t0"] = time.monotonic()
                # tiempo al primer token: dato real, un solo timestamp menos
                # que el de arranque del turno — no una estimación.
                self.metrics.emit({"ttftMs": round((seen["t0"] - t_start) * 1000)})
            seen["n"] += 1
            self.assistantToken.emit(tok)
            dt = time.monotonic() - seen["t0"]
            if dt > 0.3:
                self.metrics.emit({"tokensPerSecond": round(seen["n"] / dt, 1)})

        hubo_error = False
        try:
            self._ensure_jarvis()
            if self._jarvis is None:
                raise RuntimeError(self._jarvis_err or "Núcleo no disponible")

            original = self._jarvis.client
            self._jarvis.client = _TapClient(original, on_token, self._cancelled)
            try:
                reply = self._jarvis.chat(text)
            finally:
                self._jarvis.client = original
            self._publicar_cerebro(original)

            if self._cancelled.is_set():
                self.assistantEnd.emit((reply or "") + "  ⏹ cancelado",
                                       "cancelado", "chat")
                return

            # El parser/agente ya ejecutó la herramienta de forma síncrona (es
            # rápido: <1 s). Un dato real, no una animación inventada: se
            # muestra "executing" un instante para que se perciba, en vez de
            # pasar de "thinking" a "idle" sin que el usuario vea qué pasó.
            if getattr(self._jarvis, "last_reply_kind", "llm") == "tool":
                tool_name = getattr(self._jarvis, "last_tool_name", "") or "herramienta"
                tool_ok = getattr(self._jarvis, "last_tool_ok", True)
                tool_ms = round((time.monotonic() - t_start) * 1000)
                self.wantState.emit("executing")
                self.toolUsed.emit(tool_name, float(tool_ms), bool(tool_ok))
                time.sleep(0.28)

            latency = round((time.monotonic() - t_start) * 1000)
            tps = None
            if seen["t0"] is not None and seen["n"] > 1:
                span = time.monotonic() - seen["t0"]
                if span > 0:
                    tps = round(seen["n"] / span, 1)
            meta_bits = [f"{latency} ms"]
            if tps:
                meta_bits.append(f"{tps} tok/s")
            self.metrics.emit({"latencyMs": latency,
                               "tokensPerSecond": tps})
            self.assistantEnd.emit(reply or "", " · ".join(meta_bits), "chat")
        except Exception as e:
            self.errorTurn.emit(str(e))
            self.wantState.emit("alert")
            hubo_error = True
        finally:
            self._busy = False
            self.busyChanged.emit(False)
            # sólo volver a idle si nadie cambió el estado entretanto -- y
            # NUNCA justo después de "alert". `self._vm.state` se lee aquí
            # desde este hilo de fondo, pero la transición a "alert" recién
            # se encoló para el hilo de la GUI (todavía no se aplicó): la
            # lectura seguía mostrando el valor viejo ("thinking"/
            # "executing"), así que este bloque encolaba "idle" justo
            # detrás — que ganaba la carrera y el orbe rojo de error casi
            # nunca llegaba a verse. `hubo_error` no depende de releer
            # estado compartido entre hilos, así que no tiene esa carrera.
            if not hubo_error and self._vm.state in ("thinking", "executing"):
                self.wantState.emit("idle")
