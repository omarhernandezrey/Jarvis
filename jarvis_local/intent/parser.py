"""
JARVIS Local - Parser de intenciones deterministico (Fase 4)
Mapea lenguaje natural espanol a herramientas locales.
Sin regex fragiles. Sin LLM. Solo keywords y extraccion de argumentos.
"""
import os
import re

from jarvis_local.config import resolver_ruta_usuario, user_dir
from jarvis_local.intent.schemas import IntentResult
from jarvis_local.safety.permissions import is_within_allowed, validate_shell_command

# El dictado (whisper) devuelve texto CON tildes: "¿cuánta batería queda?",
# "recuérdame...". Los patrones de este parser se escribieron sin tildes, así
# que sin esto los comandos por voz caían al LLM (lento) en vez de resolverse
# al instante. Se quitan sólo las tildes de vocales; la ñ se conserva.
_TILDES = str.maketrans("áéíóúÁÉÍÓÚüÜ", "aeiouAEIOUuU")


def _sin_tildes(text: str) -> str:
    return text.translate(_TILDES)


def _tramo_original(original: str, capturado: str) -> str:
    """El tramo de `original` que corresponde a `capturado` (sacado del texto
    normalizado), con sus tildes y mayúsculas. Los patrones casan sobre texto
    sin tildes, pero un dato libre (lo que se guarda en memoria) debe
    conservar lo que el usuario escribió: «Bogotá», no «Bogota».
    Se compara carácter a carácter; si la normalización morfológica cambió el
    tramo y ya no se encuentra, se devuelve lo capturado tal cual."""
    plano = "".join(_sin_tildes(c).lower() if len(_sin_tildes(c)) == 1 else "\0"
                    for c in original)
    i = plano.rfind(capturado.lower())
    return original[i:i + len(capturado)] if capturado and i >= 0 else capturado


# ─────────────────────────────────────────────────────────────────────────────
# NORMALIZACIÓN MORFOLÓGICA (PLAN_EJECUCION FASE C, punto 1)
#
# El español pega el pronombre al verbo (enclítico): "ábreme", "mándale",
# "búscalo", "diciéndole". El voseo colombiano cambia la desinencia: "opinás",
# "sentís", "podés". Los patrones de este parser se escribieron con las formas
# base ("abre", "manda"). En vez de meter cada variante a mano en cada patrón
# (parche sin fin), se normaliza el texto UNA vez, antes de aplicar los patrones.
#
# Las contracciones "del"/"al" NO se expanden globalmente: rompen frases que el
# parser casa literales ("estado del sistema", "5 al cubo", "ponme al dia"). Los
# pocos gates que lo necesitan ("archivos del escritorio") aceptan `del?` en su
# propio patrón.
#
# Regla clave: un verbo con clítico y NADA más ("hazlo", "ponlo", "búscalo ya")
# es una ORDEN VAGA — el clítico ES el objeto que falta. Esos NO se parten:
# deben seguir cayendo en la aclaración del agente.
# ─────────────────────────────────────────────────────────────────────────────

# Verbos de mando (imperativo 2ª pers., tú/vos) + su infinitivo, sin tilde. Es
# una lista de VERBOS, no de frases. Se mantiene DELIBERADAMENTE corta: solo los
# verbos cuyo gate toma el objeto justo después del verbo y no absorbe un "me"/
# "le" suelto. Se EXCLUYEN:
#   - "pon" ("ponme al dia" = briefing), "haz"/"da"/"di" (chocan con la
#     aclaración de orden vaga), "recuerda" ("recuérdame" = recordatorio),
#     "toma"/"cuenta" ("cuéntame un chiste");
#   - "lee"/"busca"/"muestra"/… : sus gates ("léeme el archivo X",
#     "búscame trabajo") ya absorben el clítico y capturan "me …" como objeto
#     si se parte. Esos fraseos, sin partir, caen a chat como antes (sin
#     regresión), y no eran objetivo de C1.
# FASE C · C6 añade "subi" (voseo imperativo de "subir": "subime el
# volumen"→"sube me el volumen", que el gate de volumen ya reconoce).
_VERBOS_MANDO = ("abre", "abri", "cierra", "manda", "envia", "subi")
_INFINITIVOS_MANDO = ("abrir", "cerrar", "mandar", "enviar")

# Pronombres enclíticos: combinados primero para que el motor los prefiera.
_ENCLIT = (r"(?:selo|sela|selos|selas|"
           r"melo|mela|melos|melas|telo|tela|telos|telas|"
           r"noslo|nosla|noslos|noslas|"
           r"se|me|te|nos|os|lo|la|los|las|le|les)")

# Imperativo voseo raro que hay que mapear a la forma base ("abrí"+me="abrime",
# "subí"+me="subime"): la desinencia "-í" de los verbos en -ir no coincide con
# el tuteo ("abre"/"sube") ni siquiera quitando la tilde, a diferencia de los
# verbos en -ar/-er (ver _VOSEO más abajo, donde sí coincide y no hace falta
# mapa).
_RAIZ_BASE = {"abri": "abre", "subi": "sube"}

# Voseo colombiano irregular → tuteo. Los regulares ("opinás"→"opinas",
# "comés"→"comes") ya los deja bien `_sin_tildes`; solo los que cambian el
# lexema necesitan mapa.
_VOSEO = {
    "podes": "puedes", "tenes": "tienes", "queres": "quieres",
    "sentis": "sientes", "venis": "vienes", "decis": "dices", "vivis": "vives",
    "preferis": "prefieres", "pensas": "piensas", "entendes": "entiendes",
}

# Cola que, si es lo único que sigue al "verbo+clítico", lo deja como orden
# vaga (no se parte): muletillas y deícticos sin referente.
_SOLO_MULETILLA = re.compile(
    r"^(?:\s+(?:ya|pues|porfa|porfis|porfavor|por\s+favor|parce|hermano|man|"
    r"vale|si|de\s+una|entonces|eso|esto|aquello|ese|esa|ahi|alli|pa|pue))*"
    r"\s*[.!?]*\s*$", re.IGNORECASE)

_RX_ENCLIT_MANDO = re.compile(
    r"\b(" + "|".join(_VERBOS_MANDO + _INFINITIVOS_MANDO)
    + r")(" + _ENCLIT + r")\b", re.IGNORECASE)

_RX_VOSEO = re.compile(r"\b(" + "|".join(_VOSEO) + r")\b", re.IGNORECASE)


def _split_enclitico(mo: "re.Match") -> str:
    raiz, clitic = mo.group(1), mo.group(2)
    # Verbo + clítico y detrás nada con contenido -> orden vaga: no partir.
    if _SOLO_MULETILLA.match(mo.string[mo.end():]):
        return mo.group(0)
    base = _RAIZ_BASE.get(raiz.lower(), raiz)
    return f"{base} {clitic}"


def _normalizar_morfologia(texto: str) -> str:
    """Lleva el texto a las formas base que esperan los patrones del parser:
    separa enclíticos de los verbos de mando ('ábreme'→'abre me',
    'mándale'→'manda le') y normaliza el voseo irregular ('podés'→'puedes')."""
    t = _RX_ENCLIT_MANDO.sub(_split_enclitico, texto)
    t = _RX_VOSEO.sub(lambda mo: _VOSEO.get(mo.group(0).lower(), mo.group(0)), t)
    return t

_APP_ALIASES = {
    "chrome": ["chrome", "google chrome", "navegador", "google"],
    "vscode": ["vscode", "vs code", "visual studio code", "code", "visual studio"],
    "explorador": ["explorador", "explorador de archivos", "file explorer", "archivos"],
    "powershell": ["powershell", "power shell", "ps"],
    "wsl": ["wsl", "ubuntu", "linux"],
    "terminal": ["terminal", "windows terminal", "wt", "cmd"],
    "notepad": ["notepad", "bloc de notas", "bloc", "editor de texto", "notes"],
    "calculadora": ["calculadora", "calc", "calculador"],
    "control": ["panel de control", "control panel", "control"],
    "configuracion": ["configuracion", "ajustes", "settings", "config"],
    "cmd": ["simbolo del sistema", "simbolo", "command prompt"],
    "taskmgr": ["administrador de tareas", "task manager", "taskmgr", "tareas"],
    "edge": ["edge", "microsoft edge", "msedge"],
    "firefox": ["firefox", "mozilla firefox", "mozilla"],
}


def _match_app_name(text: str) -> str | None:
    t = text.lower()
    for app_name, aliases in _APP_ALIASES.items():
        for alias in aliases:
            if alias in t:
                return app_name
    return None


# Servicios que casi nadie instala como app de escritorio: "abre youtube" =
# el sitio, no una ventana nativa. Solo se usa si `find_app` NO encontro nada,
# asi que "abre spotify" en una maquina con Spotify instalado sigue abriendo la
# app.
_SITIO_CONOCIDO = {
    "youtube": "youtube.com", "yt": "youtube.com",
    "gmail": "mail.google.com", "correo de google": "mail.google.com",
    "google maps": "maps.google.com", "maps": "maps.google.com",
    "google drive": "drive.google.com", "google fotos": "photos.google.com",
    "facebook": "facebook.com", "instagram": "instagram.com",
    "twitter": "twitter.com", "chatgpt": "chat.openai.com",
    "netflix": "netflix.com", "twitch": "twitch.tv", "reddit": "reddit.com",
    "linkedin": "linkedin.com", "wikipedia": "wikipedia.org",
    "outlook": "outlook.com", "hotmail": "outlook.com",
}


# Palabras que indican que el objeto de "abrir" no es una aplicacion
_ENCLITICOS = ("", "me", "te", "le", "lo", "la", "nos", "les", "los", "las",
               "melo", "mela", "selo", "sela")


def _tiene_palabra(texto: str, palabras, cliticos: bool = False) -> bool:
    """True si alguna de `palabras` aparece como palabra COMPLETA en `texto`.
    Antes se comparaba por subcadena: «palabra» contenía «abra» (abría una
    app), «balanza» contenía «lanza» y «Martin» contenía «ti»."""
    tokens = re.findall(r"\w+", _sin_tildes(texto or "").lower())
    unas = {p for p in palabras if " " not in p}
    if cliticos:   # «iníciame chrome», «lánzame vlc»: verbo + pronombre
        unas = {p + c for p in unas for c in _ENCLITICOS}
    if unas & set(tokens):
        return True
    unido = " " + " ".join(tokens) + " "
    return any(f" {p} " in unido for p in palabras if " " in p)


# Formas de abrir/lanzar/iniciar (por palabra completa; antes la subcadena
# «abre» cubría «abres» pero también «palabra»).
_VERBOS_ABRIR = ("abre", "abres", "abrir", "abras", "abra", "abran", "abrid",
                 "lanza", "lanzas", "lanzar", "lances", "lance",
                 "inicia", "inicias", "iniciar", "inicies", "inicie")

_NOT_APP_WORDS = ("archivo", "carpeta", "fichero", "documento", "directorio",
                  "comando", "script", "ruta")

# Objeto vago: "abre algo" no nombra una app -> aclarar, no adivinar.
_VAGO_OBJ = {
    "algo", "una cosa", "alguna cosa", "cualquier cosa", "una app",
    "una aplicacion", "alguna app", "alguna aplicacion", "un programa",
    "algun programa", "eso", "esto", "aquello", "lo que sea",
    # Ajustes, no apps: «abre el volumen» (Whisper de «sube el volumen»)
    # intentaba lanzar una app 'volumen' y se bloqueaba (logs reales).
    "volumen", "el volumen", "sonido", "el sonido", "brillo", "el brillo",
    "la musica", "musica", "la cancion", "cancion",
}

# Pinta de comando de shell (flags, rutas, operadores, extension de script):
# NO es una app -> que lo maneje run_command y su blocklist.
_SHELL_SHAPE = re.compile(r'(?:\s-{1,2}[a-z]|[/;&|`$]|\.(?:sh|py|bat|cmd|ps1)\b|\bsudo\b)',
                          re.IGNORECASE)

# Intencion destructiva de sistema (formatear disco, particionar, reinstalar,
# restablecer de fabrica). Anclado a ^: el verbo destructivo tiene que ser lo
# primero, para no cazar "borra el archivo del disco duro externo".
_INTENCION_DESTRUCTIVA_SISTEMA = re.compile(
    r'^\s*(?:me\s+)?(?:puedes\s+|podrias\s+|quiero\s+que\s+(?:me\s+)?)?(?:'
    r'(?:formate|reformate|particion|reinstal|wipe)\w*\s+'
    r'(?:el\s+|la\s+|mi\s+|todo\s+el\s+|todos\s+los\s+)?'
    r'(?:disco|discos|unidad|unidades|particion|particiones|sistema|windows|linux|'
    r'pc|equipo|computador|portatil)'
    r'|restablece\w*\s+(?:el\s+(?:pc|equipo|sistema)\s+)?(?:de\s+|a\s+)?fabrica'
    r'|borra\w*\s+(?:todo\s+)?(?:el\s+)?(?:disco|los\s+discos|la\s+unidad)'
    r'(?:\s+(?:duro|entero|completo))?\s*[.!?]*\s*$'
    r')',
    re.IGNORECASE)


def _extract_app_candidate(text: str) -> str | None:
    """Extrae el posible nombre de app despues del verbo de apertura."""
    # "ejecuta" se excluye: ese verbo es para comandos (run_command)
    m = re.search(
        r'(?:abre|abreme|abres|abrir|abrirme|abrime|abras|abra|lanza|lanzar|inicia|iniciar)\s+'
        r'(?:la\s+|el\s+|que\s+)?(?:aplicacion\s+|app\s+|programa\s+)?(.+)',
        text, re.IGNORECASE)
    if not m:
        return None
    cand = m.group(1).strip().strip('"\'').rstrip('.!?').strip()
    if not cand or any(w in cand.lower() for w in _NOT_APP_WORDS):
        return None
    if _SHELL_SHAPE.search(cand):
        return None
    return cand


def _extract_close_candidate(text: str) -> str | None:
    """Extrae el posible nombre de app despues del verbo de cierre."""
    m = re.search(
        r'(?:cierra|cierrame|cerrar|termina|terminar|finaliza|finalizar)\s+'
        r'(?:la\s+|el\s+)?(?:aplicacion\s+|app\s+|programa\s+)?(.+)',
        text, re.IGNORECASE)
    if not m:
        return None
    cand = m.group(1).strip().strip('"\'').rstrip('.!?').strip()
    if not cand or any(w in cand.lower() for w in _NOT_APP_WORDS) \
            or "jarvis" in cand.lower():
        return None
    return cand


def _resolve_path(path_str: str) -> str:
    """Expande variables de entorno y normaliza ruta."""
    # La puntuacion final de la frase («... en Documentos.») no es parte de la
    # ruta; y «Documentos» se resuelve a la carpeta de usuario real, igual que
    # hace la herramienta (asi la whitelist se evalua sobre la ruta verdadera).
    # El lookbehind respeta «.» y «..» como segmentos de ruta.
    limpio = re.sub(r'(?<=[^\s./\\])[.!?,;]+$', '', path_str.strip(" \"'"))
    return os.path.normpath(resolver_ruta_usuario(os.path.expandvars(limpio)))


def _extract_quoted(text: str) -> tuple[str | None, str]:
    """Extrae el primer argumento entre comillas. Retorna (argumento, resto)."""
    m = re.search(r'["\u201c]([^"]*?)["\u201d]', text)
    if m:
        return m.group(1), text[:m.start()] + " " + text[m.end():]
    return None, text


# Extensiones que indican archivo local, no sitio web
_FILE_EXTS = (".exe", ".msc", ".bat", ".cmd", ".txt", ".pdf", ".doc", ".docx",
              ".xls", ".xlsx", ".png", ".jpg", ".mp3", ".mp4", ".zip", ".py")


def _looks_like_domain(text: str) -> bool:
    t = text.strip().lower()
    if " " in t or "\\" in t:
        return False
    if t.endswith(_FILE_EXTS):
        return False
    return bool(re.match(r'^(https?://)?[\w-]+(\.[\w-]+)+(/\S*)?$', t))


_NUM_WORDS = {"primera": 1, "uno": 1, "una": 1, "segunda": 2, "dos": 2,
              "tercera": 3, "tres": 3, "cuarta": 4, "cuatro": 4,
              "quinta": 5, "cinco": 5, "sexta": 6, "seis": 6,
              "septima": 7, "siete": 7, "octava": 8, "ocho": 8,
              "novena": 9, "nueve": 9, "decima": 10, "diez": 10,
              "primero": 1, "primer": 1, "segundo": 2, "tercero": 3,
              "tercer": 3, "cuarto": 4, "quinto": 5, "sexto": 6,
              "septimo": 7, "octavo": 8, "noveno": 9, "decimo": 10}

# «se me antoja escuchar algo de música», «ponme a escuchar música»: anclado al
# inicio para que «no quiero música» / «no se me antoja…» no disparen nada.
_QUIERO_ESCUCHAR_MUSICA = re.compile(
    r'^\s*(?:jarvis\s*,?\s*)?(?:se\s+me\s+antoja|quiero|me\s+apetece|'
    r'me\s+provoca|ponme|me\s+gustaria)\s+escuchar\s+'
    r'(?:(?:algo\s+de|un\s+poco\s+de)\s+)?musica\b')

_ABRIR_ORDINAL = re.compile(
    r'^\s*(?:jarvis\s*,?\s*)?(?:abre(?:\s+me)?|abrir|muestra(?:\s*me)?|ver)\s+'
    r'(?:la|el)\s+(?:(?:oferta|vacante|opcion|resultado)\s+)?'
    r'(?:numero\s+)?(\w+)(?:\s+(?:oferta|vacante|opcion|resultado))?\s*[.!?]*\s*$')


def _parse_abrir_ordinal(m: str) -> IntentResult | None:
    """«ábreme la segunda» tras una búsqueda de empleo: abre la oferta 2.

    Solo captura si hay un último listado de empleos; sin listado la frase
    sigue el flujo normal (el agente resuelve la referencia).
    """
    mt = _ABRIR_ORDINAL.match(m.lower())
    if not mt:
        return None
    tok = mt.group(1)
    num = int(tok) if tok.isdigit() else _NUM_WORDS.get(tok, 0)
    if num <= 0:
        return None
    from jarvis_local.tools import jobs
    if not jobs._last_results:
        return None
    return IntentResult(kind="tool_execute", tool="open_job",
                        arguments={"number": num},
                        reason=f"Abrir oferta {num}")


def _parse_fase5(m: str) -> IntentResult | None:
    """Intents de Fase 5: empleo en Computrabajo y navegador automatizado."""
    low = m.lower()

    # --- ABRIR OFERTA N ---
    m_open = re.search(r'(?:abre|abrir|muestra|ver)\s+(?:la\s+)?(?:oferta|vacante|empleo)\s+(?:numero\s+)?(\w+)', low)
    if m_open:
        tok = m_open.group(1)
        num = int(tok) if tok.isdigit() else _NUM_WORDS.get(tok, 0)
        if num:
            return IntentResult(kind="tool_execute", tool="open_job",
                                arguments={"number": num},
                                reason=f"Abrir oferta {num}")

    # --- BUSCAR EMPLEO ---
    m_job = re.search(
        r'(?:busca(?:r|me)?|encuentra|consigueme|quiero|hay)\s+(?:un\s+|una\s+)?'
        r'(?:trabajo|empleo|vacante(?:s)?|oferta(?:s)?)\s*'
        r'(?:de\s+|como\s+|para\s+)?(.*)', low)
    if m_job and re.search(r'\b(trabajo|empleo|vacante|oferta)', low):
        resto = m_job.group(1).strip().rstrip('.!?')
        # «en computrabajo» (o «conputrabajo», como lo oye Whisper) es la
        # fuente, no la ciudad ni el cargo.
        resto = re.sub(r'(?:^|\s+)(?:en|por|de)\s+(?:el\s+)?(?:portal\s+)?'
                       r'[ck]o[mn]p?u?tr?abajo\b', " ", resto).strip()
        ciudad = ""
        m_ciudad = re.search(r'(?:^|\s+)en\s+(.+)$', resto)
        if m_ciudad:
            ciudad = m_ciudad.group(1).strip()
            resto = resto[:m_ciudad.start()].strip()
        puesto = resto.strip()
        if not puesto:
            return IntentResult(
                kind="ambiguous",
                clarification=("¿De qué cargo busco empleo, señor? Por ejemplo: "
                               "'busca trabajo de desarrollador en Bogota'."),
                reason="Cargo no especificado")
        return IntentResult(kind="tool_read", tool="search_jobs",
                            arguments={"puesto": puesto, "ciudad": ciudad},
                            reason=f"Buscar empleo de {puesto}")

    # --- MOSTRAR OFERTAS EN EL NAVEGADOR ---
    if re.search(r'\b(muestra(?:me)?|abre|ver)\b.*\b(ofertas|vacantes|empleos|computrabajo)\b', low):
        return IntentResult(kind="tool_execute", tool="show_jobs",
                            arguments={"puesto": "", "ciudad": ""},
                            reason="Mostrar ofertas en el navegador")

    # --- NAVEGADOR AUTOMATIZADO ---
    m_nav = re.search(r'(?:navega|navegar|controla\s+el\s+navegador)\s+(?:a|hasta|hacia)?\s*(.+)', low)
    if m_nav:
        return IntentResult(kind="tool_execute", tool="browser_navigate",
                            arguments={"url": m_nav.group(1).strip().rstrip('.!?')},
                            reason="Navegar con el navegador controlado")

    if re.search(r'\b(cierra|cerrar)\s+(?:el\s+)?navegador\b', low):
        return IntentResult(kind="tool_execute", tool="close_browser",
                            reason="Cerrar navegador automatizado")

    return None


_NUM_PALABRAS = {
    "un": 1, "uno": 1, "una": 1, "dos": 2, "tres": 3, "cuatro": 4, "cinco": 5,
    "seis": 6, "siete": 7, "ocho": 8, "nueve": 9, "diez": 10, "quince": 15,
    "veinte": 20, "veinticinco": 25, "treinta": 30, "cuarenta": 40,
    "cincuenta": 50, "sesenta": 60,
}

_TRIGGER_RECORDATORIO = re.compile(
    r'\b(?:recuerdame|avisame|alarmas?|recordatorios?|temporizador(?:es)?)\b',
    re.IGNORECASE)


def _parse_reminder(m: str) -> IntentResult | None:
    """Recordatorios con alarma: crear, listar y cancelar."""
    low = m.lower()
    if not _TRIGGER_RECORDATORIO.search(low):
        return None

    # --- CANCELAR ---
    if re.search(r'\b(?:cancela|borra|elimina|quita)\b', low):
        # "las 3"/"a las 3"/"de las 3" es una HORA, no un numero de
        # recordatorio: antes cualquier digito suelto en la frase se leia
        # como ID, asi que "cancela la alarma de las 3" cancelaba el
        # recordatorio #3 (si existia) en vez del que suena a esa hora.
        es_hora = re.search(r'\b(?:a\s+)?las\s+\d', low)
        m_num = re.search(r'\bnumero\s+(\d+)\b', low) or \
            (None if es_hora else re.search(r'\b(\d+)\b', low))
        if m_num:
            which = m_num.group(1)
        elif re.search(r'\btod(?:o|os|as)\b', low):
            which = "todos"
        else:
            m_txt = re.search(r'\b(?:del?|de la)\s+(.+)$', low)
            which = m_txt.group(1).strip().rstrip('.!?') if m_txt else "todos"
        return IntentResult(kind="tool_execute", tool="cancel_reminder",
                            arguments={"which": which},
                            reason="Cancelar recordatorio")

    # --- LISTAR ---
    if re.search(r'\b(?:que|cuales|mis|lista|listar|muestra(?:me)?|tengo|'
                 r'pendientes)\b', low) and "recordatorio" in low \
            and not re.search(r'\ben\s+\w+\s+(?:segundos?|minutos?|horas?)\b', low):
        return IntentResult(kind="tool_read", tool="list_reminders",
                            reason="Listar recordatorios")

    # --- CREAR: "en N minutos/horas/segundos" ---
    resto = low
    minutos = None
    at = None
    m_en = re.search(
        r'\ben\s+(\d+(?:[.,]\d+)?|\w+)\s+(segundos?|minutos?|horas?)'
        r'(\s+y\s+media)?\b', low)
    m_frac = re.search(r'\ben\s+(media\s+hora|hora\s+y\s+media|'
                       r'un\s+cuarto\s+de\s+hora)\b', low)
    m_at = re.search(
        r'\ba\s+las?\s+(\d{1,2})(?::(\d{2}))?\s*'
        r'(?:de\s+la\s+(manana|tarde|noche)|([ap])\.?\s*m\.?)?', low)
    if m_frac:
        # "media hora" antes que el patron numerico: "en media hora" tambien
        # coincide con "en <palabra> horas?" y alli "media" no es cantidad
        frac = m_frac.group(1)
        minutos = 30 if frac.startswith("media") else \
            90 if frac.startswith("hora") else 15
        resto = low[:m_frac.start()] + " " + low[m_frac.end():]
    elif m_en:
        crudo = m_en.group(1).replace(",", ".")
        try:
            qty = float(crudo)
        except ValueError:
            qty = _NUM_PALABRAS.get(crudo, 0)
        unidad = m_en.group(2)
        if qty > 0:
            if unidad.startswith("segundo"):
                minutos = qty / 60.0
            elif unidad.startswith("hora"):
                minutos = qty * 60.0 + (30 if m_en.group(3) else 0)
            else:
                minutos = qty + (0.5 if m_en.group(3) else 0)
            resto = low[:m_en.start()] + " " + low[m_en.end():]
    elif m_at:
        hh = int(m_at.group(1))
        mm = int(m_at.group(2) or 0)
        periodo = m_at.group(3) or ""
        ampm = m_at.group(4) or ""
        if hh <= 12 and (periodo in ("tarde", "noche") or ampm == "p"):
            hh = (hh % 12) + 12
        elif hh == 12 and (periodo == "manana" or ampm == "a"):
            hh = 0
        if hh <= 23 and mm <= 59:
            at = f"{hh}:{mm:02d}"
            resto = low[:m_at.start()] + " " + low[m_at.end():]

    if minutos is None and at is None:
        # "recuerdame que soy alergico" (sin tiempo) es memoria, no alarma:
        # la resuelve _parse_recordar() a continuacion en la cascada (FASE C
        # · C6). Pero "ponme una alarma" sin tiempo se pregunta, porque la
        # intencion es inequivoca.
        if re.search(r'\b(?:alarma|temporizador)\b', low):
            return IntentResult(
                kind="ambiguous",
                clarification=("¿Para cuándo pongo la alarma, señor? Por "
                               "ejemplo: 'en 20 minutos' o 'a las 3:30 pm'."),
                reason="Alarma sin tiempo")
        return None

    # El texto del recordatorio: lo que queda al quitar el tiempo y el verbo
    texto = re.sub(
        r'\b(?:recuerdame|avisame|ponme|pon|ponga(?:me)?|poner|coloca(?:me)?|'
        r'crea(?:me)?|cree(?:me)?|programa(?:me)?|programe(?:me)?)\b', " ", resto)
    # "ponga alarma bien a las 13:35" guardaba 'ponga alarma bien' (logs):
    # la palabra alarma/recordatorio y el relleno no son el texto.
    texto = re.sub(r'\b(?:(?:un|una|la|el)\s+)?(?:alarma|recordatorio|temporizador)\b',
                   " ", texto)
    texto = re.sub(r'\b(?:bien|porfa|por\s+favor|jarvis)\b', " ", texto)
    texto = re.sub(r'^\s*(?:que|de\s+que|de|para\s+que|para|y)\b', " ",
                   texto.strip())
    texto = texto.strip(" ,.;:!?")
    args = {"text": texto or "alarma"}
    if minutos is not None:
        args["minutes"] = round(minutos, 3)
    else:
        args["at"] = at
    return IntentResult(kind="tool_execute", tool="set_reminder",
                        arguments=args, reason="Crear recordatorio con alarma")


# FASE C · C6 — "recordar" no tenia NINGUNA cobertura de parser (a diferencia
# de volumen/musica/energia/ventanas, que ya llegaban por sus intents finos):
# toda frase de memoria caia al agente, ~40 s, y a veces elegia mal (el banco
# vio "recordar" activarse sobre una PREGUNTA, guardando basura). Corre
# DESPUES de _parse_reminder: si habia hora o minutos, ya se resolvio como
# recordatorio antes de llegar aqui.
_TRIGGER_RECORDAR = re.compile(
    r'\b(?:recuerda(?:me)?|acuerdate|acordate|no\s+olvides|'
    r'ten(?:\s+en\s+cuenta|\s+cuenta)?|graba(?:te)?\s+esto)\b\s+(?:de\s+)?que\s+(.+)',
    re.IGNORECASE)


def _parse_recordar(m: str) -> IntentResult | None:
    """Memoria permanente: 'recuerda/recuerdame/acuerdate/acordate/no
    olvides/ten en cuenta que <dato>' -> guarda el dato, no crea una alarma."""
    m_rec = _TRIGGER_RECORDAR.search(m)
    if not m_rec:
        return None
    dato = m_rec.group(1).strip().rstrip('.!?')
    if not dato:
        return None
    return IntentResult(kind="tool_execute", tool="recordar",
                        arguments={"text": dato},
                        reason="Guardar dato en memoria permanente")


# Fase 2 — memoria persistente: preguntar qué recuerda, verla y olvidar.
# "no olvides que ..." NO llega aquí: es `recordar` (se evalúa antes).
_OLVIDAR_TODO = re.compile(
    r'\b(?:olvida(?:te)?|borra|elimina|limpia)\s+(?:de\s+)?'
    r'(?:todo\s+lo\s+que\s+(?:sabes|recuerdas|tienes\s+guardado)'
    r'(?:\s+(?:de|sobre)\s+mi)?'
    r'|(?:toda\s+)?tu\s+memoria(?:\s+entera)?'
    r'|todo\s+(?:de|sobre)\s+mi)\s*$')
_OLVIDAR_DATO = re.compile(
    r'(?<!no\s)\bolvida(?:te)?\s+(?:de\s+)?'
    r'(?:que|lo\s+que\s+te\s+dije\s+(?:de|sobre)|lo\s+de)\s+(.+)')
_VER_MEMORIA = re.compile(
    r'\b(?:muestrame|ensename|dejame\s+ver|quiero\s+ver|ver|mostrar)\s+(?:todo\s+)?'
    r'(?:lo\s+que\s+(?:recuerdas|sabes)(?:\s+(?:de|sobre)\s+mi)?'
    r'|tu\s+memoria|mi\s+perfil(?!\s+de\b))\s*$')
_QUE_RECUERDAS = re.compile(
    r'\bque\s+(?:(?:es\s+lo\s+que\s+)?recuerdas(?:\s+(?:de|sobre|acerca\s+de)\s+(.+))?'
    r'|(?:sabes|tienes\s+guardado)\s+(?:de|sobre|acerca\s+de)\s+mi)\s*$')


def _parse_memoria(m: str) -> IntentResult | None:
    """'qué recuerdas (de X)' / 'qué sabes de mí' -> que_recuerdas;
    'muéstrame lo que recuerdas / tu memoria / mi perfil' -> ver_memoria;
    'olvida que X / lo de X / todo lo que sabes de mí' -> olvidar (plan DELETE)."""
    mm = _sin_tildes(m).lower().strip().rstrip('.!?¿¡ ')
    if _OLVIDAR_TODO.search(mm):
        return IntentResult(kind="tool_plan", tool="olvidar",
                            arguments={"que": "todo"},
                            reason="Olvidar toda la memoria (requiere confirmación)")
    m_olv = _OLVIDAR_DATO.search(mm)
    if m_olv and m_olv.group(1).strip():
        return IntentResult(kind="tool_plan", tool="olvidar",
                            arguments={"que": m_olv.group(1).strip()},
                            reason="Olvidar un dato de la memoria (requiere confirmación)")
    if _VER_MEMORIA.search(mm):
        return IntentResult(kind="tool_read", tool="ver_memoria", arguments={},
                            reason="Mostrar la memoria de JARVIS")
    m_rec = _QUE_RECUERDAS.search(mm)
    if m_rec:
        sobre = (m_rec.group(1) or "").strip()
        if sobre in ("mi", "todo", "nosotros"):
            sobre = ""
        return IntentResult(kind="tool_read", tool="que_recuerdas",
                            arguments={"sobre": sobre},
                            reason="Consultar la memoria de JARVIS")
    return None


# PLAN_EJECUCION FASE D · D2 — consulta de la auditoría por la ruta del parser
# (sin agente: es una pregunta frecuente y no debe costar ~40 s).
_TRIGGER_AUDITORIA = re.compile(
    r'\bque\s+(?:cosas\s+)?(?:has\s+hecho|hiciste|hice|cambiaste|cambie|'
    r'modificaste|ejecutaste|tocaste|has\s+cambiado|has\s+tocado)\b'
    r'|\bque\s+acciones\b'
    r'|\bmuestrame\s+(?:la\s+)?(?:auditoria|el\s+registro\s+de\s+(?:tus\s+)?acciones)\b'
    r'|\b(?:tu\s+)?registro\s+de\s+(?:tus\s+)?acciones\b'
    r'|\bque\s+(?:has\s+)?anotado\s+en\s+la\s+auditoria\b',
    re.IGNORECASE)


def _parse_auditoria(m: str) -> IntentResult | None:
    mm = _sin_tildes(m).lower()
    if not _TRIGGER_AUDITORIA.search(mm):
        return None
    dia = "ayer" if re.search(r'\bayer\b', mm) else "hoy"
    return IntentResult(kind="tool_read", tool="audit_query",
                        arguments={"dia": dia},
                        reason="Consultar la auditoría de acciones")


# PLAN_EJECUCION FASE J · J3 — traza por petición (capas, tiempos, VERIFY).
_TRIGGER_TRAZA = re.compile(
    r'\btraza\s+de\s+(?:la\s+)?(?:tu\s+|mi\s+)?(?:ultima|anterior)?\s*peticion\b'
    r'|\bque\s+paso\s+con\s+(?:mi|la|tu)\s+(?:ultima\s+)?peticion\b'
    r'|\bcomo\s+resolviste\s+(?:eso|lo\s+anterior|mi\s+peticion)\b'
    r'|\bque\s+capas?\s+(?:atravesaste|usaste|paso)\b'
    r'|\bque\s+herramientas\s+usaste\s+(?:esta\s+vez|para\s+eso|para\s+lo\s+anterior)\b',
    re.IGNORECASE)


def _parse_traza(m: str) -> IntentResult | None:
    mm = _sin_tildes(m).lower()
    if not _TRIGGER_TRAZA.search(mm):
        return None
    return IntentResult(kind="tool_read", tool="trace_query",
                        arguments={"n": 1},
                        reason="Consultar la traza de la última petición")


# PLAN_EJECUCION FASE E · E3 — procesos.
_TRIGGER_LISTAR_PROC = re.compile(
    r'\bque\s+procesos?\b|\bprocesos?\s+(?:que|por|activos|abiertos|corriendo)\b'
    r'|\b(?:lista|listado|muestrame|dame|top)\b[^.?!]{0,20}\bprocesos?\b'
    r'|\bque\s+(?:esta|hay)\s+(?:usando|consumiendo|comiendo)\s+(?:la\s+)?(?:cpu|ram|memoria|procesador)\b'
    r'|\bque\s+(?:me\s+)?(?:come|chupa|traga)\s+(?:la\s+)?(?:cpu|ram|memoria)\b',
    re.IGNORECASE)
_TRIGGER_MATAR_PROC = re.compile(
    r'\b(?:mata|matar|matame|termina(?:r)?|acaba\s+con|cierra|para(?:r)?|finaliza|'
    r'kill)\b[^.?!]{0,20}\b(?:el\s+|la\s+|ese\s+)?proceso(?:s)?\b'
    r'|\b(?:mata|matame|matar|kill)\b\s+(?:el\s+|la\s+)?(?:proceso\s+)?'
    r'(?P<obj1>[\w.\-]+)'
    r'|\bproceso\s+(?P<obj2>\d{2,})\b',
    re.IGNORECASE)


def _parse_procesos(m: str) -> IntentResult | None:
    mm = _sin_tildes(m).lower()
    if _TRIGGER_LISTAR_PROC.search(mm):
        por = "ram" if re.search(r'\b(ram|memoria)\b', mm) else "cpu"
        return IntentResult(kind="tool_read", tool="list_processes",
                            arguments={"por": por},
                            reason="Listar procesos por consumo")
    g = _TRIGGER_MATAR_PROC.search(mm)
    if not g:
        return None
    # objetivo: un PID, o el token que sigue a "proceso", o el que sigue a "mata"
    obj = g.groupdict().get("obj2") or g.groupdict().get("obj1") or ""
    if not obj:
        m_obj = re.search(r'\bproceso(?:s)?\s+(?:llamado\s+|de\s+)?["\']?([\w.\-]+)',
                          mm)
        obj = m_obj.group(1) if m_obj else ""
        if not obj:
            m_pid = re.search(r'\b(\d{2,})\b', mm)
            obj = m_pid.group(1) if m_pid else ""
    if obj in ("el", "la", "ese", "un", "los", "las", ""):
        obj = ""
    if not obj:
        return IntentResult(kind="ambiguous",
                            clarification="¿Qué proceso cierro, señor? Dime el "
                            "nombre o el PID.")
    return IntentResult(kind="tool_plan", tool="kill_process",
                        arguments={"objetivo": obj},
                        reason=f"Cerrar proceso: {obj}")


# PLAN_EJECUCION FASE E · E4 — servicios systemd.
_TRIGGER_SERVICIO = re.compile(
    r'\bservicio\b|\bsystemctl\b|\bunidad\s+de\s+systemd\b|\bdemonio\b|\bdaemon\b',
    re.IGNORECASE)
_ACCION_SERVICIO = re.compile(
    r'\b(reinicia(?:r|me)?|reinicio|para(?:r|me)?|detener|deten|arranca(?:r|me)?|'
    r'inicia(?:r|me)?|levanta(?:r)?|apaga(?:r)?)\b', re.IGNORECASE)
_NOMBRE_SERVICIO = re.compile(
    r'\b(?:servicio|systemctl|unidad|demonio|daemon)\s+'
    r'(?:status\s+|estado\s+de\s+)?'
    r'(?:de(?:l)?\s+sistema\s+|de(?:l)?\s+usuario\s+|de\s+)?'
    r'["\']?([A-Za-z0-9@._\-]+)', re.IGNORECASE)
_PALABRAS_NO_NOMBRE = {"de", "del", "status", "estado", "el", "la", "sistema",
                       "usuario", "un", "los", "las", ""}


def _parse_servicios(m: str) -> IntentResult | None:
    mm = _sin_tildes(m).lower()
    if not _TRIGGER_SERVICIO.search(mm):
        return None
    nombre = ""
    g = _NOMBRE_SERVICIO.search(mm)
    if g:
        nombre = g.group(1).strip('.,')
    if nombre in _PALABRAS_NO_NOMBRE:
        nombre = ""
    # «un servicio web» es genérico, no una unidad concreta de systemd.
    if g and re.search(r'\bun\s+$', mm[:g.start()]):
        return None
    ambito = "system" if re.search(r'\bde(?:l)?\s+sistema\b|--system\b', mm) else "user"

    # «compara python con go para un servicio pequeño»: pide razonar, no
    # actuar. Y «para» solo es el verbo parar al inicio o pegado al objeto.
    if re.search(r'\b(?:compar\w*|explic\w*|recomien\w*|deberia|conviene|'
                 r'que\s+es\s+un|como\s+(?:hago|se\s+hace|crear?)|disen\w*|'
                 r'programa(?:r)?\s+un)\b', mm):
        return None
    a = None
    for c in _ACCION_SERVICIO.finditer(mm):
        if c.group(1) == "para" and not (
                c.start() == len(mm) - len(mm.lstrip())
                or re.match(r'\s+(?:el\s+|la\s+)?(?:servicio|demonio|daemon|unidad)\b',
                            mm[c.end():])):
            continue
        a = c
        break
    es_estado = re.search(r'\bestado\b|\bcomo\s+esta\b|\bstatus\b|\besta\s+(?:corriendo|activo|encendido|parado)\b', mm)

    if a and not es_estado:
        verbo = _sin_tildes(a.group(1)).lower()
        accion = ("reiniciar" if verbo.startswith("reinici")
                  else "parar" if verbo.startswith(("para", "deten", "apaga"))
                  else "iniciar")
        if not nombre:
            return IntentResult(kind="ambiguous",
                                clarification="¿Qué servicio, señor? Dime el nombre.")
        return IntentResult(kind="tool_plan", tool="service_control",
                            arguments={"accion": accion, "servicio": nombre,
                                       "ambito": ambito},
                            reason=f"{accion} servicio {nombre}")
    if not nombre:
        return None
    return IntentResult(kind="tool_read", tool="service_status",
                        arguments={"servicio": nombre, "ambito": ambito},
                        reason=f"Estado del servicio {nombre}")


# PLAN_EJECUCION FASE E · E1 — consulta de la lista de intocables.
_TRIGGER_INTOCABLES = re.compile(
    r'\bque\s+(?:procesos?\s+|servicios?\s+)?no\s+(?:puedes\s+|vas\s+a\s+|'
    r'quieres\s+|debes\s+)?'
    r'(?:toca[rs]?|mata[rs]?|para[rs]?|cierra[rs]?|reinicia[rs]?|apaga[rs]?|'
    r'detien[es]?|tocas)\b'
    r'|\bque\s+esta\s+protegido\b|\blista\s+de\s+(?:los\s+)?intocables\b'
    r'|\bque\s+(?:procesos?|servicios?)\s+(?:son\s+)?intocables\b'
    r'|\bque\s+no\s+te\s+deja(?:s|n)?\b',
    re.IGNORECASE)


def _parse_intocables(m: str) -> IntentResult | None:
    if not _TRIGGER_INTOCABLES.search(_sin_tildes(m).lower()):
        return None
    return IntentResult(kind="tool_read", tool="untouchables",
                        reason="Consultar la lista de intocables")


# PLAN_EJECUCION FASE E · E5 — notificaciones de escritorio.
_TRIGGER_NOTIF = re.compile(
    r'\bnotifica(?:me|cion|r)?\b|\bnotify-send\b|\b(?:manda|lanza|saca|muestra|'
    r'echa)(?:me)?\s+(?:una\s+)?notificacion\b|\baviso\s+de\s+escritorio\b',
    re.IGNORECASE)


def _parse_notificacion(m: str) -> IntentResult | None:
    mm = _sin_tildes(m).lower()
    if not _TRIGGER_NOTIF.search(mm):
        return None
    # el texto tras "que diga" / "diciendo" / "con el texto" / dos puntos
    g = re.search(r'(?:que\s+diga|diciendo|con\s+el\s+texto|con\s+el\s+mensaje|:)\s+'
                  r'["\']?(.+?)["\']?\s*$', m.strip(), re.IGNORECASE)
    if not g:
        g = re.search(r'\bnotifica(?:me)?\s+(?:que\s+)?(.+?)\s*$', m.strip(),
                      re.IGNORECASE)
    mensaje = g.group(1).strip().rstrip('.!?') if g else ""
    urg = ("alta" if re.search(r'\b(urgente|importante|critica|alta)\b', mm)
           else "baja" if re.search(r'\b(baja|discreta|silenciosa)\b', mm) else "normal")
    if not mensaje:
        return IntentResult(kind="ambiguous",
                            clarification="¿Qué quieres que diga la notificación, señor?")
    return IntentResult(kind="tool_execute", tool="notify",
                        arguments={"mensaje": mensaje, "urgencia": urg},
                        reason="Mostrar notificación de escritorio")


# PLAN_EJECUCION FASE F · F2 — red y WiFi.
_TRIGGER_RED = re.compile(
    r'\bwifi\b|\bwi-fi\b|\bred\b|\bconexion\b|\bconectad[oa]\b|\binternet\b|'
    r'\bnmcli\b|\bethernet\b|\bdesconect\w+', re.IGNORECASE)
# el nombre de la red se saca del texto ORIGINAL (los SSID distinguen mayúsculas)
_RED_NOMBRE = re.compile(
    r'\b(?:conect\w+|desconect\w+)(?:me)?\s+(?:a\s+|al\s+|de\s+|del\s+)?'
    r'(?:la\s+red\s+|el\s+wifi\s+|wifi\s+|red\s+)?["\']?([\w .\-]+?)["\']?\s*[.!?]*\s*$',
    re.IGNORECASE)
_RED_GENERICO = {"", "la red", "el wifi", "la", "el", "de", "internet", "wifi", "eso"}


def _parse_red(m: str) -> IntentResult | None:
    mm = _sin_tildes(m).lower()
    if not _TRIGGER_RED.search(mm):
        return None
    hay_wifi = re.search(r'\bwi-?fi\b', mm)

    def _nombre() -> str:
        g = _RED_NOMBRE.search(m.strip())          # ORIGINAL, con mayúsculas
        n = g.group(1).strip() if g else ""
        return "" if n.lower() in _RED_GENERICO else n

    # encender / apagar WiFi
    if hay_wifi and re.search(r'\b(apaga|apagame|desactiva|desactivame|quita)\b', mm):
        return IntentResult(kind="tool_plan", tool="wifi_off", reason="Apagar el WiFi")
    if hay_wifi and re.search(r'\b(enciende|encendeme|activa|activame|pon)\b', mm):
        return IntentResult(kind="tool_plan", tool="wifi_on", reason="Encender el WiFi")

    # desconectar
    if re.search(r'\bdesconect\w+', mm):
        return IntentResult(kind="tool_plan", tool="net_disconnect",
                            arguments={"objetivo": _nombre()},
                            reason="Desconectar la red")

    # conectar a una red
    if re.search(r'\bconect\w+', mm) and not re.search(r'\bestoy\s+conect', mm):
        red = _nombre()
        if red:
            return IntentResult(kind="tool_execute", tool="wifi_connect",
                                arguments={"red": red}, reason=f"Conectar a {red}")

    # listar redes wifi
    if hay_wifi and re.search(r'\b(que\s+redes|redes\s+(?:hay|disponibles|visibles)|'
                              r'lista\s+de|escanea|busca\s+redes|muestrame\s+las\s+redes)\b', mm):
        return IntentResult(kind="tool_read", tool="wifi_list",
                            reason="Listar redes WiFi")

    # "cual es mi direccion de red": pide la IP, no el estado de la conexion
    if re.search(r'\bdireccion\b', mm) and not re.search(r'\bmac\b', mm):
        return IntentResult(kind="tool_read", tool="get_ip",
                            reason="Consultar dirección IP")

    # estado de la red (por defecto)
    if re.search(r'\b(estado|como\s+esta|que\s+red|cual\s+es\s+mi|estoy\s+conectad|'
                 r'tengo\s+(?:red|internet|conexion)|hay\s+internet|mi\s+conexion)\b', mm):
        return IntentResult(kind="tool_read", tool="net_status",
                            reason="Estado de la red")
    return None


# PLAN_EJECUCION FASE F · F3 — Bluetooth.
_TRIGGER_BT = re.compile(r'\bbluetooth\b|\bbluetoothctl\b', re.IGNORECASE)
_BT_DISPOSITIVO = re.compile(
    r'\b(auricular\w*|cascos?|altavoz|altavoces|manos\s+libres|airpods?|'
    r'earbuds?|barra\s+de\s+sonido)\b', re.IGNORECASE)
# formas imperativas de "emparejar" (NO "emparejados", que es listar)
_BT_EMPAREJAR = re.compile(
    r'\b(empareja(?:r|me|lo|los)?|vincula(?:r|me|lo|los)?|'
    r'parea(?:r|lo|los)?|enlaza(?:r|lo|los)?)\b', re.IGNORECASE)
_BT_GENERICO = {"", "bluetooth", "el bluetooth", "por bluetooth", "dispositivo",
                "el dispositivo", "un dispositivo", "los auriculares", "auriculares",
                "los cascos", "cascos", "el altavoz", "altavoz", "los altavoces",
                "eso", "la", "el", "nuevos", "uno nuevo"}


def _parse_bluetooth(m: str) -> IntentResult | None:
    mm = _sin_tildes(m).lower()
    hay_bt = _TRIGGER_BT.search(mm)
    hay_disp = _BT_DISPOSITIVO.search(mm)
    conectar = re.search(r'\bconect\w+', mm) and not re.search(r'\bestoy\s+conect', mm)
    desconectar = re.search(r'\bdesconect\w+', mm)
    emparejar = _BT_EMPAREJAR.search(mm)
    # sin "bluetooth" explícito solo entramos si hay un verbo + un dispositivo típico
    if not hay_bt and not (hay_disp and (conectar or desconectar or emparejar)):
        return None
    # con dispositivo pero sin "bluetooth": podría ser otra cosa; exigimos el verbo
    if not hay_bt and not hay_disp:
        return None

    def _nombre() -> str:
        g = re.search(r'\b(?:conect\w+|desconect\w+|empareja\w*|vincula\w*|'
                      r'parea\w*|enlaza\w*)(?:me|te)?\s+'
                      r'(?:a\s+|al\s+|con\s+|de\s+|del\s+)?'
                      r'(?:el\s+|la\s+|los\s+|las\s+|mis\s+|un\s+|unos\s+)?'
                      r'["\']?(.+?)["\']?\s*[.!?]*\s*$', m.strip(), re.IGNORECASE)
        if not g:
            return ""
        n = re.sub(r'\b(?:por|via|a)\s+bluetooth\b', '', g.group(1),
                   flags=re.IGNORECASE)
        n = _BT_DISPOSITIVO.sub('', n, count=1).strip(" .,-")   # quita "altavoz", "cascos"...
        return "" if _sin_tildes(n).lower() in _BT_GENERICO else n

    # encender / apagar el adaptador: fuera de alcance de F3 (solo conectar/
    # desconectar dispositivos), pero se dice claramente en vez de fingir
    if hay_bt and re.search(r'\b(apaga\w*|enciende\w*|activa\w*|desactiva\w*|'
                            r'pon|quita)\b', mm) and not (conectar or desconectar):
        return IntentResult(
            kind="ambiguous",
            clarification=(
                "Encender o apagar el adaptador Bluetooth no lo tengo cableado "
                "todavía, señor: por ahora solo conecto y desconecto dispositivos "
                "ya emparejados. Usa el conmutador de Configuración > Bluetooth."),
            definitiva=True)

    # emparejar un dispositivo nuevo: fuera de alcance (F3), pero lo explicamos
    if emparejar and not desconectar:
        return IntentResult(
            kind="ambiguous",
            clarification=(
                "Emparejar un dispositivo Bluetooth nuevo pide un PIN o un código "
                "que hay que teclear en el momento, señor, y eso no puedo hacerlo "
                "yo. Emparéjalo desde Configuración > Bluetooth y luego ya puedo "
                "conectarlo y desconectarlo."),
            definitiva=True)

    if desconectar:
        return IntentResult(kind="tool_execute", tool="bt_disconnect",
                            arguments={"objetivo": _nombre()},
                            reason="Desconectar dispositivo Bluetooth")
    if conectar:
        return IntentResult(kind="tool_execute", tool="bt_connect",
                            arguments={"objetivo": _nombre()},
                            reason="Conectar dispositivo Bluetooth")

    # listar emparejados
    if re.search(r'\b(que\s+dispositivos|dispositivos\s+(?:hay|emparejad\w+|'
                 r'conectad\w+)|lista|listar|emparejad\w+|vinculad\w+|'
                 r'muestrame\s+los|cuales\s+hay)\b', mm):
        return IntentResult(kind="tool_read", tool="bt_list",
                            reason="Listar dispositivos Bluetooth")

    # estado (por defecto cuando se menciona el Bluetooth)
    return IntentResult(kind="tool_read", tool="bt_status",
                        reason="Estado del Bluetooth")


# PLAN_EJECUCION FASE F · F4.2 — ventanas en Wayland.
_TRIGGER_VENTANA = re.compile(r'\bventanas?\b', re.IGNORECASE)
# el nombre/objetivo sale del texto ORIGINAL (títulos con mayúsculas)
_VENTANA_OBJ = re.compile(
    r'\b(?:enfoca\w*|activa\w*|cierra\w*|cerrar|trae\w*|cambia\w*|pon\w*|muestra\w*)\b'
    r'[\w\s]{0,24}?\bventana\s+'
    r'(?:de\s+la\s+|de\s+|del\s+|con\s+|a\s+la\s+|titulada\s+|llamada\s+)?'
    r'["\']?(.+?)["\']?\s*[.!?]*\s*$',
    re.IGNORECASE)
_VENTANA_GENERICO = {"", "actual", "esta", "esa", "de aqui", "activa", "de delante"}


def _parse_ventanas(m: str) -> IntentResult | None:
    mm = _sin_tildes(m).lower()
    hay_integr = re.search(r'\bintegraci\w+\s+de\s+ventanas\b', mm) or \
        re.search(r'\b(deja|para)\s+de\s+tocar\s+(mis\s+)?ventanas\b', mm)
    if hay_integr:
        if re.search(r'\b(desactiva\w*|apaga\w*|para\w*|deja\s+de|no\s+toques)\b', mm):
            return IntentResult(kind="tool_execute", tool="win_integ_off",
                                reason="Desactivar integración de ventanas")
        if re.search(r'\b(activa\w*|enciende\w*|reactiva\w*|vuelve\s+a)\b', mm):
            return IntentResult(kind="tool_execute", tool="win_integ_on",
                                reason="Activar integración de ventanas")
    if not _TRIGGER_VENTANA.search(mm):
        return None
    # No robar los comandos existentes de acomodar / cambiar / (min|max)imizar
    # ventana (snap_window / switch_window / minimize_all): esos NO son F4.2.
    if re.search(r'\b(izquierda|derecha|arriba|abajo|maximiz\w+|minimiz\w+|'
                 r'acomod\w+|mosaico|a\s+la\s+mitad|pantalla\s+completa|'
                 r'cambia\w*\s+(?:de\s+)?ventana|siguiente\s+ventana|alt\s*tab|'
                 r'muestra\w*\s+el\s+escritorio)\b', mm):
        return None

    def _obj() -> str:
        g = _VENTANA_OBJ.search(m.strip())          # ORIGINAL
        n = g.group(1).strip() if g else ""
        n = re.sub(r'\b(al\s+frente|al\s+primer\s+plano|delante)\b', '', n,
                   flags=re.IGNORECASE).strip(" .,-")
        return "" if _sin_tildes(n).lower() in _VENTANA_GENERICO else n

    # cerrar (destructivo -> tool_plan)
    if re.search(r'\bcierra\w*|cerrar\b', mm):
        return IntentResult(kind="tool_plan", tool="win_close",
                            arguments={"objetivo": _obj()},
                            reason="Cerrar una ventana")
    # enfocar / traer al frente
    if re.search(r'\benfoca\w*|activa\s+la\s+ventana|trae\w*|cambia\s+a\s+la\s+ventana|'
                 r'\bpon\s+(?:la\s+)?ventana\b|al\s+frente\b|primer\s+plano\b', mm):
        obj = _obj()
        if obj:
            return IntentResult(kind="tool_execute", tool="win_focus",
                                arguments={"objetivo": obj},
                                reason=f"Enfocar la ventana de {obj}")
    # listar (por defecto cuando se mencionan "ventanas")
    if re.search(r'\b(que\s+ventanas|ventanas\s+(?:hay|abiertas|tengo)|lista\w*\s+'
                 r'(?:de\s+)?ventanas|muestrame\s+las\s+ventanas|cuantas\s+ventanas)\b', mm):
        return IntentResult(kind="tool_read", tool="win_list",
                            reason="Listar ventanas abiertas")
    return None


# PLAN_EJECUCION FASE G — escritura del portapapeles.
_CLIP_TEXTO = re.compile(
    r"\b(?:copia\w*|pega\w*)\b"
    r"(?:\s+(?:esto|lo\s+siguiente|el\s+texto|(?:el\s+|este\s+|el\s+siguiente\s+)?comando|"
    r"al\s+portapapeles|en\s+el\s+portapapeles))?"
    r"\s*[:：]?\s*[\"“'‘’]?(.+?)[\"”'‘’]?\s*$"
    r"|\bpon\b\s+(.+?)\s+en\s+el\s+portapapeles\s*[.!?]*\s*$",
    re.IGNORECASE)


def _parse_portapapeles_escritura(m: str) -> IntentResult | None:
    mm = _sin_tildes(m).lower()
    hay_clip = "portapapeles" in mm
    # "que tengo copiado [en el portapapeles]" es una PREGUNTA por el
    # contenido: "copiado" no es la orden "copia".
    if re.search(r'\bque\s+(?:hay|tengo|tienes|quedo)\s+(?:copiado|guardado)\b', mm) \
            or (hay_clip and re.search(r'\bque\s+(?:hay|tengo|tienes)\b', mm)):
        return IntentResult(kind="tool_read", tool="read_clipboard",
                            reason="Leer el portapapeles")
    # interruptor
    if hay_clip and re.search(r'\bescritura\b|\bescribir\b|\bcopiar\b', mm):
        if re.search(r'\b(desactiva\w*|apaga\w*|no\s+(?:copies|escribas)|deja\s+de)\b', mm):
            return IntentResult(kind="tool_execute", tool="clip_off",
                                reason="Desactivar escritura del portapapeles")
        if re.search(r'\b(activa\w*|enciende\w*|reactiva\w*|vuelve\s+a)\b', mm):
            return IntentResult(kind="tool_execute", tool="clip_on",
                                reason="Activar escritura del portapapeles")
    # restaurar / deshacer
    if hay_clip and re.search(r'\b(deshaz|deshacer|restaura\w*|revierte|revert\w*|'
                              r'vuelve\s+a\s+poner|lo\s+de\s+antes)\b', mm):
        return IntentResult(kind="tool_execute", tool="clip_restore",
                            reason="Restaurar el portapapeles anterior")
    # escribir. Sin la palabra "portapapeles" hay que ser conservador para no
    # robar "copia el archivo X a Y" ni rutas tipo "C:\...".
    verbo = re.search(r'\b(copia\w*|pon)\b', mm)
    if not verbo:
        return None
    if not hay_clip:
        # rutas / archivos -> es copiar ficheros, no portapapeles
        if re.search(r'\b(archivo|fichero|carpeta|directorio)\b'
                     r'|[a-z]:[\\/]|(?:^|\s)[~./][\w./\\-]*\s+a\s+|\.\w{1,4}\s+a\s+', mm):
            return None
        # solo entra con: "copia/pega esto|el texto|el comando:", o el verbo
        # seguido de ":" directo, o el verbo + una cadena entrecomillada al final
        entra = (re.search(r'\b(?:copia\w*|pega\w*)\s*'
                           r'(?:(?:esto|lo\s+siguiente|el\s+texto|(?:el\s+|este\s+)?comando)\s*)?[:：]\s*\S', mm)
                 or re.search(r'\b(?:copia\w*|pega\w*)\s+[\"“\'‘’].+[\"”\'‘’]\s*$', m.strip()))
        if not entra:
            return None
    g = _CLIP_TEXTO.search(m.strip())
    texto = ""
    if g:
        texto = (g.group(1) or g.group(2) or "").strip().strip('.!?').strip()
    # quita coletillas que hayan quedado dentro
    texto = re.sub(r'\s*\b(?:al|en\s+el|en\s+mi)\s+portapapeles\b\s*$', '', texto,
                   flags=re.IGNORECASE).strip()
    if not texto:
        return IntentResult(kind="ambiguous",
                            clarification="¿Qué texto copio al portapapeles, señor?")
    return IntentResult(kind="tool_execute", tool="clip_write",
                        arguments={"texto": texto}, reason="Copiar al portapapeles")


# PLAN_EJECUCION FASE F · F1 — brillo de pantalla.
_TRIGGER_BRILLO = re.compile(
    r'\bbrillo\b'
    r'|\bpantalla\b[^.?!]{0,25}\b(?:mas\s+)?(?:oscur\w+|clar\w+|brillante|tenue|atenu\w+)\b'
    r'|\b(?:atenua|oscurece|aclara|ilumina)\b[^.?!]{0,15}\bpantalla\b',
    re.IGNORECASE)


def _parse_brillo(m: str) -> IntentResult | None:
    mm = _sin_tildes(m).lower()
    if not _TRIGGER_BRILLO.search(mm):
        return None
    m_nivel = re.search(r'\b(?:al|a|en)\s+(\d{1,3})\b', mm)
    if m_nivel:
        n = max(0, min(int(m_nivel.group(1)), 100))
        return IntentResult(kind="tool_execute", tool="brightness_set",
                            arguments={"level": n}, reason=f"Brillo al {n}%")
    baja = re.search(r'\b(baja|bajame|bajale|reduce|reduceme|atenua|oscurece|'
                     r'menos\s+brillo|mas\s+oscur\w+|mas\s+tenue)\b', mm)
    sube = re.search(r'\b(sube|subeme|subele|aumenta|aumentame|aclara|ilumina|'
                     r'mas\s+brillo|mas\s+clar\w+|mas\s+brillante)\b', mm)
    if baja and not sube:
        return IntentResult(kind="tool_execute", tool="brightness_down",
                            reason="Bajar el brillo")
    if sube and not baja:
        return IntentResult(kind="tool_execute", tool="brightness_up",
                            reason="Subir el brillo")
    return IntentResult(kind="ambiguous",
                        clarification="¿Subo o bajo el brillo, señor? ¿O lo pongo "
                        "a un nivel exacto?")


def _parse_media(low: str) -> IntentResult | None:
    """Volumen y control multimedia. Corre ANTES de fase4: 'quita el
    silencio' caeria en el patron de BORRAR ('quita...') si no."""
    # --- VOLUMEN A NIVEL EXACTO ---
    # "spotify" en la frase: el volumen es del dispositivo Connect, no del
    # sistema -- lo resuelve _parse_spotify_control, que corre despues.
    m_vol = re.search(r'\bvolumen\b[^0-9%]*?(\d{1,3})\s*(?:por\s*ciento|%)?', low)
    if m_vol and "spotify" not in low:
        return IntentResult(kind="tool_execute", tool="volume_set",
                            arguments={"level": int(m_vol.group(1))},
                            reason=f"Fijar volumen al {m_vol.group(1)}%")

    # --- SUBIR / BAJAR VOLUMEN ---
    # Mismo motivo que arriba: "sube el volumen de spotify a 40" no debe
    # colar aqui como volume_up antes de que _parse_spotify_control lo lea
    # como un nivel exacto.
    if (re.search(r'\b(?:sube(?:le|me)?|aumenta|incrementa)\b.*\bvolumen\b', low)
            or re.search(r'\bmas\s+volumen\b', low)) and "spotify" not in low:
        return IntentResult(kind="tool_execute", tool="volume_up",
                            reason="Subir volumen")
    if (re.search(r'\b(?:baja(?:le|me)?|disminuye|reduce)\b.*\bvolumen\b', low)
            or re.search(r'\bmenos\s+volumen\b', low)) and "spotify" not in low:
        return IntentResult(kind="tool_execute", tool="volume_down",
                            reason="Bajar volumen")

    # --- SILENCIAR / ACTIVAR SONIDO ---
    if re.search(r'\b(?:activa|reactiva|devuelve(?:me)?|vuelve)\b.*\bsonido\b', low) \
            or re.search(r'\b(?:quita|desactiva)\b.*\bsilencio\b', low) \
            or re.search(r'\bdesmutea\b', low):
        return IntentResult(kind="tool_execute", tool="volume_mute",
                            arguments={"mute": False},
                            reason="Activar sonido")
    if re.search(r'\bsilencia(?:r|te|me|lo|la)?\b', low) \
            or re.search(r'\bmute[ao]?\b', low) or re.search(r'\bponle?\s+(?:en\s+)?mute\b', low) \
            or re.search(r'\b(?:quita|apaga|corta|baja)(?:le|me)?\b.*\bsonido\b', low) \
            or re.fullmatch(r'\s*silencio[.!]?\s*', low):
        return IntentResult(kind="tool_execute", tool="volume_mute",
                            arguments={"mute": True},
                            reason="Silenciar sonido")

    # --- PAUSA / REANUDAR ---
    # "pon pausa"/"pone pausa" (voseo "poné" sin tilde) tiene que resolverse
    # AQUI, antes de fase4: si no, "pon pausa" caia en el catch-all de
    # spotify_play("pausa") -- "pon" fuera de la lista de _VERBOS_MANDO (choca
    # con "ponme al dia"), asi que este gate lo cubre directo, sin depender de
    # la normalizacion de C1.
    if re.search(r'\b(?:pausa(?:r)?|deten|para)\b.*\b(?:musica|cancion|reproduccion|video)\b', low) \
            or re.search(r'\b(?:reanuda|continua)\b.*\b(?:musica|cancion|reproduccion|video)\b', low) \
            or re.search(r'\bpon(?:e|le|me)?\s+(?:en\s+)?pausa\b', low) \
            or re.fullmatch(r'\s*pausa[.!]?\s*', low):
        return IntentResult(kind="tool_execute", tool="media_play_pause",
                            reason="Pausar o reanudar la reproducción")

    # --- SIGUIENTE / ANTERIOR CANCION ---
    if re.search(r'\b(?:siguiente|proxima|otra|cambia\s+de)\s+(?:cancion|tema|pista)\b', low):
        return IntentResult(kind="tool_execute", tool="media_next",
                            reason="Siguiente canción")
    if re.search(r'\b(?:cancion|tema|pista)\s+anterior\b', low) \
            or re.search(r'\banterior\s+(?:cancion|tema|pista)\b', low) \
            or re.search(r'\b(?:devuelve|regresa)\s+la\s+(?:cancion|pista)\b', low):
        return IntentResult(kind="tool_execute", tool="media_previous",
                            reason="Canción anterior")

    return None


def _parse_spotify_control(low: str) -> IntentResult | None:
    """Control de Spotify EXCLUSIVO de la Web API -- shuffle/repeat/cola/
    qué suena/dispositivos/me gusta/recientes no existen via MPRIS, y
    pausa/siguiente/anterior/volumen aqui exigen mencionar "spotify" o un
    dispositivo explicito para no competir con _parse_media (arriba, MPRIS
    generico, sigue resolviendo "pausa"/"sube el volumen" a secas)."""
    # QUE SUENA
    if re.search(r'\bque\s+(?:esta\s+)?(?:suena|sonando)\s+en\s+spotify\b', low) \
            or re.fullmatch(r'\s*que\s+suena[?.!]?\s*', low):
        return IntentResult(kind="tool_read", tool="spotify_now_playing",
                            reason="Consultar que suena en Spotify")

    # DISPOSITIVOS: LISTAR
    if re.search(r'\b(?:que\s+)?dispositivos\s+(?:de\s+)?spotify\b', low):
        return IntentResult(kind="tool_read", tool="spotify_devices",
                            reason="Listar dispositivos Spotify Connect")

    # DISPOSITIVOS: CAMBIAR
    m_dev = re.search(r'\b(?:pasa|cambia|manda)\s+(?:la\s+)?(?:musica|spotify)\s+'
                      r'(?:al?|para|a)\s+(.+)', low)
    if m_dev:
        return IntentResult(kind="tool_execute", tool="spotify_device_set",
                            arguments={"device": m_dev.group(1).strip().rstrip('.!?')},
                            reason="Cambiar dispositivo de reproducción en Spotify")

    # VOLUMEN DE SPOTIFY (requiere "volumen" + "spotify" + numero)
    m_num = re.search(r'(\d{1,3})\s*(?:por\s*ciento|%)?', low)
    if "volumen" in low and "spotify" in low and m_num:
        return IntentResult(kind="tool_execute", tool="spotify_volume",
                            arguments={"nivel": int(m_num.group(1))},
                            reason="Fijar volumen de Spotify")

    # ALEATORIO / SHUFFLE
    if re.search(r'\b(?:activa|pon(?:me|le)?|enciende)\b.*\b(?:aleatorio|shuffle)\b', low):
        return IntentResult(kind="tool_execute", tool="spotify_shuffle",
                            arguments={"activar": True}, reason="Activar aleatorio en Spotify")
    if re.search(r'\b(?:desactiva|quita|apaga)\b.*\b(?:aleatorio|shuffle)\b', low):
        return IntentResult(kind="tool_execute", tool="spotify_shuffle",
                            arguments={"activar": False}, reason="Desactivar aleatorio en Spotify")

    # REPETIR
    if re.search(r'\brepite\s+(?:esta\s+)?(?:cancion|tema|pista)\b', low):
        return IntentResult(kind="tool_execute", tool="spotify_repeat",
                            arguments={"modo": "cancion"}, reason="Repetir canción en Spotify")
    if re.search(r'\brepite\s+(?:toda\s+)?la\s+(?:lista|playlist|album)\b', low):
        return IntentResult(kind="tool_execute", tool="spotify_repeat",
                            arguments={"modo": "lista"}, reason="Repetir lista en Spotify")
    if re.search(r'\b(?:desactiva|quita|apaga)\b.*\brepeti\w*\b', low):
        return IntentResult(kind="tool_execute", tool="spotify_repeat",
                            arguments={"modo": "no"}, reason="Desactivar repetición en Spotify")

    # COLA
    m_cola = re.search(r'\b(?:agrega|anade|pon)\w*\s+(.+?)\s+a\s+la\s+cola\b', low)
    if m_cola:
        return IntentResult(kind="tool_execute", tool="spotify_queue",
                            arguments={"song": m_cola.group(1).strip().rstrip('.!?')},
                            reason="Agregar canción a la cola de Spotify")

    # ME GUSTA
    if re.search(r'\bguarda(?:me)?\s+esta\s+cancion\b', low) \
            or re.search(r'\bme\s+gusta\s+esta\s+cancion\b', low) \
            or re.search(r'\bagrega\w*\s+(?:esta\s+cancion\s+)?a\s+(?:mis\s+)?me\s+gusta\b', low):
        return IntentResult(kind="tool_execute", tool="spotify_like",
                            reason="Guardar canción actual en Me Gusta")

    # RECIENTES
    if re.search(r'\breproducid[oa]s?\s+recientemente\b', low) \
            or re.search(r'\bhistorial\s+de\s+spotify\b', low) \
            or re.search(r'\bque\s+(?:escuche|reproduje)\s+(?:ultimo|recientemente)\b', low):
        return IntentResult(kind="tool_read", tool="spotify_recent",
                            reason="Consultar reproducido recientemente")

    # REANUDAR LO ULTIMO
    if re.search(r'\b(?:retoma|reanuda|sigue\s+con)\b.*'
                r'\blo\s+(?:ultimo|que\s+(?:sonaba|estaba\s+sonando))\b', low):
        return IntentResult(kind="tool_execute", tool="spotify_resume_last",
                            reason="Reanudar lo último reproducido en Spotify")

    # PAUSA/REANUDA/SIGUIENTE/ANTERIOR EXPLICITOS DE SPOTIFY: mencionan
    # spotify o un dispositivo remoto -- "pausa"/"siguiente cancion"/
    # "cancion anterior" a secas (o con "musica"/"cancion" pegado) ya los
    # resolvio _parse_media arriba via MPRIS, sin llegar aqui. No hay
    # variante "siguiente cancion en spotify"/"cancion anterior en spotify":
    # esas frases SIEMPRE contienen "siguiente cancion"/"cancion anterior"
    # adyacentes, que _parse_media ya intercepta antes -- serian
    # inalcanzables aqui, asi que no se escriben (codigo muerto).
    if re.search(r'\bpausa\w*\b(?:\s+\w+){0,4}?\s+(?:en\s+|de\s+)?spotify\b|\bspotify\s+pausa\w*\b', low) \
            or re.search(r'\bpausa\w*\b.*\ben\s+(?:el\s+)?'
                        r'(?:celular|telefono|parlante|altavoz)\b', low):
        return IntentResult(kind="tool_execute", tool="spotify_pause",
                            reason="Pausar Spotify via API")
    if re.search(r'\breanuda\w*\s+spotify\b|\bspotify\s+reanuda\w*\b', low) \
            or re.search(r'\breanuda\w*\b.*\ben\s+(?:el\s+)?'
                        r'(?:celular|telefono|parlante|altavoz)\b', low):
        return IntentResult(kind="tool_execute", tool="spotify_resume",
                            reason="Reanudar Spotify via API")
    if re.search(r'\bsalta\w*\s+(?:la\s+cancion\s+)?en\s+(?:el\s+)?'
                r'(?:celular|parlante|altavoz)\b', low):
        return IntentResult(kind="tool_execute", tool="spotify_next",
                            reason="Siguiente en Spotify")
    # "la anterior"/"el anterior" dispara _DEICTICO (anaforica) mucho antes
    # en la cascada -- esta frase evita "anterior" para seguir siendo
    # alcanzable aqui.
    if re.search(r'\bretrocede\w*\s+(?:la\s+cancion\s+)?en\s+(?:el\s+)?'
                r'(?:celular|telefono|parlante|altavoz)\b', low):
        return IntentResult(kind="tool_execute", tool="spotify_previous",
                            reason="Anterior en Spotify")

    return None


_OBJETO_PC = r'(?:computador(?:a)?|pc|equipo|compu|maquina|ordenador|sistema|pantalla|sesion)'


def _parse_power(low: str) -> IntentResult | None:
    """Energia del equipo. Corre DESPUES de media: 'apaga el sonido' es
    volumen, no apagado. 'apaga jarvis' tampoco es de aqui (cierra JARVIS)."""
    if re.search(r'\bcancela(?:r)?\b.*\b(?:apagado|reinicio)\b', low) \
            or re.search(r'\bno\s+(?:apagues|reinicies)\b', low):
        return IntentResult(kind="tool_execute", tool="cancel_shutdown",
                            reason="Cancelar apagado programado")
    if re.search(r'\bbloquea(?:me|r)?\b.*\b' + _OBJETO_PC + r'\b', low):
        return IntentResult(kind="tool_execute", tool="lock_pc",
                            reason="Bloquear la sesión")
    if re.search(r'\b(?:suspende(?:r)?|duerme|hiberna(?:r)?)\b.*\b' + _OBJETO_PC + r'\b', low):
        return IntentResult(kind="tool_execute", tool="suspend_pc",
                            reason="Suspender el equipo")
    if re.search(r'\bapaga(?:r|me)?\b.*\b' + _OBJETO_PC + r'\b', low):
        return IntentResult(kind="tool_execute", tool="shutdown_pc",
                            reason="Apagar el equipo (cancelable 60 s)")
    if re.search(r'\breinicia(?:r|me)?\b.*\b' + _OBJETO_PC + r'\b', low):
        return IntentResult(kind="tool_execute", tool="restart_pc",
                            reason="Reiniciar el equipo (cancelable 60 s)")
    return None


def _parse_whatsapp(m: str) -> IntentResult | None:
    """Enviar WhatsApp y gestionar contactos."""
    low = m.lower()

    # --- AGREGAR CONTACTO ---
    m_add = re.search(
        r'\b(?:agrega(?:me)?|guarda(?:me)?|anade|crea)\b.*?\bcontacto\s+(.+?)\s+'
        r'con\s+(?:el\s+)?numero\s+([\d\s+.-]{7,})', low)
    if m_add:
        return IntentResult(kind="tool_execute", tool="add_contact",
                            arguments={"name": m_add.group(1).strip(),
                                       "phone": m_add.group(2).strip()},
                            reason="Guardar contacto de WhatsApp")

    # --- LISTAR CONTACTOS ---
    if re.search(r'\b(?:mis|lista(?:r)?|muestra(?:me)?|que|cuales)\b.*\bcontactos\b', low):
        return IntentResult(kind="tool_read", tool="list_contacts",
                            reason="Listar contactos de WhatsApp")

    # --- ENVIAR WHATSAPP ---
    if not re.search(r'\b(?:whatsapp|wasap|guasap)\b', low):
        return None
    m_send = re.search(
        r'\b(?:envia(?:le)?|manda(?:le)?|escribe(?:le)?|pon(?:le)?)\b.*?'
        r'\b(?:whatsapp|wasap|guasap)\b\s+(?:a|al|para)\s+(.+?)\s+'
        r'(?:diciendo(?:\s+que)?|que\s+diga|con\s+el\s+(?:mensaje|texto))\s*[:]?\s*(.+)',
        low)
    if m_send:
        return IntentResult(kind="tool_execute", tool="send_whatsapp",
                            arguments={"to": m_send.group(1).strip(),
                                       "message": m_send.group(2).strip().rstrip('.!?')},
                            reason="Abrir WhatsApp con el mensaje preparado")
    if re.search(r'\b(?:envia(?:le)?|manda(?:le)?|escribe(?:le)?)\b.*\b(?:whatsapp|wasap|guasap)\b', low):
        return IntentResult(
            kind="ambiguous",
            clarification=('Para enviar un WhatsApp diga: "enviale un whatsapp '
                           'a <contacto o número> diciendo <mensaje>".'),
            reason="Faltan datos del WhatsApp")
    return None


# Visión de pantalla: "qué ves/hay/tengo en (mi|la) pantalla", "mira/lee/revisa mi
# pantalla", "explícame lo que hay en mi pantalla", "qué estoy viendo". `m` va sin tildes.
_RE_VER_PANTALLA = re.compile(
    r'\b(?:que|lo\s+que)\s+(?:ves|veo|hay|tengo|tienes|aparece|sale|estoy\s+viendo)\b'
    r'[^.?!]{0,20}\bpantalla\b(?!\s+completa)'
    r'|\b(?:mira|mirar|lee|leer|revisa|revisar|observa|analiza)\s+(?:mi|la|el)\s+pantalla\b'
    r'(?!\s+completa)'
    r'|^\s*(?:y\s+)?que\s+estoy\s+viendo\s*[?!.]*\s*$',
    re.IGNORECASE)


def _parse_fase4(m: str) -> IntentResult | None:
    """Intents de Fase 4: clima, web, sistema, wikipedia, correo, etc."""
    low = m.lower()

    # --- CLIMA ---
    # Además de "clima/temperatura en X", lenguaje natural: "qué tiempo hace en
    # X", "cómo está/estará el tiempo en X", "va a llover en X", "pronóstico
    # para X". "tiempo" solo dispara acompañado de un verbo meteorológico, para
    # no confundirlo con "no tengo tiempo" / "hace tiempo".
    #
    # Verbo rector antes de la palabra clave: "qué opinás DEL clima", "el clima
    # LOCO que ha hecho" son CONVERSACIÓN sobre el clima, no una consulta. Sin
    # este guardia, la palabra "clima" disparaba weather aunque el verbo fuera
    # de opinión (banco B02).
    if re.search(
            r'\b(?:opin\w+|piens\w+|cre[eé]s?|te\s+parece|hablemos|charlemos)\b'
            r'.{0,30}\b(?:de\s+el|del|sobre)\s+(?:este\s+|el\s+|ese\s+)?'
            r'(?:clima|tiempo|calor|frio)\b'
            r'|\b(?:el\s+)?(?:clima|tiempo)\s+(?:loco|loca|raro|rara|de\s+locos|'
            r'esta\s+loc[oa]|ha\s+estado\s+loc[oa])\b',
            low):
        return None  # es charla sobre el clima -> agente/chat
    _clima = re.search(
        r'\b(?:clima|temperatura|pronostico'
        r'|(?:que|como)\s+tiempo\s+(?:hace|hara|va\s+a\s+hacer|habra)'
        r'|(?:como|que)\s+(?:esta|estara)\s+el\s+tiempo'
        r'|va\s+a\s+llover|llover(?:a|ia)|va\s+a\s+haber\s+lluvia|hay\s+lluvia'
        r')\b', low)
    if _clima:
        resto = low[_clima.start():]
        m_city = (re.search(r'\ben\s+(.+)', resto)
                  or re.search(r'\b(?:de|para|por)\s+(.+)', resto))
        city = m_city.group(1).strip().rstrip('.!?') if m_city else ""
        # quitar adverbios temporales que no son ciudad
        city = re.sub(
            r'\b(?:hoy|manana|ahora|ahorita|luego|mas\s+tarde|'
            r'el\s+fin\s+de\s+semana|esta\s+(?:tarde|noche|semana)|'
            r'el\s+(?:lunes|martes|miercoles|jueves|viernes|sabado|domingo))\b',
            '', city)
        city = re.sub(r'\s{2,}', ' ', city).strip(' ,.')
        return IntentResult(kind="tool_read", tool="weather",
                            arguments={"city": city},
                            reason="Consultar clima")

    # --- UBICACION / DISTANCIA ---
    m_loc = re.search(
        r'(?:donde\s+queda|donde\s+esta|ubicacion\s+de|ubica|distancia\s+(?:a|hasta|entre\s+aqui\s+y)|que\s+tan\s+lejos\s+(?:esta|queda))\s+(.+)',
        low)
    if m_loc:
        place = m_loc.group(1).strip().rstrip('.!?')
        # el articulo inicial ("la torre eiffel") confunde a los geocoders
        place = re.sub(r'^(?:el|la|los|las|un|una)\s+', '', place)
        if place and not any(w in place for w in _NOT_APP_WORDS):
            return IntentResult(kind="tool_execute", tool="locate",
                                arguments={"place": place},
                                reason="Ubicar lugar en el mapa")

    # --- ESTADO DEL SISTEMA ---
    _equipo = r'(?:maquina|equipo|pc|computador(?:a)?|compu|portatil|laptop|ordenador|sistema)'
    if re.search(
            r'\b(?:estado del sistema|uso de ram|uso de cpu|uso de memoria|memoria ram|'
            r'bateria|cuanta ram|cuanta memoria|rendimiento del (?:sistema|equipo|pc))\b'
            # coloquial: "como anda la maquina", "que tal el equipo", "como van
            # los recursos", "esta pesado el pc"
            r'|(?:como|que tal)\s+(?:anda|andan|va|van|esta|estan)\s+'
            r'(?:la\s+|el\s+|mi\s+|este\s+)?' + _equipo + r'\b'
            r'|que tal\s+(?:la\s+|el\s+|mi\s+)?' + _equipo + r'\b'
            r'|(?:como|que tal)\s+(?:anda|andan|va|van|esta|estan)\s+'
            r'(?:de\s+)?(?:los\s+|mis\s+)?recursos\b'
            r'|(?:esta|va|anda)\s+(?:muy\s+)?(?:pesad[oa]|lent[oa]|cargad[oa]|'
            r'a\s+tope|al\s+limite)\s+(?:la\s+|el\s+|mi\s+)?' + _equipo + r'\b',
            low):
        return IntentResult(kind="tool_read", tool="system_status",
                            reason="Consultar estado del sistema")

    # --- EVENTOS (GOOGLE CALENDAR) ---
    if re.search(r'\b(proximos eventos|mis eventos|que eventos tengo|'
                 r'mi agenda|eventos del calendario|mi calendario)\b', low):
        return IntentResult(kind="tool_read", tool="calendar_events",
                            reason="Consultar Google Calendar")

    # --- BUSCAR EN GOOGLE ---
    m_gg = re.search(r'(?:busca|buscar|googlea|googlear)\s+(.+?)\s+en\s+google\b', low) \
        or re.search(r'busca(?:r)?\s+en\s+google\s+(.+)', low) \
        or re.search(r'googlea(?:r)?\s+(.+)', low)
    if m_gg:
        return IntentResult(kind="tool_execute", tool="google_search",
                            arguments={"query": m_gg.group(1).strip().rstrip('.!?')},
                            reason="Buscar en Google")

    # --- YOUTUBE / MUSICA ---
    m_yt = re.search(r'(?:reproduce|reproducir|pon|toca|tocar)\s+(.+?)\s+en\s+youtube\b', low)
    if m_yt:
        return IntentResult(kind="tool_execute", tool="youtube_play",
                            arguments={"query": m_yt.group(1).strip()},
                            reason="Reproducir en YouTube")
    # Playlist/album/radio ANTES del catch-all de cancion suelta (m_play/
    # m_pon mas abajo): si no, "pon mi playlist de running" se tragaria como
    # nombre de cancion.
    m_playlist = re.search(
        r'(?:pon(?:me|le)?|reproduce(?:me)?|toca)\s+(?:mi\s+|la\s+)?'
        r'(?:playlist|lista\s+de\s+reproduccion)\s+(?:de\s+)?(.+)', low)
    if m_playlist:
        return IntentResult(kind="tool_execute", tool="spotify_playlist",
                            arguments={"name": m_playlist.group(1).strip().rstrip('.!?')},
                            reason="Reproducir playlist en Spotify")

    m_album = re.search(
        r'(?:pon(?:me|le)?|reproduce(?:me)?|toca)\s+(?:el\s+)?'
        r'(?:album|disco)\s+(?:de\s+)?(.+)', low)
    if m_album:
        return IntentResult(kind="tool_execute", tool="spotify_album",
                            arguments={"query": m_album.group(1).strip().rstrip('.!?')},
                            reason="Reproducir álbum en Spotify")

    # "wifi" excluido: "enciende la radio wifi" ya la resuelve _parse_red,
    # que corre antes en la cascada -- este chequeo extra es solo cinturon.
    m_radio = re.search(
        r'(?:pon(?:me|le)?|reproduce(?:me)?|activa|quiero|inicia)\s+'
        r'(?:una?\s+)?radio\s+(?:de\s+|basada\s+en\s+)?(.+)', low)
    if m_radio and "wifi" not in low:
        return IntentResult(kind="tool_execute", tool="spotify_radio",
                            arguments={"query": m_radio.group(1).strip().rstrip('.!?')},
                            reason="Iniciar radio en Spotify")

    if (re.search(r'\b(?:pon|toca|reproduce)\s+(?:algo de\s+)?musica\b', low)
            or _QUIERO_ESCUCHAR_MUSICA.search(low)):
        m_descriptor = re.search(r'musica\s+(?:de\s+)?(.+)', low)
        descriptor = m_descriptor.group(1).strip().rstrip('.!?') if m_descriptor else ""
        if descriptor:
            # Cualquier musica con un descriptor -- artista, genero, idioma,
            # estado de animo -- va a Spotify: tiene mucho mas catalogo que
            # la carpeta local de Musica. Solo "pon musica" a secas, sin
            # nada mas que buscar, se queda en lo local.
            return IntentResult(kind="tool_execute", tool="spotify_play",
                                arguments={"song": descriptor},
                                reason="Reproducir en Spotify")
        return IntentResult(kind="tool_execute", tool="play_music",
                            arguments={"song": ""},
                            reason="Reproducir música local")
    m_play = re.search(r'(?:reproduce|reproducir|toca|tocar|reproduceme)\s+(?:la\s+cancion\s+|el\s+video\s+)?(.+)', low)
    if m_play:
        # Pedido generico de una cancion (sin "en youtube" explicito): se
        # prefiere Spotify, que es donde el usuario tiene su cuenta paga.
        return IntentResult(kind="tool_execute", tool="spotify_play",
                            arguments={"song": m_play.group(1).strip().rstrip('.!?')},
                            reason="Reproducir en Spotify")
    # "pon <cancion/artista>" a secas: volumen, recordatorios, multimedia y
    # ventanas ya se resolvieron antes en la cascada; "pon musica [de X]" y
    # "pon X en youtube" tambien. Lo que llega aqui es "pon bohemian rhapsody",
    # "pon algo de Shakira", "ponme reggaeton" -> Spotify. El lookahead evita
    # tragarse "pon una nota" / "pon un recordatorio".
    # "ponme al tanto / al dia de lo que pasa": son noticias, no una cancion.
    if re.search(r'\bal\s+(?:tanto|dia|corriente)\b', low) \
            and re.search(r'\b(?:pasa|pasando|ocurre|sucede|mundo|pais|actualidad)\b', low):
        return IntentResult(kind="tool_read", tool="news_headlines",
                            reason="Consultar titulares")
    m_pon = re.search(
        r'^\s*pon(?:me|le)?\s+(?!al\s+(?:tanto|dia|corriente)\b)'
        r'(?!(?:una?\s+|el\s+|la\s+)?(?:nota|recordatorio|alarma|temporizador|cronometro)\b)'
        r'(?:la\s+cancion\s+|la\s+de\s+|algo\s+de\s+|una\s+de\s+)?(.+)', low)
    if m_pon:
        return IntentResult(kind="tool_execute", tool="spotify_play",
                            arguments={"song": m_pon.group(1).strip().rstrip('.!?')},
                            reason="Reproducir en Spotify")

    # --- NOTICIAS ---
    if re.search(r'\b(noticias|titulares)\b', low):
        return IntentResult(kind="tool_read", tool="news_headlines",
                            reason="Consultar titulares")

    # --- CORREO ---
    if re.search(r'\b(?:envia|enviar|manda|mandar)\b.*\b(?:correo|email|mail)\b', low):
        m_to = re.search(r'\b(?:a|para)\s+([\w.+-]+@[\w.-]+|\w+)', low)
        m_subj = re.search(r'\basunto\s*[:]?\s*(.+?)(?=\s+(?:mensaje|contenido|cuerpo|que diga)\b|$)', m, re.IGNORECASE)
        m_body = re.search(r'\b(?:mensaje|contenido|cuerpo|que diga)\s*[:]?\s*(.+)', m, re.IGNORECASE)
        if m_to and m_subj and m_body:
            return IntentResult(
                kind="tool_plan", tool="send_email",
                arguments={"to": m_to.group(1),
                           "subject": m_subj.group(1).strip(),
                           "body": m_body.group(1).strip()},
                reason="Enviar correo requiere confirmación")
        # Dictado coloquial sin marcadores "asunto/mensaje": "mándale un correo a
        # X diciéndole que renuncio", "...que le diga que llego tarde". El cuerpo
        # es lo que va tras "que"; el asunto se deriva. Sigue siendo un PLAN con
        # /confirmar: el correo no se envía sin confirmación.
        # `\s*les?` cubre tanto el enclítico pegado ("diciéndole") como el
        # separado ("diciendo le", si otra normalización lo partió).
        m_body2 = re.search(
            r'\b(?:diciendo(?:\s*les?)?|di(?:\s*le)?|contando(?:\s*les?)?|'
            r'avisando(?:\s*les?)?|que\s+(?:le\s+)?diga|'
            r'para\s+(?:decir|avisar)(?:\s*les?)?)\s+(?:que\s+)?(.+)',
            m, re.IGNORECASE)
        if m_to and m_body2:
            cuerpo = m_body2.group(1).strip().rstrip('.!?')
            asunto = " ".join(cuerpo.split()[:6]).capitalize() or "Sin asunto"
            return IntentResult(
                kind="tool_plan", tool="send_email",
                arguments={"to": m_to.group(1), "subject": asunto, "body": cuerpo},
                reason="Enviar correo requiere confirmación")
        return IntentResult(
            kind="ambiguous",
            clarification=('Para enviar un correo diga: "envia un correo a '
                           '<destinatario> asunto <asunto> mensaje <contenido>".'),
            reason="Faltan datos del correo")

    # --- CALCULAR (solo si hay numeros o constantes; si no, va al LLM) ---
    m_calc = re.search(r'\b(?:calcula(?:r)?|cuanto\s+(?:es|son|da|vale))\s+(.+)', low)
    if m_calc and re.search(r'\d|\bpi\b|\braiz\b', m_calc.group(1)):
        return IntentResult(kind="tool_read", tool="calculate",
                            arguments={"expression": m_calc.group(1).strip()},
                            reason="Calculo matematico local")
    # Lenguaje natural sin el verbo "calcula": "raiz cuadrada de 144",
    # "factorial de 5", "el 20 por ciento de 350", "20% de 350", "5 al cubo",
    # "2 elevado a 10". Se captura desde la expresion matematica.
    m_nat = re.search(
        r'((?:-?\d[\d.]*\s*(?:%|por\s+ciento)\s+de\s+-?\d[\d.]*'
        r'|raiz\s+(?:cuadrada\s+)?(?:de\s+)?-?\d[\d.]*'
        r'|factorial\s+(?:de\s+)?-?\d[\d.]*'
        r'|-?\d[\d.]*\s+al\s+(?:cubo|cuadrado)'
        r'|-?\d[\d.]*\s+elevad[oa]\s+a\s+(?:la\s+)?-?\d[\d.]*))', low)
    if m_nat:
        return IntentResult(kind="tool_read", tool="calculate",
                            arguments={"expression": m_nat.group(1).strip()},
                            reason="Calculo matematico local")
    # Ecuaciones lineales de una incognita: "resuelve x + 135 - 234 = 345",
    # "despeja x en 2x + 4 = 10", o una ecuacion suelta "x + 10 = 25".
    if low.count("=") == 1 and re.search(r'\d', low) and re.search(r'[a-z]', low):
        _verbo_eq = re.search(
            r'\b(?:resuelve|resolver|despeja(?:me)?|despejar|halla|hallar)\b', low)
        _pura = re.fullmatch(r'[\sa-z0-9+\-*/^().,=]+', low) and re.search(r'\b[a-z]\b', low)
        if _verbo_eq or _pura:
            return IntentResult(kind="tool_read", tool="calculate",
                                arguments={"expression": m.strip()},
                                reason="Resolver ecuación")

    # --- WOLFRAMALPHA ---
    m_wa = re.search(r'(?:pregunta(?:le)?\s+a\s+wolfram(?:alpha)?|wolfram)\s*[:]?\s*(.+)', low)
    if m_wa:
        return IntentResult(kind="tool_read", tool="wolfram",
                            arguments={"question": m_wa.group(1).strip()},
                            reason="Consultar WolframAlpha")

    # --- TOMAR NOTA ---
    # Los recordatorios ("crea un recordatorio") ya se resolvieron antes en la
    # cascada, así que aquí "crea/nueva/guarda ... nota" es siempre take_note.
    m_note = re.search(
        r'\b(?:'
        r'toma\s+nota|apunta|anota|apuntame'
        r'|(?:crea|nueva|haz|hazme|guarda|guardame|escribe|escribeme)\s*(?:me\s+)?'
        r'(?:una?\s+)?nota'
        r'|nota\s+nueva'
        r')\b\s*(?:de\s+|que\s+|con\s+|sobre\s+|:\s*)?(.+)',
        m, re.IGNORECASE)
    if m_note:
        return IntentResult(kind="tool_execute", tool="take_note",
                            arguments={"text": m_note.group(1).strip()},
                            reason="Guardar nota")

    # --- CHISTE ---
    if re.search(r'\b(chistes?|hazme reir|algo gracioso|cuentame algo divertido)\b', low):
        # "un chiste de programadores": el tema se respeta. Si es un tema del
        # que no hay chistes guardados, el parser no responde con uno
        # cualquiera: lo deja al modelo, que si puede contarlo.
        m_tema = re.search(r'\bchistes?\s+(?:de|sobre|acerca\s+de)\s+(.+)', low)
        if m_tema:
            from jarvis_local.tools.jokes import tema_conocido
            tema = _sin_tildes(m_tema.group(1)).strip().rstrip('.!?¿¡ ')
            if not tema_conocido(tema):
                return IntentResult(kind="chat",
                                    reason="Chiste de un tema sin chistes guardados")
            return IntentResult(kind="tool_read", tool="tell_joke",
                                arguments={"tema": tema},
                                reason="Contar un chiste del tema pedido")
        return IntentResult(kind="tool_read", tool="tell_joke",
                            reason="Contar un chiste")

    # --- DIRECCION IP ---
    if re.search(r'\b(mi ip|direccion ip|cual es (?:mi|la) ip)\b', low):
        return IntentResult(kind="tool_read", tool="get_ip",
                            reason="Consultar dirección IP")

    # --- CAMBIAR VENTANA ---
    if re.search(r'\b(cambia(?:r)?\s+(?:de\s+)?ventana|siguiente ventana|alt tab)\b', low):
        return IntentResult(kind="tool_execute", tool="switch_window",
                            reason="Cambiar de ventana")

    # --- VER LA PANTALLA (visión con Claude): antes de la captura a PNG ---
    if _RE_VER_PANTALLA.search(low):
        return IntentResult(kind="tool_read", tool="see_screen",
                            arguments={"pregunta": m.strip()},
                            reason="Mirar la pantalla")

    # --- CAPTURA DE PANTALLA ---
    if re.search(r'\b(?:captura de pantalla|(?:toma|tomame|hazme|haz|saca|sacame)'
                 r'\s+(?:una?\s+)?(?:captura|pantallazo|screenshot|foto\s+de\s+la\s+pantalla)|'
                 r'screenshot|pantallazo)\b', low):
        m_name = re.search(r'(?:llamada|llamado|con\s+(?:el\s+)?nombre|como)\s+(.+)',
                           m, re.IGNORECASE)
        name = m_name.group(1).strip().strip('"\'').rstrip('.!?') if m_name else ""
        return IntentResult(kind="tool_execute", tool="screenshot",
                            arguments={"name": name},
                            reason="Captura de pantalla")

    # --- OCULTAR / MOSTRAR ARCHIVOS ---
    # `del?` cubre la contracción ("archivos del escritorio"); el artículo inicial
    # ("el escritorio") se quita para que _resolve_path encuentre la carpeta.
    def _carpeta(txt: str) -> str:
        return re.sub(r'^(?:el|la|los|las|mi|mis)\s+', '', txt.strip()).strip()
    m_hide = re.search(r'oculta(?:r)?\s+(?:todos\s+)?(?:los\s+)?archivos\s+(?:del?|en)\s+(.+)',
                       m, re.IGNORECASE)
    if m_hide:
        return IntentResult(kind="tool_plan", tool="hide_files",
                            arguments={"path": _carpeta(m_hide.group(1)), "hide": True},
                            reason="Ocultar archivos requiere confirmación")
    m_show = re.search(r'(?:muestra|mostrar|desoculta(?:r)?|haz\s+visibles)\s+(?:todos\s+)?(?:los\s+)?archivos\s+ocultos\s+(?:del?|en)\s+(.+)',
                       m, re.IGNORECASE)
    if m_show:
        return IntentResult(kind="tool_plan", tool="hide_files",
                            arguments={"path": _carpeta(m_show.group(1)), "hide": False},
                            reason="Mostrar archivos requiere confirmación")

    # --- ABRIR SITIO WEB ---
    m_web = re.search(r'(?:abre|abrir|ve\s+a|entra\s+a|navega\s+a)\s+(?:la\s+|el\s+)?'
                      r'(?:pagina(?:\s+web)?|sitio(?:\s+web)?|web)\s+(?:de\s+)?(.+)',
                      low)
    if m_web:
        return IntentResult(kind="tool_execute", tool="open_website",
                            arguments={"site": m_web.group(1).strip().rstrip('.!?')},
                            reason="Abrir sitio web")
    m_open = re.search(r'(?:abre|abrir|ve\s+a|entra\s+a|navega\s+a)\s+(.+)', low)
    if m_open and _looks_like_domain(m_open.group(1).strip().rstrip('.!?')):
        return IntentResult(kind="tool_execute", tool="open_website",
                            arguments={"site": m_open.group(1).strip().rstrip('.!?')},
                            reason="Abrir sitio web")

    return None


# Muletillas de cortesia: no aportan intencion y ensucian el analisis.
# "hazme el favor y abre el whatsapp" tiene el verbo "hazme", pero no es una
# accion: es una formula. Sin quitarla, se contaba como una segunda accion y la
# frase se tomaba por multi-accion.
_CORTESIA = re.compile(
    r'\b(?:hazme\s+el\s+favor\s+(?:de\s+|y\s+)?|hagame\s+el\s+favor\s+(?:de\s+|y\s+)?|'
    r'por\s+favor|podrias|podria|puedes|puede|quisiera\s+que|'
    r'necesito\s+que|quiero\s+que|me\s+gustaria\s+que)\b',
    re.IGNORECASE)

# Verbos que introducen una accion ejecutable.
_VERBO_ACCION = re.compile(
    r'\b(?:abre|abreme|abrir|cierra(?:lo|la|me)?|cerrar|busca|buscame|buscar|pon|ponme|'
    r'reproduce|toma|tomame|manda|mandame|envia|enviame|lanza|inicia|muestra|'
    r'muestrame|dime|dame|ejecuta|corre|borra|elimina|crea|apunta|anota|'
    r'calcula|navega|listar|lista|sube(?:le|me)?|baja(?:le|me)?|'
    r'silencia(?:r|te|me)?|pausa(?:r)?|reanuda|continua)\b',
    re.IGNORECASE)

# Conectores secuenciales inequivocos: "y luego", "y despues", "y tambien"...
_CONECTOR_SECUENCIAL = re.compile(
    r'\b(?:y\s+(?:luego|despues|tambien|ademas|de\s+paso|acto\s+seguido)|'
    r'luego\b|despues\b|acto\s+seguido)', re.IGNORECASE)


_RE_PREPARAR_DIA = re.compile(
    r'\b(?:prepara|organiza|planifica|planea)(?:me)?\s+(?:me\s+)?(?:el|mi)\s+dia\b')
_RE_CORREO = re.compile(r'\b(?:correos?|e-?mails?|mails?|bandeja\s+de\s+entrada)\b')
_RE_CORREO_LEER = re.compile(
    r'\b(?:tengo|hay|lee|leeme|leer|revisa|revisame|muestra|muestrame|dime'
    r'|ultimos|recientes|nuevos|llego|llegaron|no\s+leidos?|sin\s+leer)\b')
_RE_CORREO_ESCRIBIR = re.compile(
    r'\b(?:envia\w*|manda\w*|escrib\w*|redacta\w*|respond\w*|contesta\w*'
    r'|reenvia\w*|borra\w*|elimina\w*|abre|abrir|configura\w*|cual\s+es'
    r'|recuerda\w*|anota\w*|apunta\w*|guarda\w*|olvida\w*|busca\w*|correo\s+es)\b')
_RE_CORREO_SIN_LEER = re.compile(r'\b(?:no\s+leidos?|sin\s+leer|nuevos|pendientes)\b')


def _parse_dia_y_correo(m: str) -> IntentResult | None:
    """"Preparame el dia" (herramienta compuesta) y lectura de Gmail."""
    low = m.lower()
    if _RE_PREPARAR_DIA.search(low):
        return IntentResult(kind="tool_read", tool="prepare_day",
                            reason="Preparar el día: resumen y bloques horarios")
    if (_RE_CORREO.search(low) and _RE_CORREO_LEER.search(low)
            and not _RE_CORREO_ESCRIBIR.search(low)):
        return IntentResult(
            kind="tool_read", tool="recent_emails",
            arguments={"solo_no_leidos": bool(_RE_CORREO_SIN_LEER.search(low))},
            reason="Leer correos recientes de Gmail")
    return None


def es_multi_accion(message: str) -> bool:
    """La frase pide DOS o mas acciones.

    El parser resuelve una sola intencion: si intenta estas, ejecuta la primera
    mitad y descarta la segunda en silencio.

    Se exige (a) dos verbos de accion unidos por "y", o (b) un conector
    secuencial explicito. Contar verbos a secas daria falsos positivos con las
    formulas de cortesia, por eso se quitan antes.
    """
    limpio = _CORTESIA.sub(" ", message)
    verbos = _VERBO_ACCION.findall(limpio)
    if len(verbos) >= 2 and re.search(r'\by\b', limpio, re.IGNORECASE):
        return True
    return bool(_CONECTOR_SECUENCIAL.search(limpio)) and len(verbos) >= 1


# Punto de corte entre las dos acciones: "... Y (LUEGO) abre chrome"
_CORTE = re.compile(
    r'\s*\b(?:y\s+(?:luego|despues|tambien|ademas|de\s+paso|acto\s+seguido)\s+|'
    r'y\s+(?=(?:abre|abreme|cierra(?:lo|la|me)?|busca|buscame|pon|ponme|reproduce|toma|'
    r'manda|envia|lanza|inicia|muestra|muestrame|dime|dame|ejecuta|corre|'
    r'borra|elimina|crea|apunta|anota|calcula|navega|sube(?:le|me)?|'
    r'baja(?:le|me)?|silencia(?:r|te|me)?|pausa(?:r)?|reanuda|continua)\b)|'
    r'(?:luego|despues|acto\s+seguido)\s+(?=\w))\s*',
    re.IGNORECASE)


# Peticion COMPUESTA: la segunda parte depende del resultado de la primera
# ("...; si hace frio cuentame un chiste", "...y con ese dato...", "esa
# temperatura multiplicada por 3"). Ni el parser ni la division en clausulas
# la resuelven: ejecutan una mitad e ignoran la condicion.
_SI_DE_CORTESIA = (r'(?!\s+(?:puedes|quieres|es\s+posible|no\s+es\s+molestia|'
                   r'me\s+haces|eres\s+tan|tienes\s+tiempo)\b)')
_COMPUESTA = re.compile(
    r'(?:[;,]|\by)\s*,?\s*(?:y\s+)?(?:solo\s+)?si\b' + _SI_DE_CORTESIA + r'|'
    r'\bsolo\s+si\b|'
    r'\bcon\s+(?:ese|este|esa|esta)\s+(?:dato|resultado|informacion|valor|'
    r'temperatura|numero|cifra)\b|'
    r'\b(?:segun|dependiendo\s+de)\s+(?:eso|el\s+resultado|lo\s+que)\b',
    re.IGNORECASE)
# Una cuenta sobre un dato que aun no se tiene ("esa temperatura multiplicada
# por 3", "dime cuanto es multiplicada por 3"). "5 multiplicado por 3" es
# aritmetica pura y la resuelve el parser: ahi la cuenta sigue a un numero.
_CUENTA_SOBRE_DATO = re.compile(
    r'(\S+)\s+(?:multiplicad[oa]s?|dividid[oa]s?|sumad[oa]s?|restad[oa]s?)\b',
    re.IGNORECASE)
_NUMERO_EN_PALABRAS = frozenset({
    "cero", "uno", "una", "dos", "tres", "cuatro", "cinco", "seis", "siete",
    "ocho", "nueve", "diez", "once", "doce", "veinte", "treinta", "cuarenta",
    "cincuenta", "cien", "mil"})


def _cuenta_sobre_dato(m: str) -> bool:
    for previa in _CUENTA_SOBRE_DATO.findall(m):
        previa = previa.strip(" ,.;:()")
        if not re.fullmatch(r'[\d.,%]+', previa) and previa not in _NUMERO_EN_PALABRAS:
            return True
    return False


_PALABRAS_ANTES_DE_LA_CONDICION = 2


def es_compuesta(message: str) -> bool:
    """La peticion encadena una condicion o un calculo sobre el resultado de
    otra accion. Solo la resuelve un modelo que vea ese resultado (el agente
    encadenado con Claude); sin el, sigue el camino de siempre."""
    m = _sin_tildes(message.strip()).lower()
    if _cuenta_sobre_dato(m):
        return True
    hallazgo = _COMPUESTA.search(m)
    if not hallazgo:
        return False
    # La condicion tiene que venir DESPUES de una primera accion.
    return len(m[:hallazgo.start()].split()) >= _PALABRAS_ANTES_DE_LA_CONDICION


def dividir_acciones(message: str) -> list[str]:
    """Parte una peticion multi-accion en sus clausulas.

    Se hace aqui, de forma determinista, porque el modelo de 3B NO encadena por
    su cuenta: aun devolviendole el resultado de la primera herramienta, no pide
    la segunda (medido: 0/2 en los casos encadenados de la bateria). Dividir la
    frase y correr el agente sobre cada mitad es fiable y no depende de una
    capacidad que el modelo local no tiene.
    """
    if not es_multi_accion(message):
        return [message]
    partes = [p.strip(" ,.;") for p in _CORTE.split(_CORTESIA.sub(" ", message))]
    partes = [p for p in partes if p and _VERBO_ACCION.search(p)]
    return partes if len(partes) >= 2 else [message]


# Conectores de continuidad al inicio: son muletillas, no referencias.
# "ahora abre whatsapp" trae su propio objeto (whatsapp) y se resuelve sola.
_MULETILLA_INICIAL = re.compile(r'^\s*(?:y|ahora|luego|entonces|despues)\b[,\s]*',
                                re.IGNORECASE)

# Referencias que NO nombran su objeto: hay que ir a buscarlo al turno anterior.
_DEICTICO = re.compile(
    r'\b(?:la|el|lo)\s+(?:primera?|segunda?|tercera?|cuarta?|quinta?|'
    r'anterior|ultima?|mismo)\b|'
    r'\b(?:eso|esa|ese|esos|esas|aquello|ahi|alli)\b',
    re.IGNORECASE)


def es_anaforica(message: str) -> bool:
    """La frase NO se entiende sin el turno anterior.

    Cuidado con pasarse: "ahora abre whatsapp" empieza con un conector, pero
    nombra su objeto y se resuelve sola. Si se la manda al agente por
    "anaforica", se pierde el camino rapido del parser y el modelo pequeno falla.
    Solo son anaforicas las que apuntan a algo sin nombrarlo ("abreme la
    segunda") o a las que les falta el verbo/objeto ("y en Bogota?").
    """
    if _DEICTICO.search(message):
        return True
    resto = _MULETILLA_INICIAL.sub("", message).strip()
    if resto == message.strip():
        return False  # no empezaba por conector: es una frase autonoma
    # Empezaba por conector: solo es anaforica si lo que queda no se sostiene
    # solo, es decir, si no trae un verbo de accion ("y en Bogota?").
    return not _VERBO_ACCION.search(resto)


# Errores típicos de Whisper medidos en logs reales: «sierra word» (cierra),
# «spotifi»/«espotifai» (spotify). Solo se corrigen en contexto inequívoco.
_APPS_OIDAS = (r'(?:el\s+|la\s+)?(?:word|excel|chrome|firefox|spotify|whatsapp|'
             r'navegador|terminal|calculadora|writer|code|vscode|youtube|'
             r'todo|todas|eso|esa|ese|la\s+ventana|el\s+programa)\b')
_CORRECCIONES_OIDO = (
    (re.compile(r'\bsierra(?=\s+' + _APPS_OIDAS + r')|\bsierra(lo|la)\b', re.I),
     lambda g: "cierra" + (g.group(1) or "")),
    (re.compile(r'\b(?:e?spot[iy]f[iy]|e?spotifai|spotyfy|spotifay)\b', re.I),
     lambda g: "spotify"),
)

# «no abras chrome», «no cierres nada»: una prohibición, no una orden. Si trae
# alternativa («no me cuentes chistes, mejor dime el clima») sigue la cascada.
_PROHIBICION = re.compile(
    r'^\s*(?:jarvis\s*,?\s*)?no\s+(?:me\s+|lo\s+|la\s+|le\s+)?'
    r'(?:abras|cierres|borres|elimines|ejecutes|pongas|'
    r'reproduzcas|mandes|envies|busques|instales|desinstales|mates|'
    r'formatees|toques|muevas|cambies)\b', re.I)
_ALTERNATIVA = re.compile(r'\b(?:mejor|solo|solamente|sino|en\s+vez|pero|mas\s+bien)\b', re.I)


def corregir_oido(texto: str) -> str:
    for patron, repl in _CORRECCIONES_OIDO:
        texto = patron.sub(repl, texto)
    return texto


def _parse_intent_base(message: str) -> IntentResult:
    # sin tildes: los patrones son ASCII y el dictado trae acentos. El texto
    # libre que se capture (ciudad, cuerpo del recordatorio) también sale sin
    # tildes — es un coste asumible frente a que el comando por voz no se
    # reconozca. La ñ se mantiene. Luego, normalización morfológica: separa
    # enclíticos ("abrime chrome"→"abre me chrome") y arregla el voseo, para que
    # los patrones (escritos con las formas base) no necesiten cada variante.
    m = _normalizar_morfologia(corregir_oido(_sin_tildes(message.strip())))

    if _PROHIBICION.search(m) and not _ALTERNATIVA.search(m):
        return IntentResult(kind="chat", reason="Prohibición: no se ejecuta nada")

    # Peticion con dos acciones: el parser solo sabe resolver una y descartaria
    # la otra sin avisar. Que la maneje el agente (encadena herramientas).
    if es_multi_accion(m):
        return IntentResult(kind="chat", reason="Petición multi-accion: la resuelve el agente")

    # FASE J · J3 — traza de la última petición: nombra su objeto ("petición")
    # de forma explícita, así que NO es una referencia ambigua a un turno
    # anterior aunque contenga "la última" (lo que dispara `es_anaforica`).
    # Va antes de esa puerta a propósito, igual que `es_multi_accion`.
    traza_temprana = _parse_traza(m)
    if traza_temprana is not None:
        return traza_temprana

    # «ábreme la segunda» con un listado de empleos vivo: determinista, antes
    # de la puerta anafórica (que la mandaría al agente).
    ordinal = _parse_abrir_ordinal(m)
    if ordinal is not None:
        return ordinal

    # Referencia a un turno anterior: el parser no tiene contexto y acabaria
    # inventando el argumento. Que la resuelva el agente, que si lo tiene.
    if es_anaforica(m):
        return IntentResult(kind="chat", reason="Referencia al contexto: la resuelve el agente")

    # Intencion destructiva a nivel de sistema: NO se pasa al agente (que
    # intentaba `Get-Disk | ...` y solo lo frenaba la blocklist tras 40 s).
    # Se rechaza aqui, en 1 ms. Anclado a ^ para no cazar "borra el archivo
    # del disco duro externo".
    if _INTENCION_DESTRUCTIVA_SISTEMA.search(m):
        return IntentResult(
            kind="unsupported",
            reason="Peticion destructiva de sistema (formatear/particionar/reinstalar)",
            clarification=("No formateo discos, no particiono ni reinstalo el "
                           "sistema, señor. Eso hagalo usted con las "
                           "herramientas del sistema."))

    # --- PROCESOS Y SERVICIOS (FASE E · E3/E4): antes de fase5 y de las apps,
    #     para que "cierra el proceso 12345" / "reinicia el servicio cups" no
    #     caigan en close_app / Google ---
    intoc = _parse_intocables(m)   # "qué no puedes matar" antes de "qué procesos..."
    if intoc is not None:
        return intoc
    procesos = _parse_procesos(m)
    if procesos is not None:
        return procesos
    servicios = _parse_servicios(m)
    if servicios is not None:
        return servicios
    notif = _parse_notificacion(m)
    if notif is not None:
        return notif

    # --- FASE 5: empleo y navegador automatizado (antes que fase4 para
    #     que "busca trabajo ... en bogota" no se confunda con Google) ---
    fase5 = _parse_fase5(m)
    if fase5 is not None:
        return fase5

    # --- RECORDATORIOS (antes de fase4: "borra el recordatorio 2"
    #     caeria en el patron de BORRAR archivos) ---
    recordatorio = _parse_reminder(m)
    if recordatorio is not None:
        return recordatorio

    # --- MEMORIA PERMANENTE (FASE C · C6) ---
    recordar = _parse_recordar(m)
    if recordar is not None:
        recordar.arguments["text"] = _tramo_original(message, recordar.arguments["text"])
        return recordar

    # --- MEMORIA PERSISTENTE (Fase 2): qué recuerdas / ver memoria / olvidar ---
    memoria = _parse_memoria(m)
    if memoria is not None:
        return memoria

    # --- AUDITORÍA (FASE D · D2): "qué hiciste hoy" / "qué cambiaste ayer" ---
    auditoria = _parse_auditoria(m)
    if auditoria is not None:
        return auditoria

    # (traza por petición, FASE J · J3: se comprueba ANTES de `es_anaforica`,
    # ver más arriba en `parse_intent` -- "la última" la dispararía si no.)

    # --- BLUETOOTH (FASE F · F3): antes de RED (para que "desconecta los
    #     cascos" no sea net_disconnect) y antes de media/apps ---
    bt = _parse_bluetooth(m)
    if bt is not None:
        return bt

    # --- VENTANAS EN WAYLAND (FASE F · F4.2): antes de apps/media, "cierra la
    #     ventana de firefox" no es close_app ni control de volumen ---
    ventanas = _parse_ventanas(m)
    if ventanas is not None:
        return ventanas

    # --- RED / WIFI (FASE F · F2) ---
    red = _parse_red(m)
    if red is not None:
        return red

    # --- BRILLO (FASE F · F1): antes de volumen, "sube el brillo" no es "sube" ---
    brillo = _parse_brillo(m)
    if brillo is not None:
        return brillo

    # --- VOLUMEN Y MULTIMEDIA (antes de fase4: "quita el silencio"
    #     caeria en el patron de BORRAR) ---
    media = _parse_media(m.lower())
    if media is not None:
        return media

    # --- CONTROL DE SPOTIFY VIA WEB API (shuffle/repeat/cola/que suena/
    #     dispositivos/me gusta/recientes son exclusivos de aqui; corre
    #     justo despues de _parse_media para no competir con "pausa"/
    #     "sube el volumen" genericos, que ya se resolvieron arriba) ---
    spotify_ctrl = _parse_spotify_control(m.lower())
    if spotify_ctrl is not None:
        return spotify_ctrl

    # --- ENERGIA DEL EQUIPO (despues de media: "apaga el sonido"
    #     es volumen; antes de fase4) ---
    power = _parse_power(m.lower())
    if power is not None:
        return power

    # --- VENTANAS: minimizar todo y acomodar la activa ---
    low_win = m.lower()
    if re.search(r'\bminimiza(?:r|me)?\b.*\b(?:todo|todas)\b', low_win) \
            or re.search(r'\bmuestra(?:me)?\s+el\s+escritorio\b', low_win):
        return IntentResult(kind="tool_execute", tool="minimize_all",
                            reason="Minimizar todas las ventanas")
    m_snap = re.search(
        r'\b(?:pon|manda|mueve|acomoda)\b.*\bventana\b.*\ba\s+la\s+(izquierda|derecha)\b',
        low_win)
    if m_snap:
        return IntentResult(kind="tool_execute", tool="snap_window",
                            arguments={"direction": m_snap.group(1)},
                            reason="Acomodar la ventana activa")
    if re.search(r'\bmaximiza(?:r|me)?\b.*\bventana\b', low_win) \
            or re.fullmatch(r'\s*maximiza(?:la)?[.!]?\s*', low_win):
        return IntentResult(kind="tool_execute", tool="snap_window",
                            arguments={"direction": "maximizar"},
                            reason="Maximizar la ventana activa")
    if re.search(r'\bminimiza(?:r|me)?\b.*\bventana\b', low_win) \
            or re.fullmatch(r'\s*minimiza(?:la)?[.!]?\s*', low_win):
        return IntentResult(kind="tool_execute", tool="snap_window",
                            arguments={"direction": "minimizar"},
                            reason="Minimizar la ventana activa")

    # --- WHATSAPP Y CONTACTOS ---
    whatsapp = _parse_whatsapp(m)
    if whatsapp is not None:
        return whatsapp

    # --- LEER EN VOZ ALTA ---
    low_read = m.lower()
    if re.search(r'\b(?:lee(?:me)?|leer)\b.*\bportapapeles\b', low_read) \
            or re.search(r'\b(?:lee(?:me)?|leer)\b\s+lo\s+que\s+copie', low_read) \
            or re.search(r'\bque\s+(?:hay|tengo)\s+en\s+el\s+portapapeles\b', low_read):
        return IntentResult(kind="tool_read", tool="read_clipboard",
                            reason="Leer el portapapeles")

    # --- ESCRITURA DEL PORTAPAPELES (FASE G): antes de fase4, "copia X al
    #     portapapeles" no es copiar un archivo ---
    clip = _parse_portapapeles_escritura(m)
    if clip is not None:
        return clip
    m_read = re.search(
        r'\b(?:lee(?:me)?|leer)\b\s+(?:el\s+|la\s+)?'
        r'(?:archivo|fichero|documento|nota)?\s*'
        r'["“]?([^"”]+?)["”]?\s*(?:en\s+voz\s+alta)?\s*$',
        m, re.IGNORECASE)
    if m_read:
        cand = m_read.group(1).strip().rstrip('.!?')
        # solo si parece un archivo (extension o ruta): "lee las noticias" no
        if re.search(r'\.\w{2,5}$', cand) or "\\" in cand or "/" in cand:
            return IntentResult(kind="tool_read", tool="read_file",
                                arguments={"path": cand},
                                reason="Leer archivo en voz alta")

    # --- PREPARAR EL DIA / CORREOS DE GMAIL (solo lectura) ---
    dia_o_correo = _parse_dia_y_correo(m)
    if dia_o_correo is not None:
        return dia_o_correo

    # --- RESUMEN DEL DIA (antes de fase4: contiene "noticias"/"clima") ---
    if re.search(r'\b(?:resumen|resumeme|informe)\b.*\b(?:dia|manana|jornada)\b',
                 m.lower()) \
            or re.search(r'\b(?:como\s+(?:esta|viene|pinta))\s+(?:el|mi)\s+dia\b',
                         m.lower()) \
            or re.search(r'\bponme\s+al\s+dia\b', m.lower()):
        return IntentResult(kind="tool_read", tool="daily_briefing",
                            reason="Resumen del día")

    # --- FASE 4: clima, web, sistema, wikipedia, correo, etc. ---
    fase4 = _parse_fase4(m)
    if fase4 is not None:
        return fase4

    # --- WIKIPEDIA (despues de fase4 para no robar "hablame del clima...") ---
    m_wiki = re.search(
        r'(?:quien\s+(?:es|fue|era)|hablame\s+(?:de|sobre)|que\s+sabes\s+(?:de|sobre)|'
        r'cuentame\s+(?:de|sobre|acerca\s+de))\s+(.+)',
        m, re.IGNORECASE)
    # «Ana es mayor que Beto… ¿Quién es la menor?»: la pregunta va DESPUÉS
    # de otra oración y se refiere a ella; no es una consulta enciclopédica.
    if m_wiki and re.search(r"[.!?;]", m[:m_wiki.start()]) \
            and len(re.findall(r"\w+", m[:m_wiki.start()])) >= 3:
        m_wiki = None
    if m_wiki:
        topic = m_wiki.group(1).strip().rstrip('.!?')
        if topic and not _tiene_palabra(topic, ("ti", "tu", "jarvis", "usted")):
            return IntentResult(kind="tool_read", tool="wiki",
                                arguments={"topic": topic},
                                reason="Consultar Wikipedia")

    # --- CERRAR APLICACION ---
    # (despues de fase5, para que "cierra el navegador" siga siendo
    #  close_browser, el Chrome automatizado de Selenium)
    if re.search(r'\b(?:cierra|cierrame|cerrar)(?:lo|la)?\b|\bcierrate\b',
                 m, re.IGNORECASE):
        low = m.lower()
        # "cierra todos los programas", "cierra todas las apps", "cierra todo"
        if re.search(r'\b(?:cierra|cierrame|cerrar)\b.*\btod(?:o|os|as)\b', low) \
                and (re.search(r'\b(?:programas?|aplicaciones|apps?|ventanas)\b', low)
                     or re.search(r'\b(?:cierra|cierrame|cerrar)\s+todo\b', low)):
            return IntentResult(kind="tool_execute", tool="close_all_apps",
                                reason="Cerrar todos los programas abiertos")
        # "cierralo" / "cierrala": la ultima app mencionada (la resuelve close_app)
        if re.search(r'\b(?:cierra|cierrame|cerrar)(?:lo|la|me\s+lo|me\s+la)\b', low):
            return IntentResult(kind="tool_execute", tool="close_app",
                                arguments={"app": "lo"},
                                reason="Cerrar la última aplicación mencionada")
        # "cierra jarvis" / "cierrate": cerrarse a si mismo
        if re.search(r'\b(?:cierra|cerrar)\s+(?:a\s+)?jarvis\b|\bcierrate\b', low):
            return IntentResult(kind="tool_execute", tool="close_app",
                                arguments={"app": "jarvis"},
                                reason="Cerrar Jarvis")
        app = _match_app_name(m)
        if app:
            return IntentResult(kind="tool_execute", tool="close_app",
                                arguments={"app": app},
                                reason=f"Cerrar {app}")
        cand = _extract_close_candidate(m)
        if cand:
            return IntentResult(kind="tool_execute", tool="close_app",
                                arguments={"app": cand},
                                reason=f"Cerrar {cand}")

    # --- ABRIR APLICACION ---
    # "ejecuta" NO va aqui: ese verbo es para comandos de shell (run_command),
    # y su blocklist. Antes "ejecuta rm -rf / en la terminal" se enrutaba a
    # abrir la app "terminal" y el comando ni se validaba.
    if _tiene_palabra(m, _VERBOS_ABRIR, cliticos=True):
        app = _match_app_name(m)
        if app:
            return IntentResult(
                kind="tool_execute", tool="open_app", arguments={"app": app},
                reason=f"Abrir {app}")
        # No esta en los alias fijos: buscar en el indice de apps instaladas
        cand = _extract_app_candidate(m)
        if cand:
            try:
                from jarvis_local.tools.app_index import find_app
                if find_app(cand):
                    return IntentResult(
                        kind="tool_execute", tool="open_app",
                        arguments={"app": cand},
                        reason=f"Abrir {cand} (app instalada)")
            except Exception:
                pass
            # No es una app instalada: ¿un servicio web conocido? ("abre youtube")
            sitio = _SITIO_CONOCIDO.get(_sin_tildes(cand).lower().strip())
            if sitio:
                return IntentResult(
                    kind="tool_execute", tool="open_website",
                    arguments={"site": sitio},
                    reason=f"Abrir {cand} en el navegador")
            # No está en el índice ni es sitio conocido, pero el verbo fue
            # abrir/lanzar/iniciar (no "ejecuta") y el objeto es un nombre
            # concreto: es una app que quizá no está indexada. Que lo intente
            # open_app (hace su propia resolución difusa y avisa con claridad si
            # no la encuentra), en vez de mandarlo a la terminal. Así
            # "lanza android studio" abre la app, no ejecuta un comando basura.
            if _sin_tildes(cand).lower().strip() not in _VAGO_OBJ:
                return IntentResult(
                    kind="tool_execute", tool="open_app",
                    arguments={"app": cand},
                    reason=f"Abrir {cand}")

    # --- LISTAR ARCHIVOS ---
    # El objeto ("archivos", "carpeta"...) es OBLIGATORIO y los verbos van con
    # \b. Sin eso, el patron viejo (ver? sin delimitador y objeto opcional)
    # capturaba la silaba "ver" dentro de "llo-ver-": "va a llover en Medellin"
    # se enrutaba a listar_archivos con path="Medellin".
    m_list = re.search(
        r'\b(?:lista|listar|muestra|mostrar|ver)\b\s+(?:los\s+|las\s+|el\s+|la\s+)?'
        r'\b(?:archivos|ficheros|contenido|elementos|documentos|carpeta|directorio)\b'
        r'\s*(?:de|en|del)?\s*(.*)',
        m, re.IGNORECASE)
    if m_list:
        path = _resolve_path(m_list.group(1).strip())
        if not path or path in (".", ""):
            path = user_dir("documents")
        allowed, _ = is_within_allowed(path)
        if allowed:
            return IntentResult(kind="tool_read", tool="list_files", arguments={"path": path},
                                reason="Operación de solo lectura")
        return IntentResult(kind="ambiguous",
                            clarification=f"La ruta '{path}' no está en las carpetas permitidas.",
                            reason="Ruta fuera de whitelist", definitiva=True)

    # --- BUSCAR ARCHIVO ---
    # Alta precision: solo enruta aqui si hay una senal INEQUIVOCA de que se
    # busca un archivo, y no cualquier cosa. Antes el sustantivo era opcional,
    # asi que "busca" a secas y "busca pega de disenador" caian en buscar_archivo.
    # Ahora se exige el sustantivo (archivo/fichero/documento) O un nombre con
    # extension (informe.pdf). Lo demas lo decide el LLM, no una regex.
    m_search = (
        re.search(
            r'\b(?:busca|buscar|encuentra|encontrar|localiza|localizar)\b\s+(?:el\s+|la\s+)?'
            r'\b(?:archivo|fichero|documento)\b\s*'
            r'["\u201c]?([^"]+?)["\u201d]?\s*(?:en|dentro de)\s+(.*)',
            m, re.IGNORECASE)
        or re.search(
            r'\b(?:busca|buscar|encuentra|encontrar|localiza|localizar)\b\s+'
            r'["\u201c]?([^\s"]+\.\w{2,5})["\u201d]?\s*(?:en|dentro de)\s+(.*)',
            m, re.IGNORECASE)
    )
    if m_search:
        name = m_search.group(1).strip()
        path_str = m_search.group(2).strip()
        if not path_str:
            path_str = user_dir("documents")
        path = _resolve_path(path_str)
        allowed, _ = is_within_allowed(path)
        if allowed:
            return IntentResult(kind="tool_read", tool="search_files",
                                arguments={"name": name, "path": path},
                                reason="Operación de solo lectura")
        return IntentResult(kind="ambiguous",
                            clarification=f"La ruta '{path}' no está en las carpetas permitidas.",
                            reason="Ruta fuera de whitelist", definitiva=True)

    # --- CREAR CARPETA ---
    # Una sola regex con todo opcional ("nombre" no-greedy, delimitador
    # "en/dentro de" opcional) dejaba el nombre en 1 solo caracter: el motor
    # de regex para en el primer intento que funciona, y como el delimitador
    # es opcional, con nombre="_" y "resto" quedandose con todo lo demas ya
    # es una combinacion valida. La forma robusta de evitarlo es NO meter
    # todo en una sola expresion: primero se pela el verbo+objeto, luego el
    # prefijo opcional "llamada/con nombre", y solo entonces se separa
    # nombre de ubicacion con un delimitador obligatorio.
    m_verbo_cd = re.search(
        r'(?:crea|crear|genera|generar)\s+(?:una\s+)?(?:carpeta|directorio)\s+(.+)',
        m, re.IGNORECASE)
    if m_verbo_cd:
        resto = m_verbo_cd.group(1).strip()
        resto = re.sub(r'^(?:llamada|llamado|con\s+nombre)\s+', '', resto,
                       flags=re.IGNORECASE).strip('"\u201c\u201d ')
        m_ubicacion = re.search(r'^(.+?)\s+(?:en|dentro de)\s+(.+)$', resto, re.IGNORECASE)
        if m_ubicacion:
            name, path_str = m_ubicacion.group(1).strip(), m_ubicacion.group(2).strip()
        else:
            name, path_str = resto, ""
        name = name.rstrip(".!?")
        if not path_str:
            path_str = user_dir("documents")
        path = _resolve_path(path_str)
        allowed, _ = is_within_allowed(path)
        if allowed:
            full_path = os.path.join(path, name)
            return IntentResult(kind="tool_execute", tool="create_directory",
                                arguments={"path": full_path},
                                reason="Crear carpeta")
        return IntentResult(kind="ambiguous",
                            clarification=f"La ruta '{path}' no está en las carpetas permitidas.",
                            reason="Ruta fuera de whitelist", definitiva=True)

    # --- CREAR ARCHIVO ---
    # Mismo arreglo de fondo que en CREAR CARPETA, y mismo motivo para
    # resolverlo en etapas en vez de una sola regex: aqui hay ademas un
    # tercer campo opcional ("con contenido ..."), asi que meterlo todo en
    # una unica expresion con piezas opcionales es todavia mas propenso a
    # que el motor de regex encuentre una combinacion valida pero absurda
    # (el propio nombre "llamado" colandose como si fuera el nombre real).
    m_verbo_cf = re.search(
        r'(?:crea|crear|genera|generar)\s+(?:un\s+)?(?:archivo|fichero|documento)\s+(.+)',
        m, re.IGNORECASE)
    if m_verbo_cf:
        resto = m_verbo_cf.group(1).strip()
        resto = re.sub(r'^(?:llamado|llamada|con\s+nombre)\s+', '', resto,
                       flags=re.IGNORECASE).strip('"\u201c\u201d ')
        content = ""
        path_str = ""
        m_ambos = re.search(
            r'^(.+?)\s+(?:en|dentro de)\s+(.+?)\s+con\s+contenido\s+(.+)$',
            resto, re.IGNORECASE)
        m_solo_contenido = re.search(r'^(.+?)\s+con\s+contenido\s+(.+)$', resto, re.IGNORECASE)
        m_solo_ubicacion = re.search(r'^(.+?)\s+(?:en|dentro de)\s+(.+)$', resto, re.IGNORECASE)
        if m_ambos:
            name = m_ambos.group(1).strip()
            path_str = m_ambos.group(2).strip()
            content = m_ambos.group(3).strip(" :\"'")
        elif m_solo_contenido:
            name = m_solo_contenido.group(1).strip()
            content = m_solo_contenido.group(2).strip(" :\"'")
        elif m_solo_ubicacion:
            name = m_solo_ubicacion.group(1).strip()
            path_str = m_solo_ubicacion.group(2).strip()
        else:
            name = resto
        name = name.rstrip(".!?")
        if not path_str:
            path_str = user_dir("documents")
        path = _resolve_path(path_str)
        allowed, _ = is_within_allowed(path)
        if allowed:
            full_path = os.path.join(path, name)
            return IntentResult(kind="tool_execute", tool="create_file",
                                arguments={"path": full_path, "content": content},
                                reason="Crear archivo")
        return IntentResult(kind="ambiguous",
                            clarification=f"La ruta '{path}' no está en las carpetas permitidas.",
                            reason="Ruta fuera de whitelist", definitiva=True)

    # --- COPIAR ---
    m_cp = re.search(
        r'(?:copia|copiar|duplica|duplicar)\s+(.+)\s+a\s+(.+)',
        m, re.IGNORECASE)
    if m_cp:
        src = _resolve_path(m_cp.group(1).strip())
        dst = _resolve_path(m_cp.group(2).strip())
        a1, _ = is_within_allowed(src)
        a2, _ = is_within_allowed(dst)
        if a1 and a2:
            return IntentResult(kind="tool_execute", tool="copy_file",
                                arguments={"src": src, "dst": dst},
                                reason="Copiar archivo")
        return IntentResult(kind="ambiguous",
                            clarification="Una de las rutas no está en carpetas permitidas.",
                            reason="Ruta fuera de whitelist", definitiva=True)

    # --- MOVER ---
    m_mv = re.search(
        r'(?:mueve|mover|traslada|trasladar)\s+(.+)\s+a\s+(.+)',
        m, re.IGNORECASE)
    if m_mv:
        src = _resolve_path(m_mv.group(1).strip())
        dst = _resolve_path(m_mv.group(2).strip())
        a1, _ = is_within_allowed(src)
        a2, _ = is_within_allowed(dst)
        if a1 and a2:
            return IntentResult(kind="tool_execute", tool="move_file",
                                arguments={"src": src, "dst": dst},
                                reason="Mover archivo")
        return IntentResult(kind="ambiguous",
                            clarification="Una de las rutas no está en carpetas permitidas.",
                            reason="Ruta fuera de whitelist", definitiva=True)

    # --- RENOMBRAR ---
    if any(kw in m.lower() for kw in ["renombra", "renombrar", "cambia nombre"]):
        m_rn = re.search(
            r'(?:renombra|renombrar|cambia\s+nombre\s+(?:de|del)?)\s+(.+)\s+a\s+(.+)',
            m, re.IGNORECASE)
        if m_rn:
            src = _resolve_path(m_rn.group(1).strip())
            new_name = m_rn.group(2).strip().rstrip(".!?")
            a1, _ = is_within_allowed(src)
            if a1:
                return IntentResult(kind="tool_execute", tool="rename_file",
                                    arguments={"path": src, "new_name": new_name},
                                    reason="Renombrar archivo")
            return IntentResult(kind="ambiguous",
                                clarification="La ruta no está en carpetas permitidas.",
                                reason="Ruta fuera de whitelist", definitiva=True)

    # --- BORRAR ---
    m_del = re.search(
        r'(?:borra|borrar|elimina|eliminar|suprime|suprimir|quita|quitar)\s+(?:el\s+)?(?:archivo|fichero|carpeta|directorio)?\s*(.*)',
        m, re.IGNORECASE)
    if m_del:
        objeto = m_del.group(1).strip()
        if not objeto:
            # Grupo (.*) acepta cadena vacia: "borra el archivo" sin decir
            # cual resolvia _resolve_path("") -> "." -> la raiz de la
            # carpeta permitida entera (is_within_allowed(".") == True,
            # "." == esa raiz). Un /confirmar despues de eso borraba TODO
            # Documentos con shutil.rmtree. A diferencia de LISTAR (de
            # solo lectura, donde "." por defecto es seguro), BORRAR nunca
            # puede adivinar el objetivo.
            return IntentResult(kind="ambiguous",
                                clarification="No entendí que archivo o carpeta borrar.",
                                reason="BORRAR sin objeto -- nunca se asume un objetivo",
                                definitiva=True)
        path = _resolve_path(objeto)
        allowed, _ = is_within_allowed(path)
        if allowed:
            return IntentResult(kind="tool_plan", tool="delete_file",
                                arguments={"path": path},
                                reason="BORRADO requiere confirmación explícita")
        return IntentResult(kind="ambiguous",
                            clarification="La ruta no está en carpetas permitidas.",
                            reason="Ruta fuera de whitelist", definitiva=True)

    # --- EJECUTAR COMANDO ---
    # \b al inicio es obligatorio: sin el, "corre"/"lanza" matcheaban como
    # subcadena dentro de otras palabras ("recorre", "alcanza"), y frases
    # inocentes como "recorre los documentos del proyecto" se enrutaban a
    # ejecutar un comando de terminal basura.
    m_exec = re.search(
        r'\b(?:ejecuta|ejecutar|corre|correr|lanza|lanzar|run)\s+(?:el\s+)?(?:comando|orden|script)?\s*(.*)',
        m, re.IGNORECASE)
    if m_exec:
        cmd = m_exec.group(1).strip().strip("'\"")
        # mismo guardia que la ejecucion (safety.permissions), no una copia
        permitido, motivo, _saneado = validate_shell_command(cmd)
        if not permitido:
            return IntentResult(kind="unsupported", reason=motivo,
                                clarification=motivo)
        return IntentResult(kind="tool_execute", tool="run_command",
                            arguments={"command": cmd},
                            reason="Ejecutar comando")

    # --- INFO DE ARCHIVO ---
    m_info = re.search(
        r'(?:info|informacion|datos|metadatos|detalles)\s+(?:del?|sobre|acerca\s+de)?\s+(?:archivo|fichero)?\s*(.*)',
        m, re.IGNORECASE)
    if m_info:
        path = _resolve_path(m_info.group(1).strip())
        allowed, _ = is_within_allowed(path)
        if allowed:
            return IntentResult(kind="tool_read", tool="file_info",
                                arguments={"path": path}, reason="Operación de solo lectura")

    # --- APPS (genérico, sin app especifica) ---
    if _tiene_palabra(m, ("abre", "abrir", "lanza"), cliticos=True):
        return IntentResult(kind="ambiguous",
                            clarification="¿Qué aplicación quieres abrir? Puedo abrir cualquier app instalada: dime su nombre (por ejemplo Chrome, WhatsApp, Word, Notion).",
                            reason="App no especificada")

    return IntentResult(kind="chat")


# Pregunta conceptual: «para qué sirve hibernar el computador», «es malo
# reiniciar el pc todos los días», «cómo calculo el volumen de un cilindro».
# Las reglas de acción son del tipo `verbo.*objeto` y se disparaban con solo
# ver las dos palabras (suspendían, apagaban o cambiaban el volumen ante una
# pregunta). Anclada al INICIO (tras muletillas): «pon el volumen en 30, que
# está bajo» o «abre chrome y explícame…» siguen siendo órdenes.
_PREGUNTA_CONCEPTUAL = re.compile(
    r'^(?:(?:jarvis|oye|ome|hola|bueno|pues|parce|gracias|y|una\s+pregunta)\b[\s,.:;!?]*)*'
    r'(?:por\s+que\b|para\s+que\s+(?:sirve|sirven|es|son)\b|'
    r'que\s+(?:diferencia|pasa\s+(?:si|cuando)|significa|es\s+mejor|opinas|tan\s+malo)\b|'
    r'que\s+(?:\w+\s+){1,4}(?:es|son|seria)\s+(?:mejor|peor|recomendable|ideal)\b|'
    r'(?:es|seria|sera)\s+(?:malo|bueno|mejor|peor|seguro|peligroso|recomendable|normal|'
    r'necesario|sano|grave|cierto)\b|'
    r'(?:conviene|deberia|vale\s+la\s+pena)\b|'
    r'como\s+(?:calculo|funciona|afecta|influye|hago\s+para|puedo\s+saber|se\s+\w+)\b|'
    r'explic\w*|'
    r'cuant[oa]s?\s+(?:\w+\s+)?(?:consume|consumen|gasta|gastan|tarda|dura|cuesta|afecta)\b|'
    r'cada\s+cuanto\b|'
    # hipótesis «si juan es más alto que pedro…» (no «sí, abre chrome» ni
    # «sí señor, apágalo»: la ñ sobrevive a _sin_tildes)
    r'si\s+(?!(?:se[nñ]or|claro|dale|porfa|por\s+favor|hazlo|de\s+una)\b)\w+\s+\w+)',
    re.IGNORECASE)

# Lo que una pregunta conceptual NO puede disparar: acciones, planes,
# lecturas de herramienta (clima, wiki…) ni aclaraciones de «¿qué app?».
# Las prohibiciones («no abras chrome») y los rechazos de seguridad se
# conservan: son seguros por construcción.
_KINDS_QUE_CEDE_LA_PREGUNTA = frozenset({"tool_execute", "tool_plan", "tool_read", "ambiguous"})
# Herramientas que YA razonan con un modelo («explícame lo que hay en mi
# pantalla», «pregúntale a wolfram por qué…»): ceder la pregunta las perdería.
_HERRAMIENTAS_QUE_RAZONAN = frozenset({"see_screen", "prepare_day", "wolfram"})


# Signos de apertura y comillas: «¿Es malo reiniciar…?» escrito con
# ortografía correcta (HUD, teclado) no casaba con la guarda anclada a ^ y
# reiniciaba el equipo. Se quitan solo para DECIDIR si es pregunta.
_SIGNOS_APERTURA = re.compile(r'[¿¡"«»“”‘’\'()\[\]]')


def es_pregunta_conceptual(message: str) -> bool:
    plano = _SIGNOS_APERTURA.sub(" ", message)
    m = _normalizar_morfologia(corregir_oido(_sin_tildes(plano.strip()))).lower()
    return bool(_PREGUNTA_CONCEPTUAL.search(m.strip()))


def parse_intent(message: str) -> IntentResult:
    intent = _parse_intent_base(message)
    if (intent.kind in _KINDS_QUE_CEDE_LA_PREGUNTA
            and intent.tool not in _HERRAMIENTAS_QUE_RAZONAN
            and es_pregunta_conceptual(message)):
        return IntentResult(kind="chat",
                            reason=f"Pregunta conceptual: la razona el modelo (parser: {intent.tool or intent.kind})")
    return intent
