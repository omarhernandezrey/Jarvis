"""
JARVIS Local - Orquestador (Fase 1: Solo Chat)
Coordina la conversacion entre el usuario y Ollama.
En Fase 1, el modelo SOLO conversa. Sin herramientas.
"""
import re
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from jarvis_local import observability
from jarvis_local.agent import warmup
from jarvis_local.config import BASE_DIR, get_config
from jarvis_local.fast_response import fast_respond
from jarvis_local.memory.history import ConversationHistory
from jarvis_local.memory_context.session import SessionMemoryContext
from jarvis_local.ollama_client.client import OllamaClient
from jarvis_local.ollama_client.hybrid import PIDE_ANALISIS, crear_cliente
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
    r"^(?:si|cuando|cuanto|cuantos|cuantas|cual|cuales|que|quien|como|donde|por\s+que|cuanta)\b|\?\s*$",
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
    """Helper para tests: crea Jarvis con cliente mockeado.

    FASE D · D0: `Jarvis.__init__` llama a `_ensure_model()`, que exige un
    Ollama vivo (`is_running()`) y aborta con ConnectionError si no lo hay.
    En CI no hay Ollama, así que se cortocircuita el chequeo y el warm-up
    SOLO durante la construcción — el cliente real se reemplaza justo
    después por el MagicMock, así que esto no cambia nada en una máquina con
    Ollama, pero deja el helper usable sin servidor (que es su propósito:
    "crea Jarvis con cliente mockeado")."""
    from unittest.mock import MagicMock, patch

    from jarvis_local.ollama_client.client import OllamaClient
    with patch.object(OllamaClient, "is_running", return_value=True), \
         patch.object(OllamaClient, "model_exists", return_value=True), \
         patch.object(Jarvis, "_warmup_model", lambda self, model: None):
        j = Jarvis()
    mc = MagicMock()
    mc.is_running = MagicMock(return_value=True)
    mc.model_exists = MagicMock(return_value=True)
    mc.chat = MagicMock(return_value=iter([]))
    j.client = mc
    return j, mc


def _record_exchange(jarvis_instance, message: str, result: str, instruction: str = ""):
    """Registra un intercambio usuario-asistente en historial, persistencia y logs."""
    jarvis_instance.history.add_user(message)
    jarvis_instance.history.add_assistant(result)
    jarvis_instance._persist_message("user", message)
    jarvis_instance._persist_message("assistant", result)
    if instruction:
        logger.log_action(instruction=instruction, result=result[:150])


def _parse_and_execute(message: str, jarvis_instance) -> str | None:
    """Parsea intencion y ejecuta herramienta si aplica. Retorna respuesta o None."""
    from jarvis_local.intent.parser import parse_intent
    intent = parse_intent(message)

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
            _record_exchange(jarvis_instance, message, result, intent.tool)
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
            _record_exchange(jarvis_instance, message, result, intent.tool)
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
    return describe_outcome(fn(args), tool=tool)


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
    return str(plan) + "\n\nEscribe /confirmar para ejecutar o /cancelar."


def _execute_tool_write(tool: str, args: dict) -> str:
    """Ejecuta una herramienta de escritura usando el registry."""
    from jarvis_local.tools._utils import describe_outcome
    fn = _WRITE_TOOLS.get(tool)
    if fn is None:
        return f"No pude ejecutar '{tool}': herramienta no encontrada."
    plan = fn(args)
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
        # Claude (si hay API key y claude.enabled) para agente y chat, con
        # Ollama de respaldo. Sin key se comporta igual que OllamaClient.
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
        self._ensure_model()
        self._restore_history()
        # bge-m3 + índice de herramientas en segundo plano; con Claude los
        # turnos no esperan a que termine.
        warmup.iniciar(no_bloquear=self._claude_activo())
        self._resumir_sesion_anterior()

    def _claude_activo(self) -> bool:
        disponible = getattr(self.client, "claude_disponible", None)
        return callable(disponible) and disponible() is True

    def _ensure_model(self):
        model = self.cfg["ollama"]["model"]
        if not self.client.is_running():
            raise ConnectionError(
                "Ollama no está corriendo.\n"
                "Ejecuta 'ollama serve' en otra terminal o inicia Ollama desde el menu de Windows."
            )
        if not self.client.model_exists(model):
            raise RuntimeError(
                f"El modelo '{model}' no está instalado.\n"
                f"Ejecuta: ollama pull {model}"
            )
        # Con Claude, el modelo local solo es respaldo: Ollama lo carga cuando
        # haga falta y esos ~2,6 GB quedan libres para bge-m3.
        if not self._claude_activo():
            self._warmup_model(model)

    def _warmup_model(self, model: str):
        """Precarga el modelo en RAM en segundo plano. No bloquea el arranque."""
        import contextlib

        import requests as _requests

        def _do_warm():
            with contextlib.suppress(Exception):
                _requests.post(
                    self.client._url("/api/generate"),
                    json={"model": model, "prompt": "", "stream": False,
                          "options": {"num_predict": 1}},
                    timeout=(10, 300),
                )

        t = threading.Thread(target=_do_warm, daemon=True)
        t.start()

    def _build_recall(self):
        """Recuerdo automatico por significado. Si falla, JARVIS sigue sin el."""
        try:
            from jarvis_local.memory_context.recall import AutoRecall
            from jarvis_local.storage.memory import MemoryStore
            from jarvis_local.storage.semantic import SemanticIndex
            store = MemoryStore(BASE_DIR / "data")
            index = SemanticIndex(BASE_DIR / "data")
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
        """Cliente PROPIO para resumir. Nunca consume el aviso de presupuesto
        agotado: es global y de un solo uso, y debe oírlo el usuario en su
        chat, no acabar pegado a un resumen."""
        cliente = crear_cliente()
        cliente.tomar_aviso = lambda: ""
        return cliente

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

        threading.Thread(target=_hacer, daemon=True, name="jarvis-resumen").start()

    def cerrar_sesion(self, cliente=None) -> bool:
        """Resume la sesión en curso y lo deja en el diario. True si quedó.

        Sin `cliente` solo se resume al salir si Claude está activo (es rápido);
        con el modelo local tardaría demasiado en un cierre: la sesión queda
        pendiente y la resume el siguiente arranque en segundo plano.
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
                self.history.add_assistant(content)

    def _persist_message(self, role: str, content: str):
        self.store.append(role, content)
        # Fase 2: el mismo punto por el que pasan TODAS las capas alimenta el
        # diario (registrar_turno redacta secretos y nunca lanza).
        if getattr(self, "memoria", None) is not None:
            self.memoria.registrar_turno(role, content)

    def chat(self, user_input: str) -> str:
        instruction = user_input[:100]
        self.spoke_last_response = False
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
                compuesta = self._try_agent(safe_input, instruction)
                _traza("agente_compuesta", _tc, compuesta is not None)
                if compuesta is not None:
                    self.last_reply_kind = "tool"
                    _capa_resuelta, _resultado_txt = "agente", compuesta
                    return compuesta

            # Respuestas instantaneas sin Ollama (saludos, hora, fecha, etc.)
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
            encadenada = self._chat_encadenado(safe_input, instruction)
            _traza("encadenada", _tc, encadenada is not None)
            if encadenada is not None:
                self.last_reply_kind = "tool"
                _capa_resuelta, _resultado_txt = "encadenada", encadenada
                return encadenada

            # Camino rapido: el parser deterministico reconoce la frase
            # (instantaneo, sin gastar el LLM)
            _tc = time.perf_counter()
            intent = _parse_and_execute(safe_input, self)
            _traza("parser", _tc, intent is not None)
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
                           else self._try_agent(safe_input, instruction))
            _traza("agente", _tc, agent_reply is not None)
            if agent_reply is not None:
                self.last_reply_kind = "tool"
                _capa_resuelta, _resultado_txt = "agente", agent_reply
                return agent_reply

            self.last_reply_kind = "llm"
            self.last_tool_name = ""
            _capa_resuelta = "llm_directo"
            self.history.add_user(safe_input)
            self._persist_message("user", safe_input)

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
            messages.extend(self.history.get_messages())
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
                messages[-1] = {
                    **ultimo,
                    "content": f"{_prefijo_fecha_hora()}\n{ultimo['content']}"}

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
                response = ("El modelo no devolvió texto, señor. Puede ser un "
                            "vacío puntual del streaming: repita la pregunta; "
                            "si sigue pasando, revise `ollama logs` o pruebe "
                            "con una frase más corta.")

            response = response.strip()
            self.history.add_assistant(response)
            self._persist_message("assistant", response)
            _resultado_txt = response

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
                f"Error inesperado al comunicarse con Ollama: {e}") from e
        finally:
            observability.record(
                request_id=request_id, entrada=user_input, capas=_capas,
                capa_resuelta=_capa_resuelta, resultado=_resultado_txt,
                elapsed_ms=(time.perf_counter() - _t0) * 1000,
                ts_inicio=_ts_inicio, ts_fin=_dt.now(),
                llm=_llamadas_del_turno(self.client))

    def _compuesta_para_el_agente(self, safe_input: str) -> bool:
        """La frase lleva una condicion o un calculo sobre el resultado de
        otra accion Y hay quien la resuelva entera (Claude encadenando)."""
        if not self.agent_enabled:
            return False
        from jarvis_local.agent.loop import resuelve_compuestas
        from jarvis_local.intent.parser import es_compuesta
        return es_compuesta(safe_input) and resuelve_compuestas(self.client)

    def _chat_encadenado(self, safe_input: str, instruction: str) -> str | None:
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
            respuesta = _parse_and_execute(clausula, self)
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

    def _try_agent(self, safe_input: str, instruction: str) -> str | None:
        """Deja que el LLM elija herramientas (tool calling).

        Devuelve la respuesta si el agente uso alguna herramienta; None si no
        uso ninguna, para que la peticion siga al chat normal (mas barato y
        con la personalidad y el contexto de memoria completos).
        """
        if not self.agent_enabled:
            return None
        try:
            from jarvis_local.agent.loop import run_agent
            result = run_agent(self.client, safe_input,
                               history=self.history.get_messages())
        except Exception as e:
            logger.log_error("agente", str(e))
            return None  # si el agente falla, seguimos con el chat normal

        # PLAN_EJECUCION FASE E · E0 — si el equipo está en swap, el turno del
        # agente tarda minutos. Se lo decimos, en vez de solo tardar.
        from jarvis_local.agent import memory_guard
        aviso = memory_guard.aviso_degradado()

        def _con_aviso(texto: str) -> str:
            # El aviso de presupuesto de Claude agotado se toma AQUÍ (y no
            # antes) porque solo se da una vez: si el turno acaba en el chat,
            # lo emite el propio stream.
            from jarvis_local.ollama_client.hybrid import HybridClient
            avisos = [aviso] if aviso else []
            if isinstance(self.client, HybridClient):
                cerebro = self.client.tomar_aviso()
                if cerebro:
                    avisos.append(cerebro)
            return "\n\n".join([*avisos, texto])

        # El agente pide aclaracion: esa ES la respuesta correcta. Mandarla al
        # chat haria que el modelo divague o invente en vez de preguntar.
        if result.needs_clarification and result.text:
            texto = _con_aviso(result.text)
            self.history.add_user(safe_input)
            self.history.add_assistant(texto)
            self._persist_message("user", safe_input)
            self._persist_message("assistant", texto)
            logger.log_action(instruction=instruction,
                              result=f"[aclaracion] {result.text[:120]}")
            return texto

        if not result.tools_used or not result.text:
            return None

        self.last_tool_name = ", ".join(result.tools_used)
        self.last_tool_ok = True
        texto = _con_aviso(result.text)
        self.history.add_user(safe_input)
        self.history.add_assistant(texto)
        self._persist_message("user", safe_input)
        self._persist_message("assistant", texto)
        logger.log_action(instruction=instruction,
                          result=f"[agente:{','.join(result.tools_used)}] "
                                 f"{result.text[:120]}")
        return texto

    def get_status(self) -> str:
        from jarvis_local.ollama_client.hybrid import HybridClient
        cerebro = ""
        if isinstance(self.client, HybridClient):
            cerebro = f"{self.client.estado()} | "
            # is_running() del híbrido dice True si Claude está listo; aquí
            # interesa saber si OLLAMA (respaldo y embeddings) está vivo.
            def _ollama_vivo():
                return OllamaClient.is_running(self.client)
        else:
            _ollama_vivo = self.client.is_running
        try:
            running = _ollama_vivo()
            if not running:
                return f"{cerebro}Ollama: NO CONECTADO"
            models = self.client.list_models()
            names = [m["name"] for m in models]
            return f"{cerebro}Ollama: OK | Modelos: {', '.join(names[:5])}"
        except Exception as e:
            return f"{cerebro}Ollama: ERROR ({e})"
