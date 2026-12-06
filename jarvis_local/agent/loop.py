"""
JARVIS Local - Bucle del agente (router de intencion)

El LLM decide que herramienta usar (tool calling nativo de Ollama) y JARVIS la
ejecuta. Este modulo es el nucleo del razonamiento: aqui se decide QUE hacer.

DISENO (cada decision viene de medir la bateria de jarvis_local/eval/, no de
suponer):

1. Las herramientas candidatas se recuperan por SIGNIFICADO (retriever.py), no
   por palabras clave. El selector lexico anterior devolvia una lista vacia
   ante lenguaje coloquial ("chamba", "pega") y entonces el agente ni se
   invocaba: el modelo nunca veia la frase. Recall@6 del retriever: 100%.

2. El LLM decide, no el retriever. El retriever solo acota el catalogo (31
   esquemas saturan a un 3B en CPU: 1-2 min y elige mal; con <=6, ~15 s y
   acierta). Cuando ninguna herramienta encaja, el modelo tiene la opcion
   explicita de no llamar ninguna y responder en texto.

3. Multi-paso real: tras ejecutar una herramienta se le devuelve el resultado al
   modelo, que puede encadenar otra ("busca trabajo y abre la primera oferta").

4. Validacion estricta con reintento: si el modelo inventa una herramienta o
   omite argumentos obligatorios, se le devuelve el error concreto y se le da
   otra oportunidad, en vez de fallar en silencio.

5. Confianza baja o argumentos incompletos -> pedir aclaracion. Nunca ejecutar
   una accion "a ver si suena".

6. Toda decision queda en un log estructurado (decisions.jsonl) para auditar.

7. Timeout de 30s por llamada al LLM: si el modelo se cuelga, el agente
   devuelve un error claro en vez de bloquear Jarvis indefinidamente.
"""
import json
import re
import threading
from dataclasses import dataclass, field

from jarvis_local.agent import decision_cache
from jarvis_local.agent.decision_log import log_decision
from jarvis_local.agent.prompts import (
    AGENT_SYSTEM_PROMPT,
    CONTEXT_HINT,
    SOLO_CHAT,
    STRUCTURED_SYSTEM_SUFFIX,
    correccion_argumentos,
    correccion_herramienta_invalida,
)
from jarvis_local.agent.registry import (
    execute,
    get_tool,
    limpiar_fallo,
    tool_names,
    ultima_fallo,
)
from jarvis_local.agent.retriever import confidence, select_tools

# TAREA C2: cada llamada al modelo cuesta 20-70 s en CPU (medido, C1). Se
# poda el bucle a lo minimo util:
#   - 1 accion simple = 1 llamada (el modelo elige la herramienta y listo).
#   - 1 reintento como maximo si la salida es invalida (antes 2).
#   - las peticiones multi-accion NO pasan por aqui: las divide
#     dividir_acciones() y cada clausula entra por su cuenta, con su propio
#     presupuesto (MAX_STEPS_ENCADENADO).
MAX_STEPS = 2               # pasos (herramientas encadenadas) por clausula
MAX_STEPS_ENCADENADO = 4    # nº maximo de clausulas de una peticion multi-accion
# Con Claude una llamada cuesta ~1 s (no 20-70 s), asi que si
# `agent.encadenar_con_claude` esta activo se le deja ver el resultado de la
# herramienta y pedir UNA mas ("mira el clima de Cali y si llueve
# recuerdamelo"). Tope duro: 2 pasos con herramienta por clausula.
PASOS_ENCADENADOS_CLAUDE = 5
TODO_RESUELTO = "LISTO"
AVISO_SEGUNDO_PASO = (
    "\n\n[Sistema: este es el resultado de la herramienta y ya se le entrega "
    "al usuario. Si la petición era una orden o una consulta directa y esto "
    "ya la resuelve, responde solo LISTO. Si el usuario pidió diagnosticar, "
    "explicar, comparar, opinar o decidir con estos datos, responde tu la "
    "conclusión razonada (breve, con el tono de siempre) en lugar de LISTO. "
    "Llama a otra herramienta si hace falta más información para cumplir lo "
    "pedido. No repitas la misma llamada.]")
# Peticion compuesta (condicion o calculo sobre el resultado): ahi si se le
# pide a Claude la conclusion, que pasa a ser la respuesta del turno.
AVISO_COMPUESTA = (
    "\n\n[Sistema: este es el resultado de la herramienta. Elige UNA opción. "
    "(1) Si el usuario pidió de forma explícita otra acción que dependía de "
    "este resultado y su condición se cumple, llama a esa herramienta. "
    "(2) Si pidió un calculo o una comparación con este resultado, o puso una "
    "condición que NO se cumple, responde en una o dos frases en español con "
    "la conclusión, usando los datos de arriba, sin preámbulos. "
    "(3) Si solo pidió este dato, responde únicamente LISTO: el resultado ya "
    "se le entrega tal cual. No repitas la misma llamada. "
    "Fecha y hora actuales: {ahora}.]")
MAX_REINTENTOS = 1          # correcciones al modelo ante salida invalida
AGENT_TIMEOUT = 300         # tope por LLAMADA al LLM, no por petición
# Cuidado con bajarlo: MEDIDO en este equipo (2 núcleos, CPU) una petición
# normal del agente tarda ~88 s SIN carga; el presupuesto existe para cortar
# un modelo COLGADO, no una respuesta lenta. Con el valor anterior (30 s) el
# agente quedaba inutilizable en producción: toda petición que superara 30 s
# moría antes de responder (lo pilló test_latency.py). El timeout HTTP del
# cliente (600 s) sigue siendo el tope absoluto.

# El modelo a veces escribe el tool call como texto en vez de usar el canal de
# tool_calls. Ese JSON no debe llegarle nunca al usuario.
_JSON_LEAK = re.compile(r'^\s*[>\s]*[{\[].*["\'](?:name|arguments|function)["\'].*[}\]]\s*$',
                        re.S)

# Referencias a turnos anteriores: activan la pista de contexto en el prompt.
_ANAFORA = re.compile(
    r'^\s*(?:y|ahora|luego|despues|entonces)\b|\b(?:eso|ese|esa|esos|esas|'
    r'lo mismo|el anterior|la anterior|la primera|la segunda|la tercera|'
    r'el primero|el segundo|ahi|alli)\b', re.IGNORECASE)


# Deicticos: palabras que senalan a algo sin nombrarlo. Una orden construida
# solo con estos no tiene objeto identificable.
# El espanol pega el cliticо al verbo ("hazlo", "buscalo", "mandalo", "ponlo"):
# esas formas tambien son ordenes sin objeto y hay que pedir aclaracion.
_MULETILLA = r'(?:\s+(?:ya|pues|porfa|porfis|parce|hermano|man|vale|si|de\s+una))*'
_VAGO = re.compile(
    r'^\s*(?:'
    r'hazlo|hazlo\s+ya|haz\s+eso|hazme\s+eso|hacelo|dale|dele|listo|eso|ahi|'
    r'(?:abre|abreme|cierra|cierralo|busca|buscalo|buscame|pon|ponlo|ponme|'
    r'dame|damelo|muestra|muestralo|muestrame|ejecuta|ejecutalo|corre|borra|'
    r'borralo|elimina|eliminalo|toma|tomalo|manda|mandalo|mandelo|envia|envialo|'
    r'reproduce|reproducelo|lanza|lanzalo|inicia|trae|traelo|dilo|dimelo|hazme)'
    r'(?:\s+(?:eso|esto|aquello|ese|esa|ahi|alli|el|la|lo|los|las|algo|'
    r'una?\s+cosa))?'
    r')' + _MULETILLA + r'\s*[.!?]*\s*$',
    re.IGNORECASE)

# "necesito ayuda con algo", "quiero hacer una cosa": peticion sin contenido.
_SIN_OBJETO = re.compile(
    r'\b(?:ayuda|ayudame|hacer|haga|necesito)\b.*\b(?:algo|una\s+cosa|eso)\b|'
    r'\b(?:algo|una\s+cosa)\b\s*[.!?]*\s*$', re.IGNORECASE)


def _consulta_de_recuperacion(message: str, history: list[dict] | None) -> str:
    """Texto con el que se BUSCAN las herramientas (no el que ve el LLM).

    Una frase anaforica no tiene contenido propio: "y en Bogota?" no se parece
    a la descripcion de ninguna herramienta, asi que el retriever no devolvia
    nada y la peticion se perdia. Se le pega el ultimo mensaje del usuario, que
    es donde esta el tema ("clima en Cali"), y asi la recuperacion funciona.
    """
    from jarvis_local.intent.parser import es_anaforica

    if not history or not es_anaforica(message):
        return message
    ultimo = next((m["content"] for m in reversed(history)
                   if m.get("role") == "user" and m.get("content")), "")
    return f"{ultimo} {message}".strip() if ultimo else message


def _es_orden_vaga(message: str) -> bool:
    """Es una ORDEN pero sin objeto: hay que preguntar, no adivinar ni callar.

    Distingue "hazlo" / "abre eso" / "mándalo pues" (ordenes incompletas ->
    aclarar) de "de que color es el cielo" (conversacion -> responder). Ambas
    dan confianza semantica baja, pero exigen respuestas opuestas: ante una
    orden incompleta, quedarse callado o divagar es el peor resultado posible.
    """
    from jarvis_local.intent.parser import _sin_tildes
    m = _sin_tildes(message.strip())  # "mándalo" -> "mandalo": el patron es ASCII
    if not m or len(m.split()) > 6:
        return False
    return bool(_VAGO.match(m) or _SIN_OBJETO.search(m))


# ─────────────────────────────────────────────────────────────────────────────
# PLAN_EJECUCION FASE C · C2 — puerta de conversación (causa raíz 1 del banco)
#
# Medido (BANCO_PRUEBAS_BASELINE §12): la confianza del retriever para charla
# ("vos sí sos bacano", "cuál es tu color favorito") va de 0,40 a 0,54; para
# una petición legítima de herramienta ("necesito sombrilla en Cali",
# "vacantes de electricista"), de 0,46 a 0,66. Los rangos SE SOLAPAN de 0,46 a
# 0,54: ningún umbral de un solo escalar los separa (subir el umbral mata
# peticiones reales; bajarlo deja pasar charla). No es un problema de
# calibración, es un problema de forma de la señal.
#
# En vez de un umbral de similitud, se reconoce la FORMA de la charla dirigida
# a JARVIS (pregunta sobre sí mismo, piropo, hipotético, pedir una sugerencia
# u opinión sin tema factual) — no el tema. Determinista, 0 ms: se decide
# ANTES de tocar el retriever, así una charla nunca paga ni el embedding de
# selección de herramientas ni, mucho menos, una llamada al LLM.
_CHARLA_DIRIGIDA_A_JARVIS = re.compile(
    r'\b(?:sos|eres)\s+(?:bacano|bacana|genial|el\s+mejor|la\s+mejor|un\s+crack|'
    r'una\s+verraquera|verraco|verraca)\b'                                  # piropo
    r'|\bcual\s+es\s+tu\b[^.?!]{0,25}\bfavorit[oa]s?\b'                     # "tu X favorito/a"
    r'|\bcomo\s+te\s+(?:sientes|sentis|va|encuentras|estas)\b'              # "cómo te sientes/sentís"
    r'|\bque\s+tal\s+(?:estas|te\s+va|andas)\b'
    r'|\bsi\s+fueras\s+(?:humano|persona|de\s+carne\s+y\s+hueso)\b'         # hipotético
    r'|\b(?:cuentame|dime|dame)\s+(?:un\s+|una\s+)?(?:dato|cosa)\s+'
    r'(?:curios[oa]|interesante|random|rar[oa])\b'                          # "dato curioso" (no "chiste": ese sí es tool)
    r'|\bque\s+se\s+te\s+ocurre\b|\bque\s+me\s+recomiendas\s+para\b'        # pedir sugerencia
    r'|\b(?:opin\w+|piens\w+|cre[eé]s?)\b.{0,30}\b(?:de\s+el|del|sobre)\s+'
    r'(?:este\s+|el\s+|ese\s+)?(?:clima|tiempo|calor|frio)\b',              # opinión sobre el clima
    re.IGNORECASE)


def _es_conversacion_directa(message: str) -> bool:
    """Charla dirigida a JARVIS (piropo, pregunta sobre sí mismo, hipotético,
    pedir sugerencia/dato sin tema factual) que no necesita ni el catálogo ni
    el retriever: va derecho a generación de chat."""
    from jarvis_local.intent.parser import _sin_tildes
    m = _sin_tildes(message.strip())
    if not m or len(m.split()) > 20:
        return False
    return bool(_CHARLA_DIRIGIDA_A_JARVIS.search(m))


@dataclass
class AgentResult:
    text: str
    tools_used: list[str] = field(default_factory=list)
    pending_confirmation: bool = False
    needs_clarification: bool = False
    confidence: float = 0.0


def _arguments(call: dict) -> dict:
    """Los argumentos pueden venir como dict o como string JSON."""
    args = call.get("function", {}).get("arguments", {})
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except json.JSONDecodeError:
            return {}
    return args if isinstance(args, dict) else {}


# Un modelo debil a veces "llama" a la herramienta escribiendo el JSON en el
# texto en vez de usar el canal nativo de tool_calls de Ollama. Formatos vistos:
#   <tool_call>{"name": "clima", "arguments": {"city": "Cali"}}</tool_call>
#   {"name": "clima", "arguments": {"city": "Cali"}}
#   {"function": {"name": "clima", "arguments": {...}}}
# Se rescata SOLO si el nombre extraido es una herramienta realmente ofrecida.


def _objetos_json(texto: str) -> list[str]:
    """Subcadenas `{...}` con llaves balanceadas (ignora llaves dentro de
    strings). Las expresiones regulares no cuentan anidamiento; esto si."""
    objetos: list[str] = []
    profundidad = 0
    inicio = -1
    en_string = False
    escape = False
    for i, ch in enumerate(texto):
        if en_string:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                en_string = False
            continue
        if ch == '"':
            en_string = True
        elif ch == "{":
            if profundidad == 0:
                inicio = i
            profundidad += 1
        elif ch == "}" and profundidad > 0:
            profundidad -= 1
            if profundidad == 0 and inicio >= 0:
                objetos.append(texto[inicio:i + 1])
    return objetos


# Respuesta que es SOLO un corchete: "[llama clima(city="Cali")]",
# "[Llamada a organizar_ventanas con accion="minimizar_todo"]".
_LLAMADA_EN_TEXTO = re.compile(r'^\s*\[([^\[\]]+)\]\s*$')
_ARG_EN_TEXTO = re.compile(
    r'(\w+)\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^\s,()]+))')


def _args_de_texto(texto: str) -> dict:
    """`city="Cali", nivel=50` -> {"city": "Cali", "nivel": 50}."""
    args: dict = {}
    for m in _ARG_EN_TEXTO.finditer(texto or ""):
        clave, comillas_dobles, comillas_simples, suelto = m.groups()
        if suelto is None:
            args[clave] = comillas_dobles if comillas_dobles is not None else comillas_simples
        elif suelto.lower() in ("true", "false"):
            args[clave] = suelto.lower() == "true"
        else:
            try:
                args[clave] = int(suelto)
            except ValueError:
                try:
                    args[clave] = float(suelto)
                except ValueError:
                    args[clave] = suelto
    return args


def _salvage_tool_calls(content: str, ofrecidas: list[dict]) -> list[dict]:
    """Extrae una llamada a herramienta escrita como texto. [] si no hay una
    valida. Devuelve el mismo formato que Ollama: [{"function": {name, arguments}}]."""
    if not content:
        return []
    nombres = {t.get("function", {}).get("name") for t in ofrecidas}

    # Notacion de los ejemplos del prompt: [llama clima(city="Cali")]. Solo
    # si el corchete es TODA la respuesta, nombra exactamente una herramienta
    # ofrecida y no la niega.
    m = _LLAMADA_EN_TEXTO.match(content)
    if m and not re.match(r'\s*no\b', m.group(1), re.IGNORECASE):
        dentro = m.group(1)
        citadas = [n for n in nombres if n and re.search(rf'\b{re.escape(n)}\b', dentro)]
        if len(citadas) == 1:
            resto = dentro.split(citadas[0], 1)[1]
            return [{"function": {"name": citadas[0],
                                  "arguments": _args_de_texto(resto)}}]
    if "{" not in content:
        return []

    for blob in _objetos_json(content):
        try:
            data = json.loads(blob)
        except (json.JSONDecodeError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        fn = data.get("function") if isinstance(data.get("function"), dict) else data
        name = fn.get("name") if isinstance(fn, dict) else None
        if name not in nombres:
            continue
        args = fn.get("arguments", fn.get("parameters", {}))
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except (json.JSONDecodeError, ValueError):
                args = {}
        return [{"function": {"name": name,
                              "arguments": args if isinstance(args, dict) else {}}}]
    return []


def _clean_text(text: str) -> str:
    """Descarta la respuesta si el modelo filtro un tool call como texto."""
    t = (text or "").strip()
    if not t or _JSON_LEAK.match(t):
        return ""
    return t


# ─────────────────────────────────────────────────────────────────────────────
# PLAN_EJECUCION FASE D · D3 — salida estructurada (JSON Schema de Ollama).
#
# En vez del tool calling nativo (`tools=[...]` + canal `tool_calls`, que el 3B
# a veces escribe como texto y hay que RESCATAR — ver _salvage_tool_calls), se
# restringe la generación con `format=<schema>`: el modelo SOLO puede emitir un
# JSON que lo cumple. La decisión "¿herramienta o texto?" queda en una sola
# llamada, sin rescate ni reintento por formato.
#
# Se mide si de verdad baja rescates/reintentos (jarvis_local/eval/
# measure_structured.py). Si no mejora, se deja apagado y se dice.

def _es_conmutable(tools: list[dict]) -> list[str]:
    return [t.get("function", {}).get("name", "") for t in tools
            if t.get("function", {}).get("name")]


def _schema_decision(tools: list[dict]) -> dict:
    """JSON Schema de la decisión del router: usar una herramienta (de la lista
    acotada por el retriever) o responder en texto."""
    return {
        "type": "object",
        "properties": {
            "accion": {"type": "string", "enum": ["usar_herramienta", "responder"]},
            "herramienta": {"type": "string", "enum": _es_conmutable(tools)},
            "argumentos": {"type": "object"},
            "respuesta": {"type": "string"},
        },
        "required": ["accion"],
    }


def _decidir_estructurado(client, messages: list[dict], tools: list[dict],
                          model: str | None = None) -> dict:
    """Una llamada con `format`. Devuelve el MISMO shape que
    `client.chat_with_tools` ({role, content, tool_calls}) para que el resto de
    `_run_simple` no cambie."""
    msg = client.chat_structured(messages, _schema_decision(tools), model=model) or {}
    raw = msg.get("content", "") or ""
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        # El modelo no devolvió JSON pese al `format`: se trata como texto.
        return {"role": "assistant", "content": raw, "tool_calls": []}
    if not isinstance(data, dict):
        return {"role": "assistant", "content": raw, "tool_calls": []}

    accion = str(data.get("accion", "")).strip().lower()
    nombre = data.get("herramienta")
    args = data.get("argumentos")
    args = args if isinstance(args, dict) else {}
    validos = set(_es_conmutable(tools))
    if accion == "usar_herramienta" and nombre in validos:
        return {"role": "assistant", "content": "",
                "tool_calls": [{"function": {"name": nombre, "arguments": args}}]}
    # "responder", o eligió una herramienta que no está en la lista -> texto.
    return {"role": "assistant",
            "content": str(data.get("respuesta", "") or ""),
            "tool_calls": []}


def _encadenar_con_claude() -> bool:
    from jarvis_local.config import get_config
    return bool(get_config().get("agent", {}).get("encadenar_con_claude", False))


def _ahora():
    """Reloj inyectable (los tests lo fijan)."""
    from datetime import datetime
    return datetime.now()


def _unir_resultados(resultados: list[str], herramientas: list[str],
                     fallos: list[bool]) -> str:
    """Une los textos de las herramientas del turno.

    Un error cuya MISMA herramienta tuvo éxito después en el turno es un
    intento superado (WolframAlpha «no entendió» y luego sí): se descarta.
    Si todas las llamadas de esa herramienta fallaron, el error se queda.
    """
    if len(fallos) != len(resultados):
        return "\n".join(resultados)
    conservar = []
    for i, texto in enumerate(resultados):
        superado = fallos[i] and any(
            herramientas[j] == herramientas[i] and not fallos[j]
            for j in range(i + 1, len(resultados)))
        if not superado:
            conservar.append(texto)
    return "\n".join(conservar)


def _aviso_segundo_paso(compuesta: bool) -> str:
    """Lo que se le dice a Claude junto al resultado de la herramienta.

    En una peticion simple, lo de siempre: LISTO u otra herramienta. En una
    compuesta se le pide ademas la conclusion, con la fecha y la hora a la
    vista («...y si pasa de 50 dime que hora es» no necesita herramienta).
    """
    if not compuesta:
        return AVISO_SEGUNDO_PASO
    return AVISO_COMPUESTA.format(ahora=f"{_ahora():%Y-%m-%d %H:%M}")


def resuelve_compuestas(client) -> bool:
    """Una peticion compuesta (condicion o calculo sobre el resultado de otra
    accion) puede ir entera al agente: hace falta el encadenado encendido y
    que Claude atienda ahora al agente. Con Ollama, o con Claude en pausa o
    sin presupuesto, se queda en el camino de siempre."""
    disponible = getattr(client, "claude_para_agente", None)
    return (_encadenar_con_claude() and callable(disponible)
            and disponible() is True)


def _salida_estructurada_activa() -> bool:
    from jarvis_local.config import get_config
    return bool(get_config().get("agent", {}).get("structured_output", False))


# ─────────────────────────────────────────────────────────────────────────────
# PLAN_EJECUCION FASE D · D4 — fallback de modelo del router.
#
# `ollama.router_fallback` estaba en config y sin cablear. Si el modelo
# principal del router falla TÉCNICAMENTE —no responde (timeout/conexión) o no
# está descargado (Ollama 404)— se reintenta UNA vez la MISMA petición con el
# modelo de fallback. NO cubre el fallo de una herramienta: eso no es cosa del
# modelo.

def _router_fallback() -> str:
    from jarvis_local.config import get_config
    return str(get_config().get("ollama", {}).get("router_fallback", "") or "").strip()


def _llm_con_timeout(fn, *args, **kwargs):
    """Llama al LLM con el presupuesto de `AGENT_TIMEOUT` segundos.

    La constante existía pero nadie la usaba: el único límite real era el
    timeout HTTP del cliente (600 s), así que un modelo que se colgaba dejaba a
    JARVIS esperando DIEZ MINUTOS con la conversación parada. Si se agota el
    tiempo se lanza un TimeoutError que el resto del bucle ya trata como fallo
    técnico (reintento con el modelo de respaldo / mensaje al usuario).
    """
    from jarvis_local.config import get_config

    segundos = (get_config().get("agent") or {}).get("timeout", AGENT_TIMEOUT)
    box = {}

    def _corre():
        try:
            box["valor"] = fn(*args, **kwargs)
        except BaseException as e:  # se re-lanza en el hilo principal
            box["error"] = e

    hilo = threading.Thread(target=_corre, daemon=True)
    hilo.start()
    hilo.join(segundos)
    if hilo.is_alive():
        raise TimeoutError(
            f"el modelo tardó más de {segundos}s en responder (AGENT_TIMEOUT)")
    if "error" in box:
        raise box["error"]
    return box.get("valor")


_CAMPOS_USO = ("input_tokens", "output_tokens",
               "cache_creation_input_tokens", "cache_read_input_tokens")


def _sumar_uso(acumulado: dict, client) -> None:
    """Suma al turno la medición de la última llamada al modelo, si el
    cliente la expone (`HybridClient.ultima_llamada`)."""
    llamada = getattr(client, "ultima_llamada", None)
    if not isinstance(llamada, dict):
        return
    acumulado["proveedor"] = llamada.get("proveedor", "")
    acumulado["modelo"] = llamada.get("modelo", "")
    for campo in _CAMPOS_USO:
        if campo in llamada:
            acumulado[campo] = acumulado.get(campo, 0) + int(llamada[campo])
    if "usd" in llamada:
        acumulado["usd"] = round(acumulado.get("usd", 0.0) + float(llamada["usd"]), 6)


def _llamar_modelo(client, messages: list[dict], tools: list[dict],
                   structured: bool) -> tuple[dict, bool]:
    """Llama al router. Devuelve (msg, uso_fallback). Reintenta con
    `router_fallback` si el principal falla técnicamente."""
    def _do(model):
        if structured:
            return _decidir_estructurado(client, messages, tools, model=model)
        return _llm_con_timeout(client.chat_with_tools, messages, tools, model=model)

    try:
        return _do(None), False
    except Exception as e_primario:
        fb = _router_fallback()
        if not fb:
            raise
        try:
            return _do(fb), True
        except Exception:
            # El error del principal suele ser más informativo que el del
            # fallback (que puede fallar por otra causa).
            raise e_primario from None


def _validar(name: str, args: dict) -> tuple[bool, str]:
    """Valida la llamada contra el esquema. (valida, mensaje_de_correccion)."""
    tool = get_tool(name)
    if tool is None:
        return False, correccion_herramienta_invalida(name, tool_names())

    requeridos = tool.parameters.get("required", [])
    faltantes = [r for r in requeridos
                 if r not in args or args[r] in (None, "", [])]
    if faltantes:
        return False, correccion_argumentos(name, faltantes)
    return True, ""


def _limpiar_args(name: str, args: dict) -> dict:
    """Descarta argumentos que el modelo se invento y no existen en el esquema."""
    tool = get_tool(name)
    if tool is None:
        return {}
    validos = set(tool.parameters.get("properties", {}))
    return {k: v for k, v in args.items() if k in validos}


def run_agent(client, user_message: str, history: list[dict] | None = None,
              max_steps: int = MAX_STEPS, *, structured: bool | None = None) -> AgentResult:
    """Decide y ejecuta. Texto vacio y sin herramientas = que responda el chat.

    Si la peticion pide varias acciones, se resuelve clausula por clausula: el
    modelo de 3B no encadena por su cuenta (medido: 0/2), asi que confiar en que
    pida la segunda herramienta tras la primera perderia la mitad de la orden.

    `structured` (D3): None = lo decide config `agent.structured_output`;
    True/False = fuerza salida estructurada o tool calling (lo usa el
    medidor jarvis_local/eval/measure_structured.py).
    """
    from jarvis_local.intent.parser import dividir_acciones

    if structured is None:
        structured = _salida_estructurada_activa()
    clausulas = dividir_acciones(user_message)
    if len(clausulas) > 1:
        return _run_encadenado(client, clausulas, history, structured=structured)
    return _run_simple(client, user_message, history, max_steps, structured=structured)


def _run_encadenado(client, clausulas: list[str],
                    history: list[dict] | None, *, structured: bool = False) -> AgentResult:
    """Ejecuta cada accion de la peticion, en orden."""
    from jarvis_local.intent.parser import es_anaforica

    usadas: list[str] = []
    textos: list[str] = []
    ctx = list(history or [])

    for clausula in clausulas[:MAX_STEPS_ENCADENADO]:
        # El contexto acumulado solo se le pasa a la clausula si lo NECESITA
        # ("abre la primera oferta" -> hay que saber de que lista). Una clausula
        # autonoma ("abre Chrome") no lo necesita, y darselo empeora las cosas:
        # el modelo pequeno se distrae con el resultado anterior (el parte del
        # clima) y deja de llamar a la herramienta.
        necesita_ctx = es_anaforica(clausula)
        r = _run_simple(client, clausula, ctx if necesita_ctx else None, MAX_STEPS,
                        structured=structured)

        if r.pending_confirmation:
            # Una accion de riesgo corta la cadena: el usuario debe decidir
            # antes de que sigamos actuando en su nombre.
            return AgentResult(text="\n".join([*textos, r.text]),
                               tools_used=usadas + r.tools_used,
                               pending_confirmation=True, confidence=r.confidence)

        usadas.extend(r.tools_used)
        if r.text:
            textos.append(r.text)
            ctx = [*ctx, {"role": "user", "content": clausula},
                   {"role": "assistant", "content": r.text}]

    return AgentResult(text="\n".join(textos), tools_used=usadas,
                       confidence=confidence(clausulas[0]))


def _run_simple(client, user_message: str, history: list[dict] | None,
                max_steps: int, *, structured: bool = False) -> AgentResult:
    # Para RECUPERAR herramientas, una frase anaforica no se sostiene sola:
    # "y en Bogota?" no se parece a ninguna herramienta, asi que el retriever
    # devolvia lista vacia y la peticion moria en conversacion. Se recupera con
    # el turno anterior pegado ("clima en Cali" + "y en Bogota?"), que si tiene
    # el contenido semantico. El LLM sigue recibiendo el mensaje original.
    consulta = _consulta_de_recuperacion(user_message, history)

    # PLAN_EJECUCION FASE C · C2 — puerta de conversación: se decide ANTES de
    # tocar el retriever (ni siquiera se calcula su `confidence`, que también
    # es un embedding). Charla dirigida a JARVIS -> generación de chat directa.
    if _es_conversacion_directa(user_message):
        log_decision(user_message, 0.0, [], [], "conversacion_directa")
        return AgentResult(text="", confidence=0.0)

    conf = confidence(consulta)

    # Orden sin objeto ("hazlo", "buscalo", "mandalo pues"): preguntar, nunca
    # adivinar ni fabricar. Antes solo se cortaba SIN historial; el banco de
    # pruebas encontro que basta un turno previo ("hola") para saltarse el
    # guardia y que el chat invente ("hazlo" -> "la respuesta es 45").
    # Una orden puramente deictica no gana nada con el historial: no hay
    # antecedente accion+objeto. Solo se deja pasar cuando HAY historial Y la
    # frase es anaforica ("abreme la segunda", "abre eso" tras "muestrame las
    # fotos"): ahi el contexto si puede resolverla. Sin historial, cualquier
    # orden vaga -> aclarar.
    from jarvis_local.intent.parser import es_anaforica
    if _es_orden_vaga(user_message) and not (history and es_anaforica(user_message)):
        texto = ("¿Qué desea que haga exactamente, señor? Necesito que me "
                 "precise la acción o el objeto.")
        log_decision(user_message, conf, [], [texto], "aclaracion_orden_vaga")
        return AgentResult(text=texto, needs_clarification=True, confidence=conf)

    # Un modelo grande (Claude) elige bien entre más candidatas; el 3B local
    # se confunde con más de TOP_K. El cliente híbrido declara su preferencia.
    _top_k = getattr(client, "agent_top_k", None)
    _claude = getattr(client, "claude_disponible", None)
    _con_claude = callable(_claude) and _claude() is True
    if isinstance(_top_k, int) and _con_claude:
        tools = select_tools(consulta, top_k=_top_k)
    else:
        tools = select_tools(consulta)

    # PLAN_EJECUCION FASE E · E0 — presupuesto de memoria: bge-m3 ya no se
    # vuelve a tocar este turno. Si la RAM disponible está por debajo del
    # umbral, se suelta de memoria ANTES de la llamada a llama, para que el
    # router no compita con el embedding por la RAM (docs/OPERACION_MEMORIA.md).
    # Con Claude de router no hay modelo local que cargar: bge-m3 se queda.
    from jarvis_local.agent import memory_guard
    if not _con_claude and memory_guard.ajustado():
        memory_guard.soltar_embeddings()

    if not tools:
        # Nada plausible ni semanticamente: es conversacion. No se gasta una
        # llamada al LLM con el catalogo de herramientas.
        log_decision(user_message, conf, [], [], "sin_herramientas_plausibles")
        return AgentResult(text="", confidence=conf)

    # --- CACHE DE DECISIONES (C6) ---
    # Frase repetida en poco tiempo -> reusar la herramienta elegida la ultima
    # vez y saltarse los 20-70 s de tool-calling. La EJECUCION siempre se
    # rehace (datos frescos). No aplica a frases anaforicas (el referente
    # cambia) ni a ordenes vagas.
    _anafora = bool(history and _ANAFORA.search(user_message))
    # Una peticion compuesta tampoco se cachea: que herramienta sigue depende
    # del dato de HOY (la condicion puede cumplirse una vez y otra no).
    from jarvis_local.intent.parser import es_compuesta
    from jarvis_local.ollama_client.hybrid import PIDE_ANALISIS
    _compuesta = es_compuesta(user_message) or bool(PIDE_ANALISIS.search(user_message))
    _sin_cache = _anafora or _compuesta
    if not _sin_cache:
        cacheado = decision_cache.get(user_message)
        if cacheado is not None:
            nombres = {t.get("function", {}).get("name") for t in tools}
            # todo-o-nada: si falta alguna de las herramientas cacheadas
            # (catalogo cambio, o no entro en el recorte del retriever para
            # este mensaje), no se reproduce una secuencia parcial -- se cae
            # al camino normal del LLM.
            if all(c_tool in nombres for c_tool, _c_args in cacheado):
                usadas_cache: list[str] = []
                resultados_cache: list[str] = []
                for c_tool, c_args in cacheado:
                    texto, pendiente = execute(c_tool, c_args)
                    usadas_cache.append(c_tool)
                    resultados_cache.append(texto)
                    if pendiente:  # accion de riesgo: no se encadena mas
                        log_decision(user_message, conf, usadas_cache, resultados_cache,
                                     "cache_hit_pendiente_confirmacion", llm_calls=0, llm_secs=0.0)
                        return AgentResult(text=texto, tools_used=usadas_cache,
                                           pending_confirmation=True, confidence=conf)
                log_decision(user_message, conf, usadas_cache, resultados_cache,
                             "cache_hit", llm_calls=0, llm_secs=0.0)
                return AgentResult(
                    text="\n".join(resultados_cache), tools_used=usadas_cache,
                    pending_confirmation=False, confidence=conf)

    system = AGENT_SYSTEM_PROMPT
    if structured:
        system += STRUCTURED_SYSTEM_SUFFIX
    if history and _ANAFORA.search(user_message):
        # "y en Bogota?", "abreme la segunda": sin esta pista el modelo pierde
        # el referente y llama a la herramienta con argumentos vacios.
        system += "\n\n" + CONTEXT_HINT

    messages: list[dict] = [{"role": "system", "content": system}]
    if history:
        messages.extend(history[-20:])
    messages.append({"role": "user", "content": user_message})

    usadas: list[str] = []
    resultados: list[str] = []
    _fallos: list[bool] = []   # paralelo a `resultados`: ese texto fue un error
    reintentos = 0
    _decisiones_turno: list[tuple[str, dict]] = []  # para decision_cache (C6)

    # Instrumentacion (C1): nº de llamadas al LLM y tiempo total en ellas.
    # Un turno de 1 accion deberia hacer 1 sola llamada; mas de 2-3 indica un
    # bucle de reintentos o multi-paso que no termina.
    import time as _time
    _llm_calls = 0
    _llm_secs = 0.0
    _llm_uso: dict = {}   # proveedor, modelo, tokens y costo del turno

    _fallback_usado = False
    _encadenar = _encadenar_con_claude()
    _pasos_con_herramienta = 0
    _ejecutadas: list[tuple[str, dict]] = []
    _texto_final = ""
    for _paso in range(max_steps + MAX_REINTENTOS):
        try:
            _t0 = _time.perf_counter()
            msg, _fb = _llamar_modelo(client, messages, tools, structured)
            _llm_calls += 1
            _llm_secs += _time.perf_counter() - _t0
            _sumar_uso(_llm_uso, client)
            if _fb and not _fallback_usado:
                _fallback_usado = True
                log_decision(user_message, conf, usadas, resultados,
                             f"fallback_de_modelo:{_router_fallback()}",
                             llm_calls=_llm_calls, llm_secs=_llm_secs, llm=_llm_uso)
        except Exception as e:
            # Timeout o error de conexión: devolver error claro
            error_msg = str(e).lower()
            _suf = " (con fallback)" if _router_fallback() else ""
            if "timeout" in error_msg or "timed out" in error_msg:
                log_decision(user_message, conf, usadas, resultados, f"timeout_llm{_suf}", llm_calls=_llm_calls, llm_secs=_llm_secs, llm=_llm_uso)
                return AgentResult(
                    text="El modelo tardó demasiado en responder, señor. Intente de nuevo.",
                    confidence=conf)
            # FASE J · J2: "tuve un inconveniente" no decía qué pasó ni qué
            # hacer — el caso más común (Ollama caído) sí se puede detectar
            # y dar una acción concreta, no una disculpa vacía.
            if ("connection refused" in error_msg or "connect call failed" in error_msg
                    or "connecterror" in error_msg or "conexión rehusada" in error_msg
                    or "no connection could be made" in error_msg):
                log_decision(user_message, conf, usadas, resultados, f"sin_conexion_ollama{_suf}", llm_calls=_llm_calls, llm_secs=_llm_secs, llm=_llm_uso)
                return AgentResult(
                    text="No pude hablar con Ollama, señor: parece que no está "
                         "corriendo. Arránquelo con `ollama serve` (o revise que "
                         "el servicio esté activo) e intente de nuevo.",
                    confidence=conf)
            log_decision(user_message, conf, usadas, resultados, f"error_llm{_suf}:{e}", llm_calls=_llm_calls, llm_secs=_llm_secs, llm=_llm_uso)
            return AgentResult(
                text=f"Tuve un problema técnico hablando con el modelo, señor: {e}. "
                     "Intente de nuevo; si persiste, revise que Ollama esté "
                     "corriendo y accesible.",
                confidence=conf)
        calls = msg.get("tool_calls") or []
        contenido = msg.get("content", "")

        # El modelo escribio el tool call como texto en vez de usar el canal
        # nativo: rescatarlo si es una herramienta valida (modelos debiles lo
        # hacen; sin esto se perderia la accion y caeria a conversacion).
        if not calls:
            rescatadas = _salvage_tool_calls(contenido, tools)
            if rescatadas:
                calls = rescatadas
                contenido = ""   # el JSON crudo no debe quedar en el historial
                log_decision(user_message, conf, usadas, resultados,
                             "tool_call_rescatado", llm_calls=_llm_calls,
                             llm_secs=_llm_secs, llm=_llm_uso)

        # --- El modelo no llamo a ninguna herramienta ---
        if not calls:
            texto = _clean_text(contenido)
            if usadas:
                # Ya hicimos el trabajo: la salida de las herramientas ES la
                # respuesta. La excepcion es la peticion compuesta resuelta
                # por Claude: si en esta misma llamada redacto la conclusion
                # (un calculo sobre el dato, una condicion que no se cumple),
                # esa es la respuesta y no cuesta ninguna llamada mas. En una
                # peticion simple su texto solo diluiria el dato (medido: 10
                # de 22 simples cambiaban la salida por una parafrasis).
                if (_encadenar and _compuesta and texto
                        and getattr(client, "ultimo_proveedor", "") == "claude"
                        and not texto.strip().upper().startswith(TODO_RESUELTO)):
                    _texto_final = texto
                break

            # El modelo cede el turno al chat (Claude: ver prompts.NOTA_CLAUDE).
            # No es una respuesta: no debe llegar al usuario ni al historial.
            if texto.strip(" .\n").upper() == SOLO_CHAT:
                log_decision(user_message, conf, [], [], "cede_al_chat",
                             llm_calls=_llm_calls, llm_secs=_llm_secs, llm=_llm_uso)
                return AgentResult(text="", confidence=conf)

            # Sin herramientas y sin texto util: no sabemos que quiere.
            if not texto:
                log_decision(user_message, conf, [], [], "sin_respuesta", llm_calls=_llm_calls, llm_secs=_llm_secs, llm=_llm_uso)
                return AgentResult(text="", confidence=conf)

            # Texto sin herramientas: puede ser una negativa honesta, una
            # pregunta de aclaracion o conversacion. Todas son validas.
            aclara = texto.rstrip().endswith("?")
            log_decision(user_message, conf, [], [texto],
                         "aclaracion" if aclara else "respuesta_en_texto",
                         llm_calls=_llm_calls, llm_secs=_llm_secs, llm=_llm_uso)
            return AgentResult(text=texto, needs_clarification=aclara,
                               confidence=conf)

        messages.append({"role": "assistant", "content": contenido,
                         "tool_calls": calls})

        detener = False
        repetida = False
        for call in calls:
            name = call.get("function", {}).get("name", "")
            args = _arguments(call)

            # --- Validacion estricta + reintento ---
            valida, correccion = _validar(name, args)
            if not valida:
                reintentos += 1
                if reintentos > MAX_REINTENTOS:
                    log_decision(user_message, conf, usadas, resultados,
                                 f"invalida_tras_reintentos:{name}",
                                 llm_calls=_llm_calls, llm_secs=_llm_secs, llm=_llm_uso)
                    return AgentResult(
                        text=("No consegui entender que necesita exactamente, "
                              "señor. ¿Puede reformularlo?"),
                        needs_clarification=True, confidence=conf)
                messages.append({"role": "tool", "name": name,
                                 "content": correccion})
                detener = True  # volver a preguntarle al modelo
                break

            args = _limpiar_args(name, args)
            if _pasos_con_herramienta and (name, args) in _ejecutadas:
                # Segundo paso que repite la llamada del primero: no se
                # ejecuta dos veces la misma accion.
                repetida = True
                break
            limpiar_fallo()
            texto, pendiente = execute(name, args)
            _fallos.append(ultima_fallo())
            _ejecutadas.append((name, args))
            usadas.append(name)
            resultados.append(texto)

            if pendiente:  # accion de riesgo: espera /confirmar
                log_decision(user_message, conf, usadas, resultados,
                             "pendiente_confirmacion",
                             llm_calls=_llm_calls, llm_secs=_llm_secs, llm=_llm_uso)
                return AgentResult(
                    text=(_unir_resultados(resultados, usadas, _fallos)
                          if _pasos_con_herramienta else texto),
                    tools_used=usadas, pending_confirmation=True, confidence=conf)

            # C6: recordar la ELECCION (no el resultado) para la proxima vez
            # que se pida esto mismo. Las anaforicas no se cachean. Se
            # acumula aqui y se guarda TODA la secuencia de una vez al
            # terminar el turno (mas abajo) -- antes cada llamada
            # sobrescribia la anterior con un solo put(), así que un turno
            # con varias herramientas ("busca trabajo y abre la primera
            # oferta") sólo recordaba la última: un repeat exacto de la
            # frase dentro del TTL reejecutaba solo esa, perdiendo las
            # demás en silencio.
            if not _anafora:
                _decisiones_turno.append((name, args))

            messages.append({"role": "tool", "name": name, "content": texto})

        if detener:
            continue
        if repetida:
            break
        _pasos_con_herramienta += 1

        # Encadenado (solo si lo acaba de resolver Claude y esta activado):
        # una vuelta mas para que decida, con el resultado a la vista, si la
        # peticion pedia otra accion. Ollama nunca entra aqui.
        if (_encadenar and getattr(client, "ultimo_proveedor", "") == "claude"
                and _pasos_con_herramienta < PASOS_ENCADENADOS_CLAUDE
                and messages[-1].get("role") == "tool"):
            messages[-1] = {**messages[-1],
                            "content": (messages[-1]["content"]
                                        + _aviso_segundo_paso(_compuesta))}
            continue

        # Ya se ejecuto la herramienta: la peticion esta resuelta. Volver a
        # llamar al modelo solo para que "redacte" cuesta otros ~15 s en CPU y
        # no aporta, porque la salida de la herramienta ya viene redactada.
        # Las peticiones de varias acciones no llegan aqui: las divide
        # dividir_acciones() y cada clausula entra por su cuenta.
        break

    if not _sin_cache and _decisiones_turno:
        decision_cache.put(user_message, _decisiones_turno)

    log_decision(user_message, conf, usadas, resultados,
                 "ok" if usadas else "limite_de_pasos",
                 llm_calls=_llm_calls, llm_secs=_llm_secs, llm=_llm_uso)
    return AgentResult(text=_texto_final or _unir_resultados(resultados, usadas, _fallos),
                       tools_used=usadas,
                       confidence=conf)
