"""
JARVIS Local - Cliente híbrido: Claude primero, Ollama de respaldo.

Es un `OllamaClient` (mismos métodos, mismos formatos) que, cuando hay API
key de Anthropic y `claude.enabled: true`, envía a Claude las dos capas
lentas de la cascada:

  - capa 3, agente / tool calling  -> `chat_with_tools()`
  - capa 4, conversación           -> `chat()`

Las capas 1 y 2 (respuestas instantáneas y parser determinista), la voz y
los embeddings de memoria NO pasan por aquí: siguen 100 % locales.

Si Claude falla (sin internet, key inválida, crédito o límite de gasto
agotado, caída de la API), la MISMA petición se repite con Ollama y Claude
queda en pausa un rato para no pagar el fallo en cada turno. JARVIS nunca
se queda sin cerebro mientras Ollama esté vivo.

Si se pasa `model=` explícito (p. ej. el `router_fallback` de Ollama o los
scripts de evaluación), la petición va directa a Ollama.
"""
from __future__ import annotations

import time
from collections.abc import Iterator

from jarvis_local.config import get_config
from jarvis_local.logging_config import get_logger
from jarvis_local.ollama_client import claude_usage
from jarvis_local.ollama_client.claude import ClaudeClient, ClaudeError
from jarvis_local.ollama_client.client import OllamaClient

logger = get_logger("hybrid_client")

PAUSA_CORTA_S = 120      # fallo transitorio: red, 5xx, 429, timeout
PAUSA_LARGA_S = 3600     # key inválida o crédito/límite de gasto agotado


class HybridClient(OllamaClient):
    def __init__(self, host: str | None = None, timeout: int | None = None,
                 claude: ClaudeClient | None = None, usar_config: bool = True):
        super().__init__(host=host, timeout=timeout)
        cfg = get_config().get("claude") or {}
        self.claude = claude if claude is not None else (
            ClaudeClient.desde_config() if usar_config else None)
        self.claude_chat = bool(cfg.get("chat", True))
        self.claude_agent = bool(cfg.get("agent", True))
        self.agent_top_k = int(cfg.get("agent_top_k", 8))
        self._pausa_hasta = 0.0
        self.ultimo_proveedor = "ollama"
        self.ultimo_error_claude = ""
        # Medición: la última llamada al modelo y todas las del turno en
        # curso (proveedor, modelo, tokens, costo y segundos).
        self.ultima_llamada: dict | None = None
        self.llamadas_turno: list[dict] = []

    # ── estado ──────────────────────────────────────────────────────────

    def claude_disponible(self) -> bool:
        return (self.claude is not None
                and time.monotonic() >= self._pausa_hasta
                and not claude_usage.excedido())

    def iniciar_turno(self) -> None:
        """Vacía la lista de llamadas: empieza una petición del usuario."""
        self.llamadas_turno = []

    def _anotar(self, proveedor: str, t0: float, model: str | None = None,
                para: str = "chat") -> None:
        """Deja constancia de una llamada al modelo para decisions/trace."""
        secs = round(time.perf_counter() - t0, 2)
        uso = getattr(self.claude, "ultimo_uso", None) if proveedor == "claude" else None
        if isinstance(uso, dict):
            llamada = {**uso, "secs": secs}
        else:
            if proveedor == "claude":
                modelo = getattr(self.claude, "agent_model" if para == "agent" else "model", "")
            else:
                cfg = get_config().get("ollama") or {}
                modelo = model or (cfg.get("agent_model") if para == "agent" else None) \
                    or cfg.get("model", "")
            llamada = {"proveedor": proveedor, "modelo": str(modelo), "secs": secs}
        self.ultima_llamada = llamada
        self.llamadas_turno.append(llamada)

    def tomar_aviso(self) -> str:
        """Aviso de presupuesto agotado, una sola vez por periodo ("" si no)."""
        if self.claude is None:
            return ""
        aviso = claude_usage.tomar_aviso()
        if aviso:
            logger.warning(aviso)
        return aviso

    def _usar_claude(self, para: str, model: str | None) -> bool:
        if model is not None or not self.claude_disponible():
            return False
        return self.claude_agent if para == "agent" else self.claude_chat

    def claude_para_agente(self) -> bool:
        """Claude atenderia AHORA una llamada del agente (configurado, sin
        pausa y con presupuesto)."""
        return bool(self._usar_claude("agent", None))

    def _registrar_fallo(self, e: Exception) -> None:
        self.ultimo_error_claude = str(e)
        if isinstance(e, ClaudeError) and e.es_rechazo:
            # Claude declinó solo esta petición: la contesta Ollama y Claude
            # sigue disponible para la siguiente.
            pausa = 0
        elif isinstance(e, ClaudeError) and e.status == 400 and not e.sin_credito_o_key:
            # Petición mal formada: es un bug nuestro, no de la red. Se usa
            # Ollama para ESTE turno pero no se pausa Claude, para que el
            # error siga viéndose en el log en vez de esconderse.
            pausa = 0
        elif isinstance(e, ClaudeError) and e.sin_credito_o_key:
            pausa = PAUSA_LARGA_S
        else:
            pausa = PAUSA_CORTA_S
        self._pausa_hasta = time.monotonic() + pausa
        logger.warning(f"Claude falló ({e}); respondo con Ollama"
                       + (f" y pauso Claude {pausa}s" if pausa else ""))

    def estado(self) -> str:
        """Una línea para /estado y el doctor."""
        if self.claude is None:
            return "Cerebro: Ollama local (Claude desactivado o sin API key)"
        gasto = claude_usage.resumen()
        agotado = claude_usage.excedido()
        if agotado:
            vuelve = "el mes que viene" if agotado == "mensual" else "mañana"
            return (f"Cerebro: Ollama (Claude en pausa: presupuesto {agotado} "
                    f"agotado, vuelve {vuelve}) | {gasto}")
        if time.monotonic() < self._pausa_hasta:
            resta = int(self._pausa_hasta - time.monotonic())
            return (f"Cerebro: Ollama (Claude en pausa {resta}s tras un fallo: "
                    f"{self.ultimo_error_claude[:80]}) | {gasto}")
        capas = [n for n, on in (("agente", self.claude_agent),
                                 ("chat", self.claude_chat)) if on]
        return (f"Cerebro: Claude {self.claude.model} ({' + '.join(capas)}), "
                f"Ollama de respaldo | {gasto}")

    # ── interfaz OllamaClient ──────────────────────────────────────────

    def is_running(self) -> bool:
        """Hay cerebro si Ollama responde O Claude está listo."""
        return self.claude_disponible() or super().is_running()

    def model_exists(self, model_name: str) -> bool:
        if self.claude_disponible():
            return True
        return super().model_exists(model_name)

    def chat_with_tools(self, messages: list[dict], tools: list[dict],
                        model: str | None = None) -> dict:
        t0 = time.perf_counter()
        if self._usar_claude("agent", model):
            try:
                # El prompt del agente lleva ejemplos pensados para el modelo
                # local; a Claude se le da su variante (ver agent/prompts.py).
                from jarvis_local.agent.prompts import para_claude
                msg = self.claude.chat_with_tools(para_claude(messages), tools)
                self.ultimo_proveedor = "claude"
                self._anotar("claude", t0, para="agent")
                return msg
            except Exception as e:
                self._registrar_fallo(e)
        self.ultimo_proveedor = "ollama"
        t0 = time.perf_counter()
        msg = super().chat_with_tools(messages, tools, model=model)
        self._anotar("ollama", t0, model, para="agent")
        return msg

    def chat(self, messages: list[dict], model: str | None = None,
             stream: bool = False) -> str | Iterator[str]:
        t0 = time.perf_counter()
        if self._usar_claude("chat", model):
            if stream:
                return self._stream_con_respaldo(messages)
            try:
                texto = self.claude.chat(messages)
                self.ultimo_proveedor = "claude"
                self._anotar("claude", t0)
                return texto
            except Exception as e:
                self._registrar_fallo(e)
        self.ultimo_proveedor = "ollama"
        if stream:
            return self._stream_ollama(messages, model)
        t0 = time.perf_counter()
        texto = super().chat(messages, model=model, stream=False)
        self._anotar("ollama", t0, model)
        return texto

    def _stream_ollama(self, messages: list[dict],
                       model: str | None = None) -> Iterator[str]:
        """Stream de Ollama. Si Claude acaba de pausarse por presupuesto, lo
        primero que se emite (y se dice por voz) es el aviso, una sola vez."""
        aviso = self.tomar_aviso() if model is None else ""
        if aviso:
            yield aviso + "\n\n"
        t0 = time.perf_counter()
        try:
            yield from super().chat(messages, model=model, stream=True)
        finally:
            self._anotar("ollama", t0, model)

    def _stream_con_respaldo(self, messages: list[dict]) -> Iterator[str]:
        """Stream de Claude; si falla ANTES del primer token, sigue con el
        stream de Ollama sin que el que llama note nada. Si falla a mitad de
        respuesta no se reinicia (repetiría lo ya dicho por voz)."""
        emitido = False
        t0 = time.perf_counter()
        try:
            for token in self.claude.chat(messages, stream=True):
                emitido = True
                self.ultimo_proveedor = "claude"
                yield token
            self._anotar("claude", t0)
            return
        except Exception as e:
            self._registrar_fallo(e)
            if emitido:
                self._anotar("claude", t0)
                return
        self.ultimo_proveedor = "ollama"
        yield from self._stream_ollama(messages)

    def close(self):
        if self.claude is not None:
            self.claude.close()
        super().close()


def crear_cliente() -> OllamaClient:
    """Cliente que debe usar JARVIS: híbrido si Claude está configurado."""
    return HybridClient()
