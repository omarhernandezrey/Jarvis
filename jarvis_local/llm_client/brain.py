"""
JARVIS Local - Cerebro: cliente de Claude (Anthropic) para el razonamiento.

Envía a Claude las dos capas lentas de la cascada:

  - capa 3, agente / tool calling  -> `chat_with_tools()`
  - capa 4, conversación           -> `chat()`

Las capas 1 y 2 (respuestas instantáneas y parser determinista), la voz y la
memoria NO pasan por aquí: siguen 100 % locales y funcionan sin Claude.

Si Claude no está disponible (sin API key, sin red, key inválida, crédito o
tope diario agotado, pausa tras un fallo) no hay respaldo: `chat()` devuelve
un mensaje claro («No tengo conexión con Claude, señor: ...») y
`chat_with_tools()` lanza `SinClaude` con el mismo motivo, que el agente
convierte en ese mensaje. Nunca sale una excepción cruda hacia el usuario.

Reparto Haiku/Sonnet: `necesita_razonar()` decide si el turno de chat va a
Sonnet (razonar) o a Haiku (charla y órdenes simples); el agente usa siempre
`agent_model`. `clasificar_dificultad()` solo informa (local = no hizo falta
modelo); no decide a quién se envía la petición.
"""
from __future__ import annotations

import re
import time
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass

from jarvis_local.config import get_config
from jarvis_local.llm_client import claude_usage
from jarvis_local.llm_client.claude import ClaudeClient, ClaudeError
from jarvis_local.logging_config import get_logger
from jarvis_local.ortografia import restaurar_tildes, restaurar_tildes_stream

logger = get_logger("brain")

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
# `control_pc` lo ejecuta el parser/agente y,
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


class SinClaude(RuntimeError):
    """Claude no puede atender esta petición. `motivo` es una frase corta y
    accionable («no hay API key: ...», «tope diario agotado», ...)."""

    def __init__(self, motivo: str):
        super().__init__(motivo)
        self.motivo = motivo

    @property
    def mensaje(self) -> str:
        return mensaje_sin_claude(self.motivo)


def mensaje_sin_claude(motivo: str) -> str:
    motivo = (motivo or "no pude contactarlo").strip().rstrip(".")
    return (f"No tengo conexión con Claude, señor: {motivo}. Las órdenes directas "
            "(hora, volumen, abrir aplicaciones...) siguen funcionando; para "
            "razonar necesito a Claude.")


class ClaudeBrain:
    def __init__(self, claude: ClaudeClient | None = None, usar_config: bool = True):
        cfg = get_config().get("claude") or {}
        self.claude = claude if claude is not None else (
            ClaudeClient.desde_config() if usar_config else None)
        # Por qué no hay cliente (sin key, desactivado...), para el mensaje.
        self._motivo_sin_cliente = (
            "" if self.claude is not None
            else (ClaudeClient.motivo_no_disponible() if usar_config
                  else "Claude no está configurado"))
        self.agent_top_k = int(cfg.get("agent_top_k", 8))
        # Clasificador de dificultad (solo informativo: la traza dice si el
        # turno hizo falta razonarlo o lo resolvieron las capas locales).
        self.clasificador = bool(cfg.get("clasificador", True))
        self.ruta_turno: Ruta | None = None
        self.razonar_turno = True     # sin turno iniciado: Sonnet (lo seguro)
        self._pausa_hasta = 0.0
        self.ultimo_proveedor = "ninguno"
        self.ultimo_error_claude = ""
        # True si en el turno en curso Claude no pudo atender y se devolvió el
        # mensaje de «sin Claude» (no es una respuesta que valga la pena
        # guardar en el historial).
        self.sin_claude_turno = False
        # Medición: la última llamada al modelo y todas las del turno en
        # curso (proveedor, modelo, tokens, costo y segundos).
        self.ultima_llamada: dict | None = None
        self.llamadas_turno: list[dict] = []

    # ── estado ──────────────────────────────────────────────────────────

    def claude_disponible(self) -> bool:
        return (self.claude is not None
                and time.monotonic() >= self._pausa_hasta
                and not claude_usage.excedido())

    def motivo_no_disponible(self) -> str:
        """Por qué Claude no atiende ahora ("" si está disponible)."""
        if self.claude is None:
            return self._motivo_sin_cliente or "Claude no está configurado"
        agotado = claude_usage.excedido()
        if agotado:
            vuelve = "el mes que viene" if agotado == "mensual" else "mañana"
            return f"el tope {agotado} de gasto está agotado, vuelve {vuelve}"
        if time.monotonic() < self._pausa_hasta:
            resta = int(self._pausa_hasta - time.monotonic())
            return (f"en pausa {resta}s tras un fallo "
                    f"({self.ultimo_error_claude[:90] or 'sin detalle'})")
        return ""

    def iniciar_turno(self, texto: str | None = None) -> None:
        """Empieza una petición del usuario: vacía la lista de llamadas y, si
        se pasa su texto, la clasifica y decide Haiku/Sonnet."""
        self.llamadas_turno = []
        self.ruta_turno = None
        self.sin_claude_turno = False
        self.razonar_turno = necesita_razonar(texto or "")
        logger.info("Ruteo chat: %s (%s)",
                    "razonar→model" if self.razonar_turno else "rápido→fast_model",
                    "necesita_razonar" if self.razonar_turno else "charla/dato/orden")
        if texto and self.clasificador:
            self.ruta_turno = clasificar_dificultad(texto)
            logger.info(f"Clasificador: {self.ruta_turno.cerebro} "
                        f"({self.ruta_turno.motivo})")

    @property
    def cerebro(self) -> str:
        """"nube" si Claude contestó alguna llamada del turno; "local" si lo
        resolvieron las capas deterministas sin modelo."""
        en_nube = any(ll.get("proveedor") == "claude" for ll in self.llamadas_turno)
        return NUBE if en_nube else LOCAL

    def _anotar(self, t0: float, para: str = "chat") -> None:
        """Deja constancia de una llamada al modelo para decisions/trace."""
        secs = round(time.perf_counter() - t0, 2)
        uso = getattr(self.claude, "ultimo_uso", None)
        if isinstance(uso, dict):
            llamada = {**uso, "secs": secs}
        else:
            modelo = getattr(self.claude, "agent_model" if para == "agent" else "model", "")
            llamada = {"proveedor": "claude", "modelo": str(modelo), "secs": secs}
        self.ultima_llamada = llamada
        self.llamadas_turno.append(llamada)
        logger.info(f"☁ Respondió Claude ({llamada.get('modelo', '')}, {secs}s)")

    def modelo_claude(self, para: str) -> str:
        """Agente: siempre `agent_model` (Sonnet con between_tools: sin pensar
        antes de llamar la herramienta, igual de rápido y elige mejor).
        Chat: Haiku para charla y preguntas simples; Sonnet si el turno razona."""
        if para == "agent":
            return self.claude.agent_model
        if getattr(self, "razonar_turno", True):
            return self.claude.model
        return getattr(self.claude, "fast_model", None) or self.claude.model

    def claude_para_agente(self) -> bool:
        """Claude atendería AHORA una llamada del agente (configurado, sin
        pausa y con presupuesto)."""
        return self.claude_disponible()

    def _registrar_fallo(self, e: Exception) -> None:
        self.ultimo_error_claude = str(e)
        if isinstance(e, ClaudeError) and e.es_rechazo:
            pausa = 0     # Claude declinó solo esta petición
        elif isinstance(e, ClaudeError) and e.status == 400 and not e.sin_credito_o_key:
            # Petición mal formada: bug nuestro, no de la red. No se pausa
            # Claude para que el error siga viéndose en el log.
            pausa = 0
        elif isinstance(e, ClaudeError) and e.sin_credito_o_key:
            pausa = PAUSA_LARGA_S
        else:
            pausa = PAUSA_CORTA_S
        self._pausa_hasta = time.monotonic() + pausa
        logger.warning(f"Claude falló ({e})"
                       + (f"; lo pauso {pausa}s" if pausa else ""))

    def estado(self) -> str:
        """Una línea para /estado y el doctor."""
        gasto = claude_usage.resumen()
        motivo = self.motivo_no_disponible()
        if motivo:
            return f"Cerebro: SIN Claude ({motivo}) | {gasto}"
        return (f"Cerebro: Claude {self.claude.model} "
                f"(rápido {self.claude.fast_model}, agente {self.claude.agent_model}) "
                f"| {gasto}")

    # ── interfaz del cliente ───────────────────────────────────────────

    def _sin_claude(self, motivo: str) -> SinClaude:
        self.sin_claude_turno = True
        self.ultimo_proveedor = "ninguno"
        return SinClaude(motivo)

    def chat_with_tools(self, messages: list[dict], tools: list[dict],
                        model: str | None = None) -> dict:
        """Mensaje del asistente (con `tool_calls` si pidió herramientas).
        Lanza `SinClaude` si Claude no puede atender: el agente lo captura."""
        if not self.claude_disponible():
            raise self._sin_claude(self.motivo_no_disponible())
        t0 = time.perf_counter()
        try:
            msg = self.claude.chat_with_tools(messages, tools,
                                              model=model or self.modelo_claude("agent"))
        except Exception as e:
            self._registrar_fallo(e)
            raise self._sin_claude(str(e)) from e
        self.ultimo_proveedor = "claude"
        self._anotar(t0, para="agent")
        # El texto del agente llega al usuario (aclaraciones, negativas). En
        # vivo, también Sonnet abrió con «Senor, ¿desea…?» en ese modo. Los
        # argumentos de las herramientas no se tocan.
        if isinstance(msg, dict) and isinstance(msg.get("content"), str):
            msg = {**msg, "content": restaurar_tildes(msg["content"])}
        return msg

    def chat(self, messages: list[dict], model: str | None = None,
             stream: bool = False) -> str | Iterator[str]:
        """Respuesta de Claude. Sin Claude devuelve el mensaje de «sin Claude»
        (texto, o un stream de un solo trozo): nunca lanza por eso."""
        if not self.claude_disponible():
            return self._respuesta_sin_claude(self.motivo_no_disponible(), stream)
        modelo = model or self.modelo_claude("chat")
        if stream:
            tokens = self._stream(messages, modelo)
            return restaurar_tildes_stream(tokens) if _omite_tildes(modelo) else tokens
        t0 = time.perf_counter()
        try:
            texto = self.claude.chat(messages, model=modelo)
        except Exception as e:
            self._registrar_fallo(e)
            return self._respuesta_sin_claude(str(e), stream=False)
        self.ultimo_proveedor = "claude"
        self._anotar(t0)
        return restaurar_tildes(texto) if _omite_tildes(modelo) else texto

    def _respuesta_sin_claude(self, motivo: str, stream: bool) -> str | Iterator[str]:
        texto = self._sin_claude(motivo).mensaje
        if not stream:
            return texto
        return iter([texto])

    def _stream(self, messages: list[dict], model: str | None) -> Iterator[str]:
        """Stream de Claude. Si falla ANTES del primer token se emite el
        mensaje de «sin Claude»; si falla a mitad no se repite lo ya dicho."""
        emitido = False
        t0 = time.perf_counter()
        try:
            for token in self.claude.chat(messages, model=model or self.modelo_claude("chat"),
                                          stream=True):
                emitido = True
                self.ultimo_proveedor = "claude"
                yield token
            self._anotar(t0)
        except Exception as e:
            self._registrar_fallo(e)
            if emitido:
                self._anotar(t0)
                return
            yield self._sin_claude(str(e)).mensaje

    def close(self):
        if self.claude is not None:
            self.claude.close()


def _omite_tildes(modelo: str) -> bool:
    """Haiku escribe «senor», «sesion»... aunque el prompt tenga tildes
    (medido 2026-12-07: 12 de 12); Sonnet no. Ver `jarvis_local.ortografia`."""
    return str(modelo).startswith("claude-haiku-")


def crear_cliente() -> ClaudeBrain:
    """Cliente que debe usar JARVIS."""
    return ClaudeBrain()
