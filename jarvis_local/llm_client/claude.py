"""
JARVIS Local - Cliente HTTP para la API de Claude (Anthropic).

Expone `chat()` (con o sin streaming) y `chat_with_tools()`, recibiendo y
devolviendo mensajes en el formato interno de JARVIS (roles system/user/
assistant/tool y `tool_calls` estilo OpenAI) y convirtiéndolos al de Anthropic.

Sin dependencias nuevas: habla HTTP directo con `requests`, que ya está en
requirements.txt.

La API key se lee, en este orden, de:
  1. secrets.yaml  ->  anthropic: { api_key: "sk-ant-..." }
  2. variable de entorno ANTHROPIC_API_KEY
"""
from __future__ import annotations

import json
import os
import time
from collections.abc import Iterator

import requests

from jarvis_local.llm_client import claude_usage
from jarvis_local.logging_config import get_logger

logger = get_logger("claude_client")

API_URL = "https://api.anthropic.com/v1/messages"
API_VERSION = "2023-06-01"
MODELO_POR_DEFECTO = "claude-haiku-5-5"


class ClaudeError(RuntimeError):
    """Fallo al hablar con la API de Claude. `status` es el código HTTP
    (0 si ni siquiera hubo respuesta: sin red, DNS, timeout)."""

    def __init__(self, mensaje: str, status: int = 0, tipo: str = ""):
        super().__init__(mensaje)
        self.status = status
        self.tipo = tipo

    @property
    def es_rechazo(self) -> bool:
        """Claude declinó ESTA petición (stop_reason "refusal"). No es un
        fallo de red ni de cuenta: la siguiente petición puede ir bien."""
        return self.tipo == "refusal"

    @property
    def sin_credito_o_key(self) -> bool:
        """Key inválida/revocada o crédito/límite de gasto agotado: reintentar
        en segundos no lo arregla, así que el cerebro espera más."""
        if self.status in (401, 403):
            return True
        texto = str(self).lower()
        return self.status == 400 and any(
            p in texto for p in ("credit", "billing", "spend limit", "balance"))


def leer_api_key() -> str:
    """API key de Anthropic, o "" si no hay ninguna configurada."""
    try:
        from jarvis_local.config import get_secrets
        clave = ((get_secrets() or {}).get("anthropic") or {}).get("api_key", "")
    except Exception:
        clave = ""
    clave = str(clave or "").strip()
    if not clave or clave.startswith("sk-ant-xxx"):
        clave = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    return clave


# ─────────────────────────────────────────────────────────────────────────────
# Conversión de formatos internos  <->  Anthropic


def convertir_herramientas(tools: list[dict]) -> list[dict]:
    """Esquemas estilo OpenAI -> esquemas de herramientas de Anthropic."""
    salida = []
    for t in tools or []:
        fn = t.get("function", t)
        nombre = fn.get("name")
        if not nombre:
            continue
        params = fn.get("parameters") or {"type": "object", "properties": {}}
        salida.append({
            "name": nombre,
            "description": fn.get("description", "") or nombre,
            "input_schema": params,
        })
    return salida


def _argumentos(fn: dict) -> dict:
    args = fn.get("arguments") or {}
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except json.JSONDecodeError:
            args = {}
    return args if isinstance(args, dict) else {}


def convertir_mensajes(messages: list[dict]) -> tuple[str, list[dict]]:
    """Mensajes internos -> (system, messages) de Anthropic.

    Diferencias que resuelve:
    - El system va aparte, no como mensaje.
    - El formato interno no tiene ids de tool call: se inventan y se emparejan los
      mensajes `role: tool` con la llamada pendiente del mismo nombre.
    - Anthropic exige que cada `tool_use` tenga su `tool_result` en el
      siguiente mensaje de usuario; si el bucle cortó antes de ejecutar una
      llamada, se cierra con un resultado "(no ejecutada)".
    - Mensajes consecutivos del mismo rol se fusionan.
    """
    sistema: list[str] = []
    salida: list[dict] = []
    pendientes: list[tuple[str, str]] = []  # (id, nombre) sin resultado aún
    contador = 0

    def agregar(rol: str, bloques: list[dict]) -> None:
        if not bloques:
            return
        if salida and salida[-1]["role"] == rol:
            salida[-1]["content"].extend(bloques)
        else:
            salida.append({"role": rol, "content": list(bloques)})

    def cerrar_pendientes() -> None:
        if pendientes:
            agregar("user", [{"type": "tool_result", "tool_use_id": tid,
                              "content": "(no ejecutada)"}
                             for tid, _ in pendientes])
            pendientes.clear()

    for m in messages:
        rol = m.get("role")
        contenido = m.get("content") or ""
        if not isinstance(contenido, str):
            contenido = str(contenido)

        if rol == "system":
            if contenido.strip():
                sistema.append(contenido)
            continue

        if rol == "tool":
            nombre = m.get("name", "")
            idx = next((k for k, (_, n) in enumerate(pendientes) if n == nombre),
                       0 if pendientes else None)
            if idx is None:
                agregar("user", [{"type": "text",
                                  "text": f"[Resultado de {nombre}]\n{contenido}"}])
                continue
            tid, _ = pendientes.pop(idx)
            agregar("user", [{"type": "tool_result", "tool_use_id": tid,
                              "content": contenido or "(sin salida)"}])
            continue

        cerrar_pendientes()

        if rol == "assistant":
            bloques: list[dict] = []
            if contenido.strip():
                bloques.append({"type": "text", "text": contenido})
            for call in m.get("tool_calls") or []:
                fn = call.get("function", {}) or {}
                nombre = fn.get("name", "")
                if not nombre:
                    continue
                contador += 1
                tid = f"toolu_jarvis_{contador}"
                bloques.append({"type": "tool_use", "id": tid, "name": nombre,
                                "input": _argumentos(fn)})
                pendientes.append((tid, nombre))
            agregar("assistant", bloques)
        else:  # user (o cualquier rol desconocido)
            if contenido.strip():
                agregar("user", [{"type": "text", "text": contenido}])

    cerrar_pendientes()

    if not salida or salida[0]["role"] != "user":
        salida.insert(0, {"role": "user",
                          "content": [{"type": "text", "text": "(continúa)"}]})
    return "\n\n".join(sistema), salida


def _sin_pensamiento(model: str) -> bool:
    """Solo los Haiku aceptan `thinking: disabled`; Sonnet/Opus/Fable lo
    rechazan con 400, así que a esos no se les envía el campo."""
    return str(model).startswith("claude-haiku-")


def _fusionar_uso(acumulado: dict, parte: dict | None) -> None:
    """Mezcla un fragmento de `usage` del stream: los contadores son
    acumulativos, así que el último valor no nulo de cada campo gana."""
    for campo in claude_usage.CAMPOS:
        valor = (parte or {}).get(campo)
        if isinstance(valor, int):
            acumulado[campo] = valor


def respuesta_a_mensaje(data: dict) -> dict:
    """Respuesta de Anthropic -> mensaje de asistente en formato interno:
    {"role": "assistant", "content": str, "tool_calls": [...]}

    Los bloques se eligen por `type` (puede haber bloques `thinking` antes
    del texto). Un `stop_reason: "refusal"` se convierte en ClaudeError para
    que el cerebro avise en vez de devolver vacío."""
    if data.get("stop_reason") == "refusal":
        raise ClaudeError("Claude declinó la petición (refusal)", tipo="refusal")
    textos: list[str] = []
    llamadas: list[dict] = []
    for bloque in data.get("content") or []:
        tipo = bloque.get("type")
        if tipo == "text":
            textos.append(bloque.get("text", ""))
        elif tipo == "tool_use":
            llamadas.append({"function": {"name": bloque.get("name", ""),
                                          "arguments": bloque.get("input") or {}}})
    msg = {"role": "assistant", "content": "".join(textos).strip()}
    if llamadas:
        msg["tool_calls"] = llamadas
    return msg


# ─────────────────────────────────────────────────────────────────────────────


class ClaudeClient:
    """Cliente mínimo de la API de Mensajes de Anthropic."""

    def __init__(self, api_key: str, cfg: dict | None = None):
        cfg = cfg or {}
        self.api_key = api_key
        self.model = cfg.get("model") or MODELO_POR_DEFECTO
        self.agent_model = cfg.get("agent_model") or self.model
        self.vision_model = cfg.get("vision_model") or self.model
        # Modelo rápido (charla y órdenes simples): Haiku responde en ~1 s;
        # Sonnet con pensamiento tardaba 5-10 s en cosas triviales.
        self.fast_model = cfg.get("fast_model") or self.model
        # Esfuerzo del agente con Sonnet: `between_tools` quita el
        # pensamiento previo (responde y llama herramientas sin demora) y
        # piensa al leer los resultados, que es donde hay que interpretar.
        self.agent_effort = str(cfg.get("agent_effort") or "medium")
        self.max_tokens_chat = int(cfg.get("max_tokens_chat", 600))
        self.max_tokens_agent = int(cfg.get("max_tokens_agent", 400))
        self.timeout = float(cfg.get("timeout", 60))
        # `claude.emocion`: pide la etiqueta `[emocion:...]` en el chat (el robot hace el
        # gesto y la voz cambia de tono). La etiqueta se quita SIEMPRE, se pida o no.
        self.emocion = bool(cfg.get("emocion", False))
        self._session = requests.Session()
        # `usage` de la ÚLTIMA respuesta (tokens, costo estimado, segundos).
        self.ultimo_uso: dict | None = None

    @staticmethod
    def motivo_no_disponible() -> str:
        """Por qué `desde_config()` no crea cliente ("" si sí se puede)."""
        from jarvis_local.config import get_config
        cfg = get_config().get("claude") or {}
        if not cfg.get("enabled", False):
            return "Claude está desactivado (claude.enabled: false en config.yaml)"
        if os.environ.get("JARVIS_NO_CLAUDE", "").strip() not in ("", "0"):
            return "Claude está desactivado por JARVIS_NO_CLAUDE"
        if not leer_api_key():
            return ("no hay API key de Anthropic; póngala en secrets.yaml "
                    "(anthropic.api_key) o en la variable ANTHROPIC_API_KEY")
        return ""

    @classmethod
    def desde_config(cls) -> ClaudeClient | None:
        """Crea el cliente si `claude.enabled` y hay API key; si no, None."""
        from jarvis_local.config import get_config
        if cls.motivo_no_disponible():
            logger.info(f"Sin Claude: {cls.motivo_no_disponible()}")
            return None
        return cls(leer_api_key(), get_config().get("claude") or {})

    # ── HTTP ────────────────────────────────────────────────────────────

    def _headers(self) -> dict:
        return {
            "x-api-key": self.api_key,
            "anthropic-version": API_VERSION,
            "content-type": "application/json",
        }

    def _payload(self, messages: list[dict], model: str, max_tokens: int,
                 tools: list[dict] | None = None,
                 stream: bool = False, cache: bool = True) -> dict:
        sistema, msgs = convertir_mensajes(messages)
        # SIN `temperature`/`top_p`/`top_k`: los modelos Claude 5 responden
        # 400 a cualquier valor no predeterminado de muestreo.
        payload: dict = {
            "model": model,
            "max_tokens": max_tokens,
            "messages": msgs,
        }
        # between_tools solo está documentado para Sonnet 5.5.
        if tools and model.startswith("claude-sonnet-5-5") and self.agent_effort in ("low", "medium", "high"):
            payload["thinking"] = {"type": "between_tools"}
            payload["output_config"] = {"effort": self.agent_effort}
        if _sin_pensamiento(model):
            # Haiku 5.5 piensa por defecto y esos tokens cuentan dentro de
            # max_tokens (400/600): la respuesta saldría cortada o vacía.
            # Apagado responde más rápido y más barato, y como no hay
            # bloques `thinking` tampoco hay que devolverlos con los
            # resultados de las herramientas.
            payload["thinking"] = {"type": "disabled"}
        if sistema:
            bloque: dict = {"type": "text", "text": sistema}
            if cache:
                # cache_control: el system prompt del chat se repite idéntico
                # en cada turno; medido, el 2.º turno lo lee de caché a la
                # décima parte del precio (cache_read_input_tokens > 0).
                bloque["cache_control"] = {"type": "ephemeral"}
            payload["system"] = [bloque]
        if tools:
            payload["tools"] = convertir_herramientas(tools)
        if stream:
            payload["stream"] = True
        return payload

    @staticmethod
    def _error_de(r: requests.Response) -> ClaudeError:
        tipo, detalle = "", r.text[:300]
        try:
            err = (r.json() or {}).get("error") or {}
            tipo = err.get("type", "")
            detalle = err.get("message", detalle)
        except ValueError:
            pass
        return ClaudeError(f"Claude API {r.status_code} {tipo}: {detalle}",
                           status=r.status_code, tipo=tipo)

    def _post(self, payload: dict, stream: bool = False) -> requests.Response:
        try:
            r = self._session.post(API_URL, headers=self._headers(),
                                   json=payload, stream=stream,
                                   timeout=(10, self.timeout))
        except requests.RequestException as e:
            raise ClaudeError(f"Sin conexión con la API de Claude: {e}") from e
        if r.status_code != 200:
            err = self._error_de(r)
            r.close()
            raise err
        return r

    # ── Interfaz de chat ───────────────────────────────────────────────

    def chat(self, messages: list[dict], model: str | None = None,
             stream: bool = False) -> str | Iterator[str]:
        from jarvis_local import emocion
        emocion.registrar(None)          # cada llamada empieza sin emoción heredada
        payload = self._payload(self._con_etiqueta_de_emocion(messages), model or self.model,
                                self.max_tokens_chat, stream=stream)
        if stream:
            return emocion.filtrar_stream(self._stream(payload))
        texto, marcada = emocion.extraer(
            respuesta_a_mensaje(self._pedir(payload)).get("content", ""))
        emocion.registrar(marcada)
        return texto

    def _con_etiqueta_de_emocion(self, messages: list[dict]) -> list[dict]:
        """Añade al system la instrucción de la etiqueta (texto fijo: la caché del prefijo
        sigue valiendo). Sin system (p. ej. `ping`) no se pide."""
        if not self.emocion:
            return messages
        from jarvis_local.emocion import instruccion
        for i, m in enumerate(messages):
            if m.get("role") == "system" and isinstance(m.get("content"), str):
                nuevos = list(messages)
                nuevos[i] = {**m, "content": m["content"] + instruccion()}
                return nuevos
        return messages

    def _pedir(self, payload: dict) -> dict:
        """POST sin streaming: devuelve el JSON y contabiliza su `usage`."""
        t0 = time.perf_counter()
        self.ultimo_uso = None
        data = self._post(payload).json()
        self._contabilizar(data.get("usage"), payload.get("model", ""),
                           time.perf_counter() - t0)
        return data

    def preguntar_con_imagen(self, imagen_b64: str, media_type: str, pregunta: str,
                             sistema: str = "", model: str | None = None) -> str:
        """Pregunta sobre UNA imagen (base64) y devuelve el texto de Claude.

        Arma el payload a mano porque `convertir_mensajes` solo maneja texto.
        Sin `temperature` (los modelos Claude 5 la rechazan) y con el
        pensamiento apagado en Haiku, igual que `_payload`."""
        modelo = model or self.vision_model
        payload: dict = {
            "model": modelo,
            "max_tokens": 1024,
            "messages": [{"role": "user", "content": [
                {"type": "image", "source": {"type": "base64",
                                             "media_type": media_type,
                                             "data": imagen_b64}},
                {"type": "text", "text": pregunta},
            ]}],
        }
        if _sin_pensamiento(modelo):
            payload["thinking"] = {"type": "disabled"}
        if sistema:
            payload["system"] = sistema
        return respuesta_a_mensaje(self._pedir(payload)).get("content", "")

    def _contabilizar(self, usage: dict | None, model: str, secs: float) -> None:
        """Anota tokens, costo y segundos de una respuesta y los suma al
        contador persistente. Las respuestas rechazadas (refusal) también
        se cobran, así que se contabilizan antes de interpretarlas."""
        if not isinstance(usage, dict) or not usage:
            return
        usd = claude_usage.registrar(usage, model)
        self.ultimo_uso = {"proveedor": "claude", "modelo": model,
                           **claude_usage.tokens_de(usage),
                           "usd": round(usd, 6), "secs": round(secs, 2)}

    def _stream(self, payload: dict) -> Iterator[str]:
        t0 = time.perf_counter()
        self.ultimo_uso = None
        r = self._post(payload, stream=True)
        # En streaming `usage` llega en dos partes: `message_start` trae la
        # entrada y la caché; `message_delta` trae la salida acumulada.
        uso: dict = {}
        try:
            for linea in r.iter_lines(decode_unicode=True):
                if not linea or not linea.startswith("data:"):
                    continue
                try:
                    data = json.loads(linea[5:].strip())
                except json.JSONDecodeError:
                    continue
                tipo = data.get("type")
                if tipo == "message_start":
                    _fusionar_uso(uso, (data.get("message") or {}).get("usage"))
                elif tipo == "message_delta":
                    _fusionar_uso(uso, data.get("usage"))
                if tipo == "content_block_delta":
                    delta = data.get("delta") or {}
                    if delta.get("type") == "text_delta" and delta.get("text"):
                        yield delta["text"]
                elif tipo == "message_delta":
                    if (data.get("delta") or {}).get("stop_reason") == "refusal":
                        raise ClaudeError("Claude declinó la petición (refusal)",
                                          tipo="refusal")
                elif tipo == "error":
                    err = data.get("error") or {}
                    raise ClaudeError(f"Claude API (stream) {err.get('type', '')}: "
                                      f"{err.get('message', '')}",
                                      tipo=err.get("type", ""))
                elif tipo == "message_stop":
                    break
        except requests.RequestException as e:
            raise ClaudeError(f"Se cortó el stream de Claude: {e}") from e
        finally:
            r.close()
            self._contabilizar(uso, payload.get("model", ""),
                               time.perf_counter() - t0)

    def chat_with_tools(self, messages: list[dict], tools: list[dict],
                        model: str | None = None) -> dict:
        # SIN caché: las herramientas van antes del system en el prefijo y
        # cambian con cada frase (las elige el retriever), así que el prefijo
        # nunca se repite. Medido con la API real: 5 de 5 turnos de agente
        # pagaron la escritura de caché (+25 %) y ninguno la leyó.
        payload = self._payload(messages, model or self.agent_model,
                                self.max_tokens_agent, tools=tools, cache=False)
        return respuesta_a_mensaje(self._pedir(payload))

    def ping(self) -> tuple[bool, str]:
        """Petición mínima para el doctor: (ok, detalle)."""
        try:
            texto = self.chat([{"role": "user", "content": "Responde solo: ok"}])
            return True, f"responde ({self.model}): {str(texto)[:20]!r}"
        except ClaudeError as e:
            return False, str(e)

    def close(self) -> None:
        self._session.close()
