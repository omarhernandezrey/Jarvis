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

Clasificador de dificultad (`clasificar_dificultad`): aunque Claude esté
disponible, lo rápido y privado se queda en Ollama (hora, fecha, abrir apps,
control del PC, recordatorios, charla corta) y a Claude solo va lo que pide
razonar, programar, analizar, mirar la pantalla o planificar. Son reglas, sin
modelo; ante la duda decide Claude. `Jarvis.chat()` lo activa pasando el
texto del usuario a `iniciar_turno(texto)`; sin texto no se clasifica.
"""
from __future__ import annotations

import re
import time
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass

from jarvis_local.config import get_config
from jarvis_local.logging_config import get_logger
from jarvis_local.ollama_client import claude_usage
from jarvis_local.ollama_client.claude import ClaudeClient, ClaudeError
from jarvis_local.ollama_client.client import OllamaClient

logger = get_logger("hybrid_client")

PAUSA_CORTA_S = 120      # fallo transitorio: red, 5xx, 429, timeout
PAUSA_LARGA_S = 3600     # key inválida o crédito/límite de gasto agotado

LOCAL = "local"
NUBE = "nube"


@dataclass(frozen=True)
class Ruta:
    """Decisión del clasificador: qué cerebro atiende el turno y por qué."""
    cerebro: str   # LOCAL | NUBE
    motivo: str


# Intents del parser que, aun reconocidos, son trabajo de la nube: mirar la
# pantalla (visión) y armar el plan del día.
_INTENTS_DE_NUBE = frozenset({"see_screen", "prepare_day"})

_RE_VISION = re.compile(
    r"\bque\s+(?:ves|hay|dice|sale|aparece|error\w*|fallo|problema)\b.*"
    r"\b(?:pantalla|imagen|foto|ventana)\b"
    r"|\b(?:mira|ve|lee|revisa|describe|analiza)(?:me)?\s+"
    r"(?:la|mi|esta|lo\s+que\s+hay\s+en\s+(?:la|mi))\s+(?:pantalla|imagen|foto)\b"
    r"|\ben\s+(?:la|mi)\s+pantalla\b")
_RE_PROGRAMAR = re.compile(
    r"\bprograma(?:r|me)?\s+(?:un|una|el|la|este|esta)?\s*"
    r"(?:script|funcion|codigo|clase|app\w*|bot|pagina|web|juego|api)\b"
    r"|\b(?:codigo|script|funcion|algoritmo|bug|depura\w*|debug\w*|refactor\w*"
    r"|python|javascript|typescript|java|rust|sql|html|css|regex|bash"
    r"|compila\w*|traceback|stack\s?trace|excepcion|pull\s+request|commit"
    r"|endpoint|base\s+de\s+datos)\b")
_RE_PLANES = re.compile(
    r"\b(?:plan|planes|planifica\w*|planea\w*|estrategia|cronograma|itinerario"
    r"|hoja\s+de\s+ruta|paso\s+a\s+paso|bloques?\s+horarios?)\b"
    r"|\b(?:prepara|organiza)(?:me)?\s+(?:me\s+)?(?:el|mi|la)\s+(?:dia|semana|agenda)\b")
_RE_RAZONAR = re.compile(
    r"\b(?:por\s+que|explica\w*|analiza\w*|analisis|compara\w*|diferencias?\s+entre"
    r"|razona\w*|argument\w*|demuestr\w*|evalua\w*|ventajas|desventajas"
    r"|pros\s+y\s+contras|que\s+opinas|que\s+piensas|recomiend\w*|aconsej\w*"
    r"|conviene|deberia|como\s+funciona|como\s+puedo|como\s+hago|resum\w*"
    r"|redacta\w*|traduce\w*|corrige\w*|ensename|ayudame\s+a"
    r"|escribe(?:me)?\s+(?:un|una)\b)")
_REGLAS_NUBE = (("vision", _RE_VISION), ("programar", _RE_PROGRAMAR),
                ("plan", _RE_PLANES), ("razonar", _RE_RAZONAR))

_RE_HORA_FECHA = re.compile(
    r"\b(?:que\s+horas?|la\s+hora|que\s+dia|que\s+fecha|fecha\s+de\s+hoy)\b")
_RE_APPS = re.compile(
    r"^(?:por\s+favor\s+)?(?:abre|abrir|abreme|cierra|cerrar|cierrame|lanza"
    r"|inicia|ejecuta)\b")
PIDE_ANALISIS = re.compile(
    r"\b(?:diagnostic\w*|analiz\w*|que\s+(?:ves|opinas|harias|hago|pasa|significa)|dime\s+que\s+ves|"
    r"por\s+que|explic\w*|interpret\w*|compara\w*|recomien\w*|deberia|conviene)\b",
    re.IGNORECASE)

# Qué pide pensar de verdad (Sonnet) frente a charla u orden simple (Haiku).
_RE_RAZONAR = re.compile(
    r"\b(?:como\s+(?:funciona|hago|hacer|puedo|se\s+hace|resuelvo|calculo)|"
    r"calcul\w*|cuanto\s+(?:es|da|son|cuesta|tarda|falta)|resuelve|resolver|"
    r"plan\w*|organiza\w*|decid\w*|eleg\w*|elij\w*|"
    r"escrib\w*|redact\w*|resum\w*|traduc\w*|corrig\w*|"
    r"codigo|programa(?:r|cion)|funcion|script|algoritmo|"
    r"poema|cuento|historia|ensayo|"
    r"ventajas|desventajas|diferencia\w*|mejor\s+opcion|pros|contras|"
    r"paso\s+a\s+paso|en\s+detalle|razona\w*|piensa|logica|acertijo|"
    r"problema|error|falla\w*|bug|"
    r"dime\s+si|si\s+(?:llevo|debo|necesito|tengo|hace|va|esta|hay|me\s+conviene))\b")
_RAZONAR_MIN_PALABRAS = 14


def necesita_razonar(texto: str) -> bool:
    """True si el turno merece Sonnet (pensar); False = Haiku (rápido).

    Charla, preguntas de dato («capital de Mongolia») y órdenes simples
    («pon música de Shakira») salen bien con Haiku en ~1 s. Análisis,
    cálculos, planes, comparaciones, código, condiciones y frases largas
    van a Sonnet. Ante la duda (vacío), Sonnet."""
    if not texto:
        return True
    n = _normalizar(texto)
    if PIDE_ANALISIS.search(n) or _RE_RAZONAR.search(n):
        return True
    if len(n.split()) >= _RAZONAR_MIN_PALABRAS:
        return True
    try:
        from jarvis_local.intent.parser import es_compuesta
        return bool(es_compuesta(texto))
    except Exception:
        return False


_RE_CONTROL_PC = re.compile(
    r"\b(?:volumen|brillo|wifi|bluetooth|silencia\w*|mute|apaga\w*|reinicia\w*"
    r"|suspende\w*|bloquea\w*|ventanas?|escritorio|captura\s+de\s+pantalla"
    r"|pantallazo|portapapeles|bateria|musica|cancion|spotify)\b")
_RE_RECORDATORIOS = re.compile(
    r"\b(?:recuerdame|recordatorios?|alarmas?|temporizador|avisame)\b")
# `control_pc` ya no manda el turno entero al 3B: lo ejecuta el parser/agente y,
# si llega aquí, es una frase que hay que razonar (va a la nube).
_REGLAS_LOCAL = (("hora_fecha", _RE_HORA_FECHA), ("abrir_apps", _RE_APPS),
                 ("recordatorios", _RE_RECORDATORIOS))
_LOCAL_MAX_PALABRAS = 10   # una frase larga nunca es «solo» hora/apps/recordatorio

# Charla corta: frase breve Y de trato social. Una pregunta breve sobre el
# mundo ("capital de Mongolia") NO es charla: es duda, y va a Claude.
_CHARLA_MAX_PALABRAS = 2
_RE_CHARLA = re.compile(
    r"\b(?:hola|buenas|buenos\s+dias|gracias|chao|adios|hasta\s+luego"
    r"|como\s+estas|como\s+te\s+va|como\s+te\s+sientes|como\s+vas|que\s+haces"
    r"|que\s+tal|estas\s+ahi|me\s+aburro|chiste|cuentame\s+algo|te\s+quiero"
    r"|buen\s+trabajo|jaja\w*|vale|listo|de\s+nada|genial|perfecto)\b")


def _normalizar(texto: str) -> str:
    sin = unicodedata.normalize("NFD", (texto or "").lower())
    sin = "".join(c for c in sin if unicodedata.category(c) != "Mn")
    return re.sub(r"\s+", " ", re.sub(r"[¿?¡!.,;:]", " ", sin)).strip()


_RE_Y = re.compile(r"\s(?:y|e|pero|ademas|tambien)\s")


def clasificar_dificultad(texto: str) -> Ruta:
    """Reglas (sin modelo) que deciden el cerebro de una petición.

    Orden, el mismo de la cascada de `Jarvis.chat()`:
      1. Compuesta (condición o cálculo sobre otro resultado) -> nube.
      2. La resuelve `fast_response` o el parser de intents -> local
         (salvo visión y plan del día, que son de la nube).
      3. Pide ver la pantalla, programar, planificar o razonar -> nube.
      4. Hora/fecha, apps, control del PC, recordatorios, charla corta -> local.
      5. Duda -> nube.
    """
    m = _normalizar(texto)
    if not m:
        return Ruta(LOCAL, "vacio")
    try:
        from jarvis_local.fast_response import fast_respond
        from jarvis_local.intent.parser import (
            dividir_acciones,
            es_compuesta,
            parse_intent,
        )
        if es_compuesta(texto):
            return Ruta(NUBE, "compuesta")
        # Varias acciones en una frase: basta una difícil para ir a la nube.
        partes = dividir_acciones(texto)
        if len(partes) > 1:
            rutas = [clasificar_dificultad(parte) for parte in partes]
            dificil = next((r for r in rutas if r.cerebro == NUBE), None)
            return dificil or Ruta(LOCAL, "multi_accion_simple")
        if fast_respond(texto) is not None:
            return Ruta(LOCAL, "respuesta_rapida")
        intent = parse_intent(texto)
        if intent.kind.startswith("tool_") and intent.tool:
            if PIDE_ANALISIS.search(m):
                return Ruta(NUBE, f"analisis:{intent.tool}")
            if intent.tool in _INTENTS_DE_NUBE:
                return Ruta(NUBE, f"intent:{intent.tool}")
            # "abre chrome y explícame qué es una API": la acción es local,
            # pero la otra mitad hay que razonarla.
            if intent.tool != "set_reminder" and _RE_Y.search(m):
                for motivo, patron in _REGLAS_NUBE:
                    if patron.search(m):
                        return Ruta(NUBE, f"mixta:{motivo}")
            return Ruta(LOCAL, f"intent:{intent.tool}")
        if intent.kind == "unsupported":
            return Ruta(LOCAL, "rechazo_local")
    except Exception as e:  # una regla rota no puede dejar a JARVIS sin cerebro
        logger.warning(f"Clasificador: fallaron las reglas rápidas ({e})")
    for motivo, patron in _REGLAS_NUBE:
        if patron.search(m):
            return Ruta(NUBE, motivo)
    for motivo, patron in _REGLAS_LOCAL:
        if patron.search(m) and len(m.split()) <= _LOCAL_MAX_PALABRAS:
            return Ruta(LOCAL, motivo)
    if len(m.split()) <= _CHARLA_MAX_PALABRAS and _RE_CHARLA.search(m):
        return Ruta(LOCAL, "charla_corta")
    return Ruta(NUBE, "duda")


AVISO_FALLO_CADA_S = 600


class HybridClient(OllamaClient):
    def __init__(self, host: str | None = None, timeout: int | None = None,
                 claude: ClaudeClient | None = None, usar_config: bool = True):
        super().__init__(host=host, timeout=timeout)
        self._aviso_fallo = ""
        self._sin_aviso_hasta = 0.0
        cfg = get_config().get("claude") or {}
        self.claude = claude if claude is not None else (
            ClaudeClient.desde_config() if usar_config else None)
        self.claude_chat = bool(cfg.get("chat", True))
        self.claude_agent = bool(cfg.get("agent", True))
        self.agent_top_k = int(cfg.get("agent_top_k", 8))
        # Clasificador de dificultad: con `claude.clasificador: false` todo lo
        # que llegue al modelo va a Claude, como antes.
        self.clasificador = bool(cfg.get("clasificador", True))
        self.ruta_turno: Ruta | None = None
        self.razonar_turno = True     # sin turno iniciado: Sonnet (lo seguro)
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

    def iniciar_turno(self, texto: str | None = None) -> None:
        """Empieza una petición del usuario: vacía la lista de llamadas y, si
        se pasa su texto, decide qué cerebro la atiende. Sin texto (o sin
        Claude) no se clasifica y rige el comportamiento de siempre."""
        self.llamadas_turno = []
        self.ruta_turno = None
        self.razonar_turno = necesita_razonar(texto or "")
        if texto and self.clasificador and self.claude is not None:
            self.ruta_turno = clasificar_dificultad(texto)
            logger.info(f"Clasificador: {self.ruta_turno.cerebro} "
                        f"({self.ruta_turno.motivo})")

    @property
    def cerebro(self) -> str:
        """Quién respondió en el turno en curso: "nube" si Claude contestó
        alguna llamada, "local" si fue Ollama o no hizo falta ningún modelo."""
        en_nube = any(ll.get("proveedor") == "claude" for ll in self.llamadas_turno)
        return NUBE if en_nube else LOCAL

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
        if proveedor == "claude":
            logger.info(f"☁ Respondió Claude ({llamada.get('modelo', '')}, {secs}s)")

    def tomar_aviso(self) -> str:
        """Aviso de presupuesto agotado, una sola vez por periodo ("" si no)."""
        if self.claude is None:
            return ""
        aviso = claude_usage.tomar_aviso()
        if not aviso and self._aviso_fallo:
            aviso, self._aviso_fallo = self._aviso_fallo, ""
        if aviso:
            logger.warning(aviso)
        return aviso

    def modelo_claude(self, para: str) -> str:
        """Agente: siempre `agent_model` (Sonnet con between_tools: sin pensar
        antes de llamar la herramienta, igual de rápido y elige mejor; medido:
        con Haiku «se me antoja escuchar música» acababa en charla).
        Chat: Haiku para charla y preguntas simples; Sonnet si el turno razona."""
        if para == "agent":
            return self.claude.agent_model
        if getattr(self, "razonar_turno", True):
            return self.claude.model
        return getattr(self.claude, "fast_model", None) or self.claude.model

    def _usar_claude(self, para: str, model: str | None) -> bool:
        if model is not None or not self.claude_disponible():
            return False
        if para != "agent" and self.ruta_turno is not None and self.ruta_turno.cerebro == LOCAL:
            # El clasificador lo dejó en Ollama: rápido y privado. Solo para
            # CONVERSAR: elegir herramientas nunca lo hace el 3B si Claude
            # está disponible (medido: ponía YouTube al pedir un diagnóstico).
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
        ahora = time.monotonic()
        if not (isinstance(e, ClaudeError) and e.es_rechazo) and ahora >= self._sin_aviso_hasta:
            # Caer al 3B sin decirlo engaña: se avisa (una vez cada 10 min).
            self._aviso_fallo = ("No logro contactar a mi cerebro principal, señor; respondo con el "
                                 "modelo local y razonare menos.")
            self._sin_aviso_hasta = ahora + AVISO_FALLO_CADA_S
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
                msg = self.claude.chat_with_tools(para_claude(messages), tools,
                                                  model=self.modelo_claude("agent"))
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
                texto = self.claude.chat(messages, model=self.modelo_claude("chat"))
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
            for token in self.claude.chat(messages, model=self.modelo_claude("chat"),
                                          stream=True):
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
