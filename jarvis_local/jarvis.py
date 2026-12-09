"""
JARVIS Local - Orquestador (Fase 1: Solo Chat)
Coordina la conversacion entre el usuario y Claude.
En Fase 1, el modelo SOLO conversa. Sin herramientas.
"""
import re
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from jarvis_local import observability
from jarvis_local.config import BASE_DIR, get_config
from jarvis_local.fast_response import fast_respond
from jarvis_local.intent.entrada import NOTA_VOZ_DUDOSA, TEXTO, CalidadEntrada
from jarvis_local.llm_client.brain import PIDE_ANALISIS, crear_cliente
from jarvis_local.memory.history import ConversationHistory
from jarvis_local.memory_context.session import SessionMemoryContext
from jarvis_local.safety.logger import logger
from jarvis_local.safety.secrets import redact_secrets
from jarvis_local.storage.history import HistoryStore
from jarvis_local.tools import catalog as _catalog

_EXACT_TRIGGERS = [
    "responde solamente",
    "responde solo",
    "di solamente",
    "di solo",
    "dime solamente",
    "dime solo",
    "contesta solamente",
    "contesta solo",
]

_PIDE_RAZONAR_EL_ATAJO = re.compile(
    r"^(?:si|cuando|cuanto|cuantos|cuantas|cual|cuales|que|quien|como|donde|por\s+que|cuanta)\b|\?\s*$"
    # «di solo la capital de francia», «responde solo con un número cuánto es
    # 7 por 8»: piden un DATO en forma breve, no repetir ese texto.
    r"|^(?:con|en)\s+(?:un|una)\s+(?:n[uú]mero|palabra|frase|l[ií]nea|cifra)\b"
    r"|^(?:el|la|los|las)\s+(?:capital|resultado|respuesta|nombre|n[uú]mero|valor|precio|"
    r"total|suma|ra[ií]z|fecha|a[nñ]o|significado|autor|poblaci[oó]n)\b",
    re.IGNORECASE)


_QUOTE_PAIRS = [('"', '"'), ("'", "'"), ("\u201c", "\u201d"), ("\u2018", "\u2019"), ("\u00ab", "\u00bb")]
_TRAILING_PUNCT = ".!?\u00a1\u00bf"


# =============================================================================
# CATÁLOGO DE HERRAMIENTAS
# =============================================================================
# Fuente única de verdad: jarvis_local/tools/catalog.py (PLAN_EJECUCION FASE B).
# Estos tres dicts (que consume la RUTA DEL PARSER, más abajo en
# _execute_tool_read / _execute_tool_write / _create_tool_plan) se DERIVAN del
# catálogo: cada clave es un intent que emite intent/parser.py y su valor el
# ejecutor real, ya con la traducción de argumentos hecha. Antes eran literales
# aquí y divergían de agent/registry.py; ahora los dos catálogos salen del mismo
# sitio. Dar de alta una herramienta = un ToolContract en catalog.py.
_READ_TOOLS: dict[str, Callable[[dict], Any]] = _catalog.read_tools()
_WRITE_TOOLS: dict[str, Callable[[dict], Any]] = _catalog.write_tools()
_PLAN_TOOLS: dict[str, Callable[[dict], Any]] = _catalog.plan_tools()


def _ahora():
    """Reloj inyectable (los tests lo fijan)."""
    from datetime import datetime
    return datetime.now()


def _prefijo_fecha_hora() -> str:
    """«[Fecha y hora actuales: domingo 6 de diciembre de 2026, 18:02]»."""
    from jarvis_local.fast_response import _DIAS, _MESES
    a = _ahora()
    return (f"[Fecha y hora actuales: {_DIAS[a.weekday()]} {a.day} de "
            f"{_MESES[a.month - 1]} de {a.year}, {a.strftime('%H:%M')}]")


def _exact_response(message: str) -> str | None:
    m = " ".join(message.strip().split())
    m_lower = m.lower()
    for trigger in _EXACT_TRIGGERS:
        idx = m_lower.find(trigger)
        if idx == -1:
            continue
        after = m[idx + len(trigger):].strip().lstrip(":,;- ").strip()
        if not after:
            return None
        entrecomillado = False
        for left, right in _QUOTE_PAIRS:
            if after.startswith(left) and after.endswith(right):
                after = after[1:-1]
                entrecomillado = True
                break
        if not entrecomillado and len(after.split()) >= 3 and _PIDE_RAZONAR_EL_ATAJO.search(after):
            # «responde solo si debo llevar paraguas»: es una pregunta, no un texto
            # literal; la contesta el modelo (con la restricción de brevedad).
            return None
        while after and after[-1] in _TRAILING_PUNCT:
            after = after[:-1]
        after = after.strip()
        if after:
            return after
        return None
    return None


def _mc_test():
    """Helper para tests: crea Jarvis con cliente mockeado (sin llamar a Claude)."""
    from unittest.mock import MagicMock

    j = Jarvis()
    mc = MagicMock()
    mc.chat = MagicMock(return_value=iter([]))
    j.client = mc
    return j, mc


def _record_exchange(jarvis_instance, message: str, result: str, instruction: str = "",
                     ejecutada: bool = False):
    """Registra un intercambio usuario-asistente en historial, persistencia y logs.

    `ejecutada`: la herramienta `instruction` SE EJECUTÓ y `result` es su
    salida. Solo entonces se marca en el historial (ver
    `loop._historial_para_agente`); un plan pendiente o un error no."""
    herramienta = (instruction or None) if ejecutada else None
    jarvis_instance.history.add_user(message)
    jarvis_instance.history.add_assistant(result, herramienta=herramienta)
    jarvis_instance._persist_message("user", message)
    jarvis_instance._persist_message("assistant", result, herramienta=herramienta)
    if instruction:
        logger.log_action(instruction=instruction, result=result[:150])


def _parser_la_resolveria(message: str) -> bool:
    """¿La resolvería `_parse_and_execute` sin bajar al agente, con Claude
    disponible? Solo parsea: no ejecuta nada. Refleja sus `return None`."""
    from jarvis_local.intent.parser import parse_intent
    intent = parse_intent(message)
    if intent.kind == "chat":
        return (intent.reason or "").startswith(("Prohibición", "Prohibicion"))
    if intent.kind == "tool_read" and PIDE_ANALISIS.search(message):
        return False
    if intent.kind == "ambiguous":
        return bool(intent.terminal)
    return True


def _parse_and_execute(message: str, jarvis_instance,
                       dudosa: bool = False) -> str | None:
    """Parsea intencion y ejecuta herramienta si aplica. Retorna respuesta o None.

    `dudosa`: el texto es una transcripción de voz de confianza baja y no hay
    Claude que la interprete. Una regla que ejecutaría algo NO se ejecuta:
    se le pide al usuario que confirme lo que se entendió (PLAN_CEREBRO D2).
    """
    from jarvis_local.intent.parser import parse_intent
    intent = parse_intent(message)

    if dudosa and intent.kind in ("tool_execute", "tool_plan"):
        respuesta = (f"No estoy seguro de haberle oído bien, señor: entendí "
                     f"«{message.strip()}». ¿Es eso lo que quiere? Repítalo, por favor.")
        _record_exchange(jarvis_instance, message, respuesta)
        return respuesta

    if intent.kind == "chat":
        if (intent.reason or "").startswith(("Prohibición", "Prohibicion")):
            # «no abras chrome»: nada que decidir. Si bajara al agente y Claude
            # no estuviera (tope diario), el 3B podía ejecutar una acción.
            respuesta = "Entendido, señor. No lo hare."
            _record_exchange(jarvis_instance, message, respuesta)
            return respuesta
        return None

    if intent.kind == "tool_read" and PIDE_ANALISIS.search(message):
        # «revisa el estado y dime qué harías»: el dato crudo no responde; lo
        # interpreta el agente con Claude.
        return None

    if intent.kind == "tool_read":
        jarvis_instance.last_tool_name = intent.tool
        jarvis_instance.last_tool_ok = True
        try:
            result = _execute_tool_read(intent.tool, intent.arguments)
            _record_exchange(jarvis_instance, message, result, intent.tool, ejecutada=True)
            return result
        except Exception as e:
            jarvis_instance.last_tool_ok = False
            logger.log_error("intent_tool_read", str(e))
            error_msg = f"No pude ejecutar '{intent.tool}': {e}"
            _record_exchange(jarvis_instance, message, error_msg, intent.tool)
            return error_msg

    if intent.kind == "tool_execute":
        jarvis_instance.last_tool_name = intent.tool
        jarvis_instance.last_tool_ok = True
        try:
            result = _execute_tool_write(intent.tool, intent.arguments)
            _record_exchange(jarvis_instance, message, result, intent.tool, ejecutada=True)
            return result
        except Exception as e:
            jarvis_instance.last_tool_ok = False
            logger.log_error("intent_tool_execute", str(e))
            error_msg = f"No pude ejecutar '{intent.tool}': {e}"
            _record_exchange(jarvis_instance, message, error_msg, intent.tool)
            return error_msg

    if intent.kind == "tool_plan":
        jarvis_instance.last_tool_name = intent.tool
        jarvis_instance.last_tool_ok = True
        try:
            plan_msg = _create_tool_plan(intent.tool, intent.arguments, intent.reason)
            _record_exchange(jarvis_instance, message, plan_msg, intent.tool)
            return plan_msg
        except Exception as e:
            jarvis_instance.last_tool_ok = False
            logger.log_error("intent_tool_plan", str(e))
            error_msg = f"No pude planificar '{intent.tool}': {e}"
            _record_exchange(jarvis_instance, message, error_msg, intent.tool)
            return error_msg

    if intent.kind == "ambiguous":
        _interpreta = getattr(jarvis_instance, "_claude_interpreta", None)
        if not intent.terminal and callable(_interpreta) and _interpreta():
            # PLAN_CEREBRO D1: la regla NO resolvió la frase («abre el
            # volumen» -> «¿qué aplicación?» sin que nadie la entendiera). Con
            # Claude disponible, la interpreta él con el contexto; la
            # aclaración local queda solo para cuando no hay Claude.
            jarvis_instance._pista_parser = intent.reason or "ambigua"
            return None
        clarification = intent.clarification or "No entendí bien. ¿Puedes ser más específico?"
        _record_exchange(jarvis_instance, message, clarification)
        return clarification

    if intent.kind == "unsupported":
        reason = intent.reason or "Esa acción no está disponible."
        _record_exchange(jarvis_instance, message, reason)
        return reason

    return None


def _execute_tool_read(tool: str, args: dict) -> str:
    """Ejecuta una herramienta de lectura usando el registry."""
    from jarvis_local.tools._utils import describe_outcome
    fn = _READ_TOOLS.get(tool)
    if fn is None:
        return f"Herramienta de lectura no encontrada: {tool}"
    from jarvis_local import actividad
    actividad.inicio(tool)
    ok = False
    try:
        resultado = fn(args)
        ok = actividad.ok_de_plan(resultado) if hasattr(resultado, "status") else True
    finally:
        actividad.fin(tool, ok, None)
    return describe_outcome(resultado, tool=tool)


# Misma instrucción por las dos rutas (parser y agente): sin ella el usuario
# veía «Estado: planned» y no sabía cómo seguir (banco TD2, PLAN_CEREBRO §5.10).
_INSTRUCCION_CONFIRMAR = "\n\nEscribe /confirmar para ejecutar o /cancelar."


def _create_tool_plan(tool: str, args: dict, reason: str) -> str:
    """Crea un plan de ejecución para una herramienta de escritura."""
    from jarvis_local.safety.policy import ActionStatus, policy
    from jarvis_local.tools._utils import describe_outcome
    fn = _PLAN_TOOLS.get(tool)
    if fn is None:
        return f"No pude planificar '{tool}'."
    plan = fn(args)
    if not plan:
        return f"No pude planificar '{tool}'."
    # Un plan que NO quedó pendiente (BLOCKED por E1/E2, ERROR, o ya resuelto)
    # no lleva "Escribe /confirmar": no hay nada que confirmar.
    if getattr(plan, "status", None) not in (ActionStatus.PLANNED, ActionStatus.CONFIRMED):
        from jarvis_local.safety.audit import audit
        if hasattr(plan, "status"):
            audit.record_plan(plan, source="parser", tool_name=tool)
        return describe_outcome(plan, tool=tool)
    policy.pending_plan = plan
    return str(plan) + _INSTRUCCION_CONFIRMAR


def _execute_tool_write(tool: str, args: dict) -> str:
    """Ejecuta una herramienta de escritura usando el registry."""
    from jarvis_local.tools._utils import describe_outcome
    fn = _WRITE_TOOLS.get(tool)
    if fn is None:
        return f"No pude ejecutar '{tool}': herramienta no encontrada."
    from jarvis_local import actividad
    actividad.inicio(tool)
    ok, verificado, comprobado = False, None, False
    try:
        plan = fn(args)
        if plan is not None:
            ok = actividad.ok_de_plan(plan)
            verificado = actividad.verificado_de(plan)
            comprobado = actividad.comprobado_de(plan)
    finally:
        actividad.fin(tool, ok, verificado, comprobado)
    if plan is None:
        return f"No pude ejecutar '{tool}': la herramienta no devolvió nada."
    # D2: auditoría append-only. record_plan filtra por riesgo (solo
    # escritura/destructivo/sistema) y redacta secretos antes de escribir.
    if hasattr(plan, "status"):
        from jarvis_local.safety.audit import audit
        audit.record_plan(plan, source="parser", tool_name=tool)
    return describe_outcome(plan, tool=tool)


def _llamadas_del_turno(client) -> list[dict] | None:
    """Llamadas al modelo de la petición en curso, si el cliente las mide."""
    llamadas = getattr(client, "llamadas_turno", None)
    return list(llamadas) if isinstance(llamadas, list) and llamadas else None


def _load_system_prompt() -> str:
    """Carga el system prompt desde archivo externo, con fallback inline."""
    try:
        prompt_path = Path(__file__).parent / "prompts" / "system.txt"
        return prompt_path.read_text(encoding="utf-8").strip()
    except Exception:
        # Fallback si el archivo no existe
        return """Eres JARVIS, el asistente de IA personal de Omar.
Hablas formalmente, llamando al usuario "señor" o "señor Omar".
Respuestas concisas (2-3 oraciones máximo).
Si no puedes hacer algo, dilo con calma y ofrece alternativas."""


SYSTEM_PROMPT = _load_system_prompt()


class Jarvis:
    def __init__(self):
        self.cfg = get_config()
        # Claude (API key + claude.enabled) razona en el agente y el chat. Sin
        # Claude las capas deterministas siguen y el chat dice por qué falta.
        self.client = crear_cliente()
        self.history = ConversationHistory()
        self.store = HistoryStore(BASE_DIR / "data")
        self.memory_context = SessionMemoryContext()
        # Agente con tool calling (Fase 6). Se puede apagar en config.yaml
        # (agent.enabled: false) para volver al comportamiento por parser.
        self.agent_enabled = self.cfg.get("agent", {}).get("enabled", True)
        self.auto_recall = self._build_recall()
        # Fase 2: perfil + diario de conversaciones. None si está apagada
        # (config memory.perfil: false o JARVIS_NO_MEMORIA_PERSISTENTE=1).
        self.memoria = self._build_memoria()
        # Si se asigna una funcion de TTS, las respuestas del chat se hablan
        # por frases mientras el modelo genera (ver voice/streaming.py).
        # El CLI la conecta cuando /voz esta en ON.
        self.speak_fn: Callable[[str], None] | None = None
        # True si la ultima respuesta ya se hablo durante el streaming: evita
        # que la interfaz la vuelva a pronunciar al terminar.
        self.spoke_last_response = False
        # Que rama de la cascada respondio el ultimo chat(): "exact" | "fast" |
        # "tool" (parser/agente, sincrono) | "llm" (streaming). Lo lee la vista
        # (HUD) para mostrar el estado "executing" cuando de verdad se ejecuto
        # una herramienta, en vez de inventar una animacion sin dato real.
        self.last_reply_kind: str = "llm"
        # Nombre real de la herramienta que resolvió el último turno (o de
        # las varias que usó el agente, unidas por coma). "" si el turno no
        # pasó por ninguna herramienta — lo lee el HUD para la tarjeta viva
        # de actividad; nunca se inventa un nombre.
        self.last_tool_name: str = ""
        # True salvo que la herramienta del último turno haya lanzado una
        # excepción real (se captura en _parse_and_execute) — el HUD lo usa
        # para el color de la tarjeta de actividad. No cubre un fallo
        # "lógico" que la herramienta reporta como texto (p. ej. "no
        # encontrado") sin lanzar excepción: eso queda fuera de este dato.
        self.last_tool_ok: bool = True
        self._comprobar_claude()
        self._restore_history()
        self._resumir_sesion_anterior()

    def _claude_activo(self) -> bool:
        disponible = getattr(self.client, "claude_disponible", None)
        return callable(disponible) and disponible() is True

    def _comprobar_claude(self) -> None:
        """Avisa en el log si Claude no está disponible. NO aborta: el parser,
        las respuestas rápidas y las herramientas funcionan sin Claude."""
        motivo = getattr(self.client, "motivo_no_disponible", None)
        razon = motivo() if callable(motivo) else ""
        if razon:
            logger.log_error("claude", f"Arranco sin Claude: {razon}")

    def _build_recall(self):
        """Recuerdo automatico por significado. Si falla, JARVIS sigue sin el."""
        try:
            from jarvis_local.memory_context.recall import AutoRecall
            from jarvis_local.storage.memory import MemoryStore
            from jarvis_local.storage.semantic import KeywordIndex
            store = MemoryStore(BASE_DIR / "data")
            index = KeywordIndex(BASE_DIR / "data")
            recall = AutoRecall(store, index)
            recall.enabled = self.cfg.get("memory", {}).get("auto_recall", True)
            return recall
        except Exception as e:
            logger.log_error("auto_recall_init", str(e))
            return None

    def _build_memoria(self):
        """Memoria persistente (perfil + diario). Si falla, JARVIS sigue sin ella."""
        try:
            from jarvis_local.memory_context.persistente import (
                MAX_TOKENS_DEFECTO,
                MemoriaPersistente,
                desactivada,
            )
            mem_cfg = self.cfg.get("memory", {}) or {}
            if desactivada() or not mem_cfg.get("perfil", True):
                return None
            try:
                tope = int(mem_cfg.get("contexto_max_tokens", MAX_TOKENS_DEFECTO))
            except (TypeError, ValueError):
                tope = MAX_TOKENS_DEFECTO
            return MemoriaPersistente(BASE_DIR / "data", max_tokens=tope)
        except Exception as e:
            logger.log_error("memoria_persistente_init", str(e))
            return None

    def _resumen_activo(self) -> bool:
        return (self.memoria is not None
                and bool((self.cfg.get("memory", {}) or {}).get("resumen_sesion", True)))

    @staticmethod
    def _cliente_resumen():
        """Cliente PROPIO para resumir (`self.client` puede estar sustituido
        durante un turno)."""
        return crear_cliente()

    def _resumir_sesion_anterior(self):
        """Si la sesión anterior se cerró sin resumen (Ctrl+C, cierre de la
        ventana), se resume ahora en segundo plano. Usa un cliente PROPIO:
        `self.client` puede estar sustituido durante un turno (chat_service)."""
        if not self._resumen_activo():
            return

        def _hacer():
            try:
                self.memoria.resumir_pendientes(self._cliente_resumen())
            except Exception as e:  # noqa: BLE001
                logger.log_error("resumen_sesion_anterior", str(e))

        hilo = threading.Thread(target=_hacer, daemon=True, name="jarvis-resumen")
        self.memoria.hilo_resumen = hilo
        hilo.start()

    def cerrar_sesion(self, cliente=None) -> bool:
        """Resume la sesión en curso y lo deja en el diario. True si quedó.

        Sin `cliente` solo se resume al salir si Claude está activo; si no, la
        sesión queda pendiente y la resume el siguiente arranque en segundo plano.
        """
        if not self._resumen_activo():
            return False
        try:
            if cliente is None:
                if not self._claude_activo():
                    return False
                cliente = self._cliente_resumen()
            return self.memoria.cerrar_sesion(cliente)
        except Exception as e:  # noqa: BLE001
            logger.log_error("cerrar_sesion", str(e))
            return False

    def _restore_history(self):
        for msg in self.store.load():
            role = msg.get("role", "user")
            content = msg.get("content", "")
            if role == "user":
                self.history.add_user(content)
            elif role == "assistant":
                herramienta = msg.get("herramienta")
                self.history.add_assistant(
                    content,
                    herramienta=herramienta if isinstance(herramienta, str) else None)

    def _persist_message(self, role: str, content: str, herramienta: str | None = None):
        self.store.append(role, content, herramienta=herramienta)
        # Fase 2: el mismo punto por el que pasan TODAS las capas alimenta el
        # diario (registrar_turno redacta secretos y nunca lanza).
        if getattr(self, "memoria", None) is not None:
            self.memoria.registrar_turno(role, content)

    def chat(self, user_input: str, calidad: CalidadEntrada | None = None) -> str:
        """Responde a un mensaje. `calidad` dice de dónde viene el texto (voz
        con su confianza o teclado); sin ella se trata como texto tecleado."""
        instruction = user_input[:100]
        self.spoke_last_response = False
        calidad = calidad or TEXTO
        self._pista_parser = None
        # FASE J · J3 — una traza por petición: qué capas de la cascada se
        # atravesaron, cuánto tardó cada una, y con qué se resolvió. Se cruza
        # después (jarvis_local/observability.py) por ventana de tiempo con
        # decisions.jsonl (agente) y audit.jsonl (D2, VERIFY) — ninguno de
        # los dos se toca aquí, solo se registra lo que esta función ya sabe.
        import time
        import uuid
        from datetime import datetime as _dt

        request_id = uuid.uuid4().hex[:10]
        _ts_inicio = _dt.now()
        _t0 = time.perf_counter()
        _capas: list[dict] = []
        _capa_resuelta = "vacio"
        _resultado_txt = ""
        _iniciar_turno = getattr(self.client, "iniciar_turno", None)
        if callable(_iniciar_turno):
            _iniciar_turno(user_input)   # el híbrido clasifica local/nube

        def _traza(nombre: str, t_capa0: float, coincidio: bool) -> None:
            _capas.append({"capa": nombre,
                          "ms": round((time.perf_counter() - t_capa0) * 1000, 2),
                          "coincidio": coincidio})

        try:
            if user_input.strip() == "":
                return ""
            # PLAN_CEREBRO D2: una transcripción dudosa con Claude disponible
            # no pasa por las reglas deterministas (ejecutarían a ciegas lo
            # que Whisper creyó oír): la interpreta Claude, avisado de la duda.
            _voz_dudosa = calidad.dudosa
            _nota_voz = NOTA_VOZ_DUDOSA if _voz_dudosa else None
            _solo_claude = _voz_dudosa and self._claude_interpreta()
            if _voz_dudosa:
                _capas.append({"capa": "voz_dudosa", "ms": 0.0, "coincidio": True,
                               "confianza": calidad.confianza})

            safe_input, secrets_found = redact_secrets(user_input)
            if secrets_found > 0:
                logger.log_action(
                    instruction="[SECRETO DETECTADO - BLOQUEADO]",
                    result="Se bloqueó el envío al modelo",
                )
                _capa_resuelta = "bloqueado_secreto"
                _resultado_txt = "Se bloqueó el envío al modelo (secreto detectado)."
                return (
                    "He detectado información sensible en tu mensaje "
                    "(como una contraseña, API key o token). "
                    "Por seguridad, no he enviado ese mensaje al modelo. "
                    "Por favor, elimina esa información y vuelve a intentarlo."
                )

            exact = _exact_response(safe_input)
            if exact is not None:
                self.last_reply_kind = "exact"
                self.last_tool_name = ""
                _capa_resuelta, _resultado_txt = "exacta", exact
                self.history.add_user(safe_input)
                self.history.add_assistant(exact)
                self._persist_message("user", safe_input)
                self._persist_message("assistant", exact)
                logger.log_action(instruction=instruction, result=exact)
                return exact

            # Peticion compuesta ("...; si hace frio cuentame un chiste"):
            # con Claude encadenando va ENTERA al agente, antes de que las
            # capas rapidas se queden con media frase. Si el agente no la
            # resuelve, sigue la cascada de siempre (sin volver a llamarlo).
            _agente_intentado = False
            if self._compuesta_para_el_agente(safe_input):
                _tc = time.perf_counter()
                _agente_intentado = True
                compuesta = self._try_agent(safe_input, instruction, dividir=False)
                _traza("agente_compuesta", _tc, compuesta is not None)
                if compuesta is not None:
                    self.last_reply_kind = "tool"
                    _capa_resuelta, _resultado_txt = "agente", compuesta
                    return compuesta

            # Respuestas instantaneas sin LLM (saludos, hora, fecha, etc.)
            fast = fast_respond(safe_input)
            if fast is not None:
                self.last_reply_kind = "fast"
                self.last_tool_name = ""
                _capa_resuelta, _resultado_txt = "rapida", fast
                self.history.add_user(safe_input)
                self.history.add_assistant(fast)
                self._persist_message("user", safe_input)
                self._persist_message("assistant", fast)
                logger.log_action(instruction=instruction, result=fast[:150])
                return fast

            # Peticion de varias acciones ("dime el clima y luego abre Chrome"):
            # se parte y cada clausula baja por la cascada completa. Antes esto
            # lo resolvia el agente por dentro, y la segunda clausula ("abre
            # Chrome") iba directa al LLM, saltandose el parser que la resolvia
            # perfecto: el modelo pequeno a veces no la ejecutaba.
            _tc = time.perf_counter()
            encadenada = (None if _solo_claude
                          else self._chat_encadenado(safe_input, instruction,
                                                     dudosa=_voz_dudosa))
            _traza("encadenada", _tc, encadenada is not None)
            if encadenada is not None:
                self.last_reply_kind = "tool"
                _capa_resuelta, _resultado_txt = "encadenada", encadenada
                return encadenada

            # Camino rapido: el parser deterministico reconoce la frase
            # (instantaneo, sin gastar el LLM)
            _tc = time.perf_counter()
            intent = (None if _solo_claude
                      else _parse_and_execute(safe_input, self, dudosa=_voz_dudosa))
            _traza("parser", _tc, intent is not None)
            if self._pista_parser:
                # La regla no resolvió la frase y la deja a Claude (D1).
                _capas.append({"capa": "parser_pista", "ms": 0.0,
                               "coincidio": False, "motivo": self._pista_parser})
            if intent is not None:
                self.last_reply_kind = "tool"
                _capa_resuelta, _resultado_txt = "parser", intent
                # _parse_and_execute ya persistió este intercambio por dentro
                # (_record_exchange, en TODAS sus ramas incluida la de error
                # -- antes solo las de éxito lo hacían, y esto de aquí era lo
                # único que guardaba las de error). Persistir otra vez aquí
                # duplicaba cada turno resuelto por el parser en el historial
                # de disco (confirmado: 1 chat() -> 4 mensajes guardados en
                # vez de 2), inflando el contexto enviado al LLM y recortando
                # el historial real al doble de velocidad de lo pensado.
                return intent

            # Camino agentico: el LLM decide que herramientas usar.
            # Cubre las frases que el parser no anticipo y encadena acciones.
            _tc = time.perf_counter()
            agent_reply = (None if _agente_intentado
                           else self._try_agent(safe_input, instruction, nota=_nota_voz))
            _traza("agente", _tc, agent_reply is not None)
            if agent_reply is not None:
                self.last_reply_kind = "tool"
                _capa_resuelta, _resultado_txt = "agente", agent_reply
                return agent_reply

            self.last_reply_kind = "llm"
            self.last_tool_name = ""
            _capa_resuelta = "llm_directo"
            self.history.add_user(safe_input)

            # PLAN_EJECUCION FASE C · C4 — caché de prefijo: [system estable]
            # [memoria manual, estable dentro de la sesión][historial, crece
            # solo por el final][mensaje + memoria automática, lo único que
            # cambia en cada turno]. El recuerdo automático (auto_recall) se
            # calcula CON el mensaje de este turno — por diseño es distinto
            # cada vez — así que NO puede ir en el system message: si fuera
            # parte de messages[0] (como antes), un recuerdo distinto
            # invalidaba el prefijo COMPLETO desde el token 0, y con él el
            # historial entero, aunque no hubiera cambiado ni una palabra de
            # la conversación. Va pegado solo a la copia que se envía al
            # modelo (nunca al historial persistido) y solo al ÚLTIMO mensaje,
            # que de todas formas es contenido nuevo sin caché que perder.
            # Fase 2: el bloque de perfil + última sesión + temas abiertos va
            # también en el system message porque está CONGELADO en la sesión
            # (solo cambia si se confirma un `olvidar` o llega el resumen de
            # la sesión anterior), así que no rompe el prefijo.
            partes = [SYSTEM_PROMPT]
            if getattr(self, "memoria", None) is not None:
                persistente = self.memoria.contexto()
                if persistente:
                    partes.append(persistente)
            ctx = self.memory_context.build_context()  # /memoria usar: estable
            if ctx:
                partes.append(ctx)
            messages = [{"role": "system", "content": "\n\n".join(partes)}]
            from jarvis_local.agent.loop import _historial_para_agente
            messages.extend(_historial_para_agente(self.history.get_messages()))
            if self.auto_recall is not None:
                auto = self.auto_recall.build_context(safe_input)
                if auto and messages[-1]["role"] == "user":
                    ultimo = messages[-1]
                    messages[-1] = {**ultimo, "content": f"{auto}\n\n{ultimo['content']}"}

            # El modelo no tiene reloj: sin esto inventaba la hora («son las
            # 21:40» a las 18:02). Va solo en la copia enviada, en el último
            # mensaje (nunca en el system: rompería la caché de prefijo ni en
            # el historial persistido).
            if messages[-1]["role"] == "user":
                ultimo = messages[-1]
                nota = f"{_nota_voz}\n" if _nota_voz else ""
                messages[-1] = {
                    **ultimo,
                    "content": f"{_prefijo_fecha_hora()}\n{nota}{ultimo['content']}"}

            print("\r[JARVIS pensando...]", end="", flush=True)

            tokens = self.client.chat(messages, stream=True)
            if self.speak_fn is not None:
                # Habla por frases mientras el modelo sigue generando: la
                # primera palabra suena a los ~5 s en vez de a los ~40 s.
                from jarvis_local.voice.streaming import speak_stream
                response = speak_stream(tokens, self.speak_fn)
                self.spoke_last_response = True
            else:
                response = "".join(tokens)

            if not response:
                # FASE J · J2: nunca disculparse sin decir qué pasó. Aquí lo
                # único que se sabe de verdad es que el modelo respondió sin
                # texto (no es una excepción; esa va por el except de abajo).
                response = ("Claude no devolvió texto, señor. Puede ser un "
                            "vacío puntual del streaming: repita la pregunta; "
                            "si sigue pasando, pruebe con una frase más corta.")

            response = response.strip()
            _resultado_txt = response

            if getattr(self.client, "sin_claude_turno", False) is True:
                # «No tengo conexión con Claude...»: no es una respuesta real.
                # No entra al historial ni al diario (contaminaría el contexto
                # que Claude recibirá cuando vuelva).
                if self.history.messages and self.history.messages[-1]["role"] == "user":
                    self.history.messages.pop()
                self.last_reply_kind = "sin_claude"
                _capa_resuelta = "sin_claude"
                logger.log_action(instruction=instruction, result=response[:150])
                return response

            self._persist_message("user", safe_input)
            self.history.add_assistant(response)
            self._persist_message("assistant", response)

            result_snippet = response[:150]
            logger.log_action(
                instruction=instruction, result=result_snippet
            )

            return response

        except ConnectionError as e:
            _capa_resuelta, _resultado_txt = "error", f"ConnectionError: {e}"
            logger.log_error("chat", str(e))
            raise
        except RuntimeError as e:
            _capa_resuelta, _resultado_txt = "error", f"RuntimeError: {e}"
            logger.log_error("chat", str(e))
            raise
        except Exception as e:
            _capa_resuelta, _resultado_txt = "error", f"Exception: {e}"
            logger.log_error("chat", str(e))
            raise RuntimeError(
                f"Error inesperado al comunicarse con Claude: {e}") from e
        finally:
            observability.record(
                request_id=request_id, entrada=user_input, capas=_capas,
                capa_resuelta=_capa_resuelta, resultado=_resultado_txt,
                elapsed_ms=(time.perf_counter() - _t0) * 1000,
                ts_inicio=_ts_inicio, ts_fin=_dt.now(),
                llm=_llamadas_del_turno(self.client))

    def _claude_interpreta(self) -> bool:
        """Claude puede interpretar AHORA esta petición con herramientas
        (agente encendido, configurado, sin pausa y con presupuesto)."""
        if not getattr(self, "agent_enabled", False):
            return False
        disponible = getattr(self.client, "claude_para_agente", None)
        try:
            return callable(disponible) and disponible() is True
        except Exception:
            return False

    def _compuesta_para_el_agente(self, safe_input: str) -> bool:
        """La frase va ENTERA al agente cuando hay quien la resuelva (Claude
        encadenando) y partirla perdería algo:

        - lleva una condición o un cálculo sobre el resultado de otra acción;
        - o el parser cubriría solo parte de una cláusula (`intent.cobertura`);
        - o se parte en varias cláusulas y alguna no la resuelve el parser.
          Partida, esa cláusula llegaba sola al agente, sin el resto: «… y dime
          cuál es más antiguo» o «abre Chrome y dime la capital de Australia»
          se perdían en silencio (R2/R3, PLAN_CEREBRO §6.1). Si el parser las
          resuelve todas («abre Chrome y pon música») se siguen partiendo: es
          instantáneo y no gasta Claude (P2).
        """
        if not self.agent_enabled:
            return False
        from jarvis_local.agent.loop import resuelve_compuestas
        from jarvis_local.intent.parser import dividir_acciones, es_compuesta
        if es_compuesta(safe_input):
            return resuelve_compuestas(self.client)
        clausulas = dividir_acciones(safe_input)
        # - o el parser resolvería una cláusula solo EN PARTE: elige una
        #   intención y descarta el resto en silencio (T3/T5, §5.10).
        from jarvis_local.intent.cobertura import cobertura_incompleta
        if any(cobertura_incompleta(c) for c in clausulas):
            return resuelve_compuestas(self.client)
        if len(clausulas) < 2 or all(_parser_la_resolveria(c) for c in clausulas):
            return False
        return resuelve_compuestas(self.client)

    def _chat_encadenado(self, safe_input: str, instruction: str,
                         dudosa: bool = False) -> str | None:
        """Resuelve una peticion de varias acciones, clausula por clausula.

        Cada clausula baja por la MISMA cascada que un mensaje suelto: primero
        el parser (instantaneo y fiable para "abre Chrome") y solo si no la
        reconoce, el agente. Devuelve None si la peticion es de una sola accion.
        """
        from jarvis_local.intent.parser import dividir_acciones

        clausulas = dividir_acciones(safe_input)
        if len(clausulas) < 2:
            return None

        partes: list[str] = []
        for clausula in clausulas:
            respuesta = _parse_and_execute(clausula, self, dudosa=dudosa)
            if respuesta is None:
                r = self._try_agent(clausula, clausula[:100])
                respuesta = r if r else None
            if respuesta:
                partes.append(respuesta)

        if not partes:
            return None  # no se resolvio nada: que lo intente el chat

        texto = "\n".join(partes)
        logger.log_action(instruction=instruction,
                          result=f"[encadenado x{len(partes)}] {texto[:120]}")
        return texto

    def _try_agent(self, safe_input: str, instruction: str,
                   nota: str | None = None, dividir: bool = True) -> str | None:
        """Deja que el LLM elija herramientas (tool calling).

        Devuelve la respuesta si el agente uso alguna herramienta; None si no
        uso ninguna, para que la peticion siga al chat normal (mas barato y
        con la personalidad y el contexto de memoria completos).
        """
        if not self.agent_enabled:
            return None
        try:
            from jarvis_local.agent.loop import run_agent
            mem = getattr(self, "memoria", None)
            memoria = mem.contexto() if mem is not None else ""
            result = run_agent(self.client, safe_input,
                               history=self.history.get_messages(), nota=nota,
                               dividir=dividir, memoria=memoria)
        except Exception as e:
            logger.log_error("agente", str(e))
            return None  # si el agente falla, seguimos con el chat normal

        # PLAN_EJECUCION FASE E · E0 — si el equipo está en swap, el turno del
        # agente tarda minutos. Se lo decimos, en vez de solo tardar.
        from jarvis_local.agent import memory_guard
        aviso = memory_guard.aviso_degradado()

        def _con_aviso(texto: str) -> str:
            return f"{aviso}\n\n{texto}" if aviso else texto

        # Sin texto: el agente cedió el turno (CHAT) o no supo qué hacer; lo
        # redacta el chat normal (conversación, explicación, memoria).
        if not result.text:
            return None

        # Con texto, el agente YA decidió — con las herramientas delante — y
        # esa es la respuesta, use herramientas o no (aclaración, negativa
        # honesta). Antes, un texto sin herramientas que no acababa en «?» se
        # tiraba y el chat SIN herramientas respondía otra vez: inventaba la
        # acción («Aumento el volumen del sistema») o negaba una capacidad que
        # existe (PLAN_CEREBRO causa 6; benchmark F, 2026-12-08). Además
        # costaba una segunda llamada al modelo.
        texto = _con_aviso(result.text)
        if result.pending_confirmation and "/confirmar" not in texto:
            texto += _INSTRUCCION_CONFIRMAR
        self.history.add_user(safe_input)
        # Un turno respaldado por herramientas lo declara en el historial: el
        # chat directo (sin herramientas) lo leía como inventado y se
        # retractaba («no tengo ninguna herramienta que vea su pantalla»).
        herramienta = (", ".join(result.tools_used)
                       if result.tools_used and not result.pending_confirmation
                       else None)
        self.history.add_assistant(texto, herramienta=herramienta)
        self._persist_message("user", safe_input)
        self._persist_message("assistant", texto, herramienta=herramienta)
        if result.tools_used:
            self.last_tool_name = ", ".join(result.tools_used)
            self.last_tool_ok = True
            etiqueta = f"[agente:{','.join(result.tools_used)}]"
        else:
            etiqueta = "[aclaracion]" if result.needs_clarification else "[agente:texto]"
        logger.log_action(instruction=instruction,
                          result=f"{etiqueta} {result.text[:120]}")
        return texto

    def get_status(self) -> str:
        estado = getattr(self.client, "estado", None)
        return estado() if callable(estado) else "Cerebro: desconocido"
