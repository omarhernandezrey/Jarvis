"""
JARVIS Local - Bucle del agente (router de intencion)

El LLM decide que herramienta usar (tool calling nativo de Claude) y JARVIS la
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
from jarvis_local.llm_client.brain import SinClaude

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
    "explicar, comparar, resumir, opinar o decidir con estos datos, o si en "
    "este turno ya usaste VARIAS herramientas, responde tú la respuesta final "
    "(breve, con el tono de siempre): lo que se hizo según los resultados y "
    "lo pedido con sus datos, sin copiarlos tal cual; en lugar de LISTO. "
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
# Ya van dos o más herramientas DISTINTAS en el turno: sus salidas pegadas no
# son una respuesta, así que no se ofrece LISTO (medido: con LISTO a la vista
# el modelo lo elegía en 4 de 10 corridas de E y salía el eco).
AVISO_VARIAS = (
    "\n\n[Sistema: este es el resultado de la herramienta. Ya usaste varias "
    "herramientas en este turno. Si falta algo de lo pedido, llama a la "
    "herramienta que falta. Si no, escribe tú la respuesta final para el "
    "usuario: qué se hizo según los resultados (si alguno dice error o no "
    "hizo efecto, dilo con honestidad) y lo que pidió con esos datos "
    "(resumir, explicar...), breve, en español, sin copiar los resultados "
    "tal cual. No repitas una llamada ya hecha.]")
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
# texto en vez de usar el canal nativo de tool_calls. Formatos vistos:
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
    valida. Devuelve el formato interno: [{"function": {name, arguments}}]."""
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


def _es_listo(texto: str) -> bool:
    """La señal LISTO es la respuesta ENTERA, no su primera palabra: «Listo,
    señor. Abrí Chrome… Resumen: …» es una síntesis y antes se descartaba
    por empezar con «Listo» (escenario E, PLAN_CEREBRO §5.4)."""
    return texto.strip(" .!¡\n").upper() == TODO_RESUELTO


def _aviso_segundo_paso(compuesta: bool, varias: bool = False) -> str:
    """Lo que se le dice a Claude junto al resultado de la herramienta.

    En una peticion simple, lo de siempre: LISTO u otra herramienta. En una
    compuesta se le pide ademas la conclusion, con la fecha y la hora a la
    vista («...y si pasa de 50 dime que hora es» no necesita herramienta).
    """
    if compuesta:
        return AVISO_COMPUESTA.format(ahora=f"{_ahora():%Y-%m-%d %H:%M}")
    if varias:
        return AVISO_VARIAS
    return AVISO_SEGUNDO_PASO


_NUMERO = re.compile(r"\d+(?:[.,]\d+)?")


def _numeros(texto: str) -> set[str]:
    """Números de un texto, normalizados: «52,3» == «52.3», «23.0» == «23»."""
    salida = set()
    for n in _NUMERO.findall(texto or ""):
        n = n.replace(",", ".")
        if "." in n:
            n = n.rstrip("0").rstrip(".")
        salida.add(n)
    return salida


def _conserva_numeros(texto: str, salidas: list[str]) -> bool:
    """¿La redacción conserva todos los números de las salidas de las
    herramientas? Es la comprobación objetiva de que no diluyó el dato."""
    necesarios = set().union(*(_numeros(s) for s in salidas)) if salidas else set()
    return necesarios <= _numeros(texto)


def resuelve_compuestas(client) -> bool:
    """Una peticion compuesta (condicion o calculo sobre el resultado de otra
    accion) puede ir entera al agente: hace falta el encadenado encendido y
    que Claude atienda ahora al agente. Con Claude en pausa o
    sin presupuesto, se queda en el camino de siempre."""
    disponible = getattr(client, "claude_para_agente", None)
    return (_encadenar_con_claude() and callable(disponible)
            and disponible() is True)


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
    cliente la expone (`ClaudeBrain.ultima_llamada`)."""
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


def _llamar_modelo(client, messages: list[dict], tools: list[dict]) -> dict:
    """Llama al cerebro (Claude) con el presupuesto de `AGENT_TIMEOUT`."""
    return _llm_con_timeout(client.chat_with_tools, messages, tools)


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


def _captura_no_ofrecida(name: str, ofrecidas: list[dict]) -> bool:
    """F7: una herramienta que captura la pantalla y la envía a Claude solo se ejecuta si el
    retriever la ofreció en ESTE turno (es decir, si lo pedido se parece a mirar la pantalla).
    Una llamada a `ver_pantalla` que el modelo se inventa sin que se la ofrecieran se rechaza."""
    from jarvis_local.tools.catalog import by_name
    contrato = by_name(name)
    if contrato is None or not contrato.ve_pantalla:
        return False
    return not any(t.get("function", {}).get("name") in contrato.all_names() for t in ofrecidas)


def _limpiar_args(name: str, args: dict) -> dict:
    """Descarta argumentos que el modelo se invento y no existen en el esquema."""
    tool = get_tool(name)
    if tool is None:
        return {}
    validos = set(tool.parameters.get("properties", {}))
    return {k: v for k, v in args.items() if k in validos}


def run_agent(client, user_message: str, history: list[dict] | None = None,
              max_steps: int = MAX_STEPS, nota: str | None = None,
              dividir: bool = True, memoria: str = "") -> AgentResult:
    """Decide y ejecuta. Texto vacio y sin herramientas = que responda el chat.

    Si la peticion pide varias acciones, se resuelve clausula por clausula:
    confiar en que el modelo pida la segunda herramienta tras la primera
    perderia la mitad de la orden si no lo hace.

    `nota`: aviso del sistema para el modelo (p. ej. transcripción de voz
    dudosa, PLAN_CEREBRO D2). Va en el system, no en el mensaje del usuario,
    y desactiva la caché de decisiones (una decisión cacheada se ejecutaría
    sin que el modelo viera el aviso).

    `dividir=False`: la petición llega entera a propósito (Claude encadena y
    partirla dejaría una cláusula sin su contexto; Jarvis lo decide).

    `memoria`: bloque de memoria persistente (perfil + última sesión). Sin él el
    agente, que contesta antes que el chat, no sabía lo que el usuario le había
    contado y lo deducía de la pantalla.
    """
    from jarvis_local.intent.parser import dividir_acciones

    if not dividir:
        return _run_simple(client, user_message, history, max_steps, nota=nota,
                           memoria=memoria)
    clausulas = dividir_acciones(user_message)
    if len(clausulas) > 1:
        return _run_encadenado(client, clausulas, history, nota=nota, memoria=memoria)
    return _run_simple(client, user_message, history, max_steps, nota=nota,
                       memoria=memoria)


def _run_encadenado(client, clausulas: list[str],
                    history: list[dict] | None,
                    nota: str | None = None, memoria: str = "") -> AgentResult:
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
                        nota=nota, memoria=memoria)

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


def _historial_para_agente(history: list[dict]) -> list[dict]:
    """Los turnos que resolvió el parser (sin tool call visible) llevan una
    nota: sin ella, el agente leía «Writer ya estaba abierta» sin llamada a
    herramienta y en el turno siguiente se «corregía» negando un resultado
    real (ejercicio en vivo, 2026-12-08). También la usa el chat directo
    (sin herramientas): ahí, sin la nota, «ver_pantalla»/memoria de un turno
    anterior parecía inventada y el modelo se retractaba."""
    salida = []
    for m in history:
        herramienta = m.get("herramienta")
        if m.get("role") == "assistant" and herramienta:
            m = {"role": "assistant",
                 "content": f"[Turno ya terminado: el sistema ejecutó «{herramienta}» "
                            f"por su cuenta y esto es lo que respondió. Es un "
                            f"resultado real; no lo repitas ni lo desmientas. Esa "
                            f"herramienta puede no estar disponible en el turno "
                            f"actual: eso no vuelve falsa la respuesta.] "
                            f"{m.get('content', '')}"}
        else:
            m = {k: v for k, v in m.items() if k != "herramienta"}
        salida.append(m)
    return salida


def _run_simple(client, user_message: str, history: list[dict] | None,
                max_steps: int, nota: str | None = None,
                memoria: str = "") -> AgentResult:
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

    # Claude elige bien entre varias candidatas: el cerebro declara cuántas.
    _top_k = getattr(client, "agent_top_k", None)
    if isinstance(_top_k, int):
        tools = select_tools(consulta, top_k=_top_k)
    else:
        tools = select_tools(consulta)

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
    from jarvis_local.llm_client.brain import PIDE_ANALISIS
    _compuesta = es_compuesta(user_message) or bool(PIDE_ANALISIS.search(user_message))
    _sin_cache = _anafora or _compuesta or bool(nota)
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
                        return AgentResult(text="\n".join(resultados_cache),
                                           tools_used=usadas_cache,
                                           pending_confirmation=True, confidence=conf)
                log_decision(user_message, conf, usadas_cache, resultados_cache,
                             "cache_hit", llm_calls=0, llm_secs=0.0)
                return AgentResult(
                    text="\n".join(resultados_cache), tools_used=usadas_cache,
                    pending_confirmation=False, confidence=conf)

    system = AGENT_SYSTEM_PROMPT
    if history and _ANAFORA.search(user_message):
        # "y en Bogota?", "abreme la segunda": sin esta pista el modelo pierde
        # el referente y llama a la herramienta con argumentos vacios.
        system += "\n\n" + CONTEXT_HINT
    if memoria:
        # Bloque congelado en la sesión (no rompe la caché de prefijo).
        system += "\n\n" + memoria
    if nota:
        system += "\n\n" + nota

    messages: list[dict] = [{"role": "system", "content": system}]
    if history:
        messages.extend(_historial_para_agente(history[-20:]))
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

    _encadenar = _encadenar_con_claude()
    _pasos_con_herramienta = 0
    _ejecutadas: list[tuple[str, dict]] = []
    _texto_final = ""
    # Con el encadenado de Claude, el tope real es PASOS_ENCADENADOS_CLAUDE
    # pasos con herramienta MÁS la vuelta en que redacta la respuesta. Antes el
    # bucle se cortaba en max_steps + 1 = 3 vueltas: con tres herramientas
    # (abrir Chrome, buscar, Wikipedia) no quedaba vuelta para la síntesis y
    # salían sus textos pegados (escenario E, PLAN_CEREBRO §5.4).
    _vueltas = max_steps + MAX_REINTENTOS
    if _encadenar:
        _vueltas = max(_vueltas, PASOS_ENCADENADOS_CLAUDE + 1 + MAX_REINTENTOS)
    for _paso in range(_vueltas):
        try:
            _t0 = _time.perf_counter()
            msg = _llamar_modelo(client, messages, tools)
            _llm_calls += 1
            _llm_secs += _time.perf_counter() - _t0
            _sumar_uso(_llm_uso, client)
        except SinClaude as e:
            # Sin Claude (sin key, sin red, tope agotado, pausa tras un fallo)
            # el agente no puede razonar. No se inventa nada: el chat dirá el
            # motivo (el mismo mensaje) y las capas deterministas ya corrieron.
            log_decision(user_message, conf, usadas, resultados,
                         f"sin_claude:{e.motivo[:80]}",
                         llm_calls=_llm_calls, llm_secs=_llm_secs, llm=_llm_uso)
            if usadas:
                break    # ya se ejecutó algo: sus resultados son la respuesta
            return AgentResult(text="", confidence=conf)
        except Exception as e:
            error_msg = str(e).lower()
            if "timeout" in error_msg or "timed out" in error_msg:
                log_decision(user_message, conf, usadas, resultados, "timeout_llm", llm_calls=_llm_calls, llm_secs=_llm_secs, llm=_llm_uso)
                return AgentResult(
                    text="Claude tardó demasiado en responder, señor. Intente de nuevo.",
                    confidence=conf)
            log_decision(user_message, conf, usadas, resultados, f"error_llm:{e}", llm_calls=_llm_calls, llm_secs=_llm_secs, llm=_llm_uso)
            return AgentResult(
                text=f"Tuve un problema técnico hablando con Claude, señor: {e}. "
                     "Intente de nuevo; si persiste, revise la API key y la "
                     "conexión con `python -m jarvis_local.doctor`.",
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
                # Ya hicimos el trabajo: la salida de las herramientas es la
                # respuesta, salvo que Claude (encadenado) haya redactado una
                # en vez de LISTO y esa redacción sea fiable:
                # - compuesta o 2+ herramientas distintas: sus salidas pegadas
                #   no responden (escenarios E y compuestas);
                # - o su texto conserva TODOS los números de las salidas. En
                #   una consulta directa la redacción perdía datos (humedad,
                #   viento, GB libres: banco SA, 5/8 → 1/8, PLAN_CEREBRO §6.1);
                #   en «resúmelo en tres puntos» o «cuál es más antiguo»
                #   (R1/R2) la redacción es justo lo pedido y sin ella salía el
                #   extracto crudo.
                varias = len(set(usadas)) >= 2
                if (_encadenar and texto
                        and getattr(client, "ultimo_proveedor", "") == "claude"
                        and not _es_listo(texto)
                        and (_compuesta or varias
                             or _conserva_numeros(texto, resultados))):
                    _texto_final = texto
                break

            # El modelo cede el turno al chat (Claude: ver prompts.NOTA_COMO_RESPONDER).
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
            if valida and _captura_no_ofrecida(name, tools):
                valida = False
                correccion = correccion_herramienta_invalida(
                    name, [t.get("function", {}).get("name", "") for t in tools])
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
                # Lo ya leído en este mismo turno (p. ej. el disco antes de
                # «borra X») se conserva junto al plan: antes, si salía en el
                # mismo paso que el borrado, se perdía (banco TD2, §5.10).
                return AgentResult(
                    text=_unir_resultados(resultados, usadas, _fallos),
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
        # peticion pedia otra accion.
        if (_encadenar and getattr(client, "ultimo_proveedor", "") == "claude"
                and _pasos_con_herramienta < PASOS_ENCADENADOS_CLAUDE
                and messages[-1].get("role") == "tool"):
            messages[-1] = {**messages[-1],
                            "content": (messages[-1]["content"]
                                        + _aviso_segundo_paso(
                                            _compuesta, len(set(usadas)) >= 2))}
            continue

        # Ya se ejecuto la herramienta: la peticion esta resuelta. Volver a
        # llamar al modelo solo para que "redacte" cuesta otros ~15 s en CPU y
        # no aporta, porque la salida de la herramienta ya viene redactada.
        # Las peticiones de varias acciones no llegan aqui: las divide
        # dividir_acciones() y cada clausula entra por su cuenta.
        break

    # Una síntesis no se cachea: el caché reproduce las herramientas y
    # devolvería sus salidas pegadas en vez de la respuesta redactada.
    if not _sin_cache and _decisiones_turno and not _texto_final:
        decision_cache.put(user_message, _decisiones_turno)

    log_decision(user_message, conf, usadas, resultados,
                 "ok" if usadas else "limite_de_pasos",
                 llm_calls=_llm_calls, llm_secs=_llm_secs, llm=_llm_uso)
    return AgentResult(text=_texto_final or _unir_resultados(resultados, usadas, _fallos),
                       tools_used=usadas,
                       confidence=conf)
