"""
JARVIS Local - Spotify
Busca y reproduce canciones en la cuenta de Spotify del usuario via la API
oficial (Web API, libreria spotipy). Requiere Premium: la API de Spotify no
permite controlar la reproduccion remota con cuentas gratuitas.

Si la app oficial de Spotify no esta abierta en este PC, JARVIS la abre solo
y espera a que aparezca como dispositivo Connect antes de reproducir (ver
docs/spotify.md). Un cliente headless como spotifyd seria mas comodo pero hoy
no es viable: falla al descifrar el audio por un bug abierto en librespot
(spotifyd#1385).

Configuracion en secrets.yaml:
    spotify:
      client_id: "..."
      client_secret: "..."
      redirect_uri: "http://127.0.0.1:8888/callback"

La primera reproduccion abre el navegador para autorizar la cuenta; el token
queda cacheado en data/.spotify_cache y se refresca solo despues.
"""
import json
import re
import shutil
import subprocess
import time

from jarvis_local.config import BASE_DIR, get_secrets
from jarvis_local.logging_config import get_logger
from jarvis_local.safety.policy import ActionPlan, ActionStatus, RiskLevel

logger = get_logger("tools.spotify")

SCOPES = ("user-modify-playback-state user-read-playback-state "
          "user-read-recently-played user-library-modify "
          "playlist-read-private playlist-read-collaborative")
DEFAULT_REDIRECT_URI = "http://127.0.0.1:8888/callback"

REAUTH_MSG = ("El acceso a su cuenta de Spotify caduco o fue revocado, señor. "
              "Vuelva a autorizar con:\n"
              "  python -m jarvis_local.cli --reauth-spotify")
RED_MSG = ("No pude contactar a Spotify para renovar el acceso, señor. "
           "Verifique su conexión a internet e inténtelo de nuevo; "
           "su autorización sigue guardada.")
# Cuantos segundos esperar a que la app recien abierta se registre como
# dispositivo Connect. MEDIDO en frio: 14,8 s en este equipo (snap, disco
# mecanico) -- con el valor anterior (15 s) la primera peticion del dia
# quedaba al borde del timeout y fallaba por pura carrera con el arranque
# de la app, asi que se sube a 25 s. Cuesta solo cuando hay que abrirla.
ESPERA_APERTURA_SEGUNDOS = 25
# Candidatos a pedir en la busqueda de texto libre (ultimo recurso, ver
# _buscar_track): con varios se puede preferir una coincidencia EXACTA de
# nombre sobre lo que Spotify puso primero por relevancia.
CANDIDATOS_BUSQUEDA = 5

_TITULO_ARTISTA = re.compile(r'^(.+)\s+de\s+(.+)$', re.IGNORECASE)


def has_credentials() -> bool:
    cfg = get_secrets().get("spotify", {}) or {}
    client_id = cfg.get("client_id", "")
    client_secret = cfg.get("client_secret", "")
    placeholders = ("TU-CLIENT-ID", "TU-CLIENT-SECRET", "")
    return client_id not in placeholders and client_secret not in placeholders


def _client():
    """Cliente autenticado de Spotify, o None si falta spotipy o configurar."""
    if not has_credentials():
        return None
    try:
        import spotipy
        from spotipy.oauth2 import SpotifyOAuth
    except ImportError:
        return None
    cfg = get_secrets()["spotify"]
    # UNA sola fuente para la ruta del cache: `_CACHE_PATH` (recompute aqui
    # hacia que los tests no pudieran redirigirlo y que el respaldo y el
    # cache pudieran desacoplarse en el futuro).
    _CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    auth = SpotifyOAuth(
        client_id=cfg["client_id"],
        client_secret=cfg["client_secret"],
        redirect_uri=cfg.get("redirect_uri", DEFAULT_REDIRECT_URI),
        scope=SCOPES,
        cache_path=str(_CACHE_PATH),
        # NUNCA abrir el navegador por su cuenta en una peticion normal (puede
        # venir por voz, headless...). Si el token esta muerto se da un mensaje
        # accionable; la re-autorizacion se hace con `--reauth-spotify`.
        open_browser=False,
    )
    # Sin token cacheado valido NO se crea el cliente: `spotipy.Spotify`
    # llamaria a auth.get_access_token() sin codigo, que imprime la URL de
    # autorizacion y BLOQUEA en input() esperando que el usuario pegue la
    # URL de retorno -> cuelga JARVIS (visto en el banco de pruebas).
    # get_cached_token() lee/refresca el cache sin pedir nada por stdin.
    global _ultimo_error_token
    _ultimo_error_token = None
    token = _leer_token(auth)
    if not token and _restaurar_respaldo():
        # Cache borrado/corrupto por causas ajenas a Spotify: se reintenta
        # una vez con la copia de seguridad antes de molestar al usuario.
        token = _leer_token(auth)
    if not token:
        logger.info("Spotify: sin token cacheado valido "
                    "(falta autorizar o cambiaron los scopes).")
        return None
    _respaldar_cache()
    return spotipy.Spotify(auth_manager=auth)


_CACHE_PATH = BASE_DIR / "data" / ".spotify_cache"

# Ultima excepcion que impidio validar/refrescar el token en `_client()`. Se
# consume en `_cliente_o_error` para distinguir un token muerto (reautorizar)
# de un bache de red transitorio (reintentar, sin borrar nada). Antes se
# tragaba el error y todo fallo lucia igual: "reautorice" -- asi era
# imposible saber POR QUE "volvia a fallar".
_ultimo_error_token: Exception | None = None


def _backup_path():
    """Ruta de la copia de respaldo del token. Se calcula en cada llamada
    (no es constante de modulo) para que los tests que monkeypatchean
    `_CACHE_PATH` redirijan tambien el respaldo."""
    return _CACHE_PATH.with_name(_CACHE_PATH.name + ".bak")


def _respaldar_cache() -> None:
    """Copia de seguridad del token (misma carpeta; copy2 conserva el 0600
    con que spotipy lo escribe). NUNCA debe tumbar la operacion principal:
    si el respaldo falla, solo queda anotado en el log."""
    try:
        if _CACHE_PATH.exists():
            shutil.copy2(_CACHE_PATH, _backup_path())
    except OSError as e:
        logger.warning(f"Spotify: no se pudo respaldar el token: {e}")


def _restaurar_respaldo() -> bool:
    """Recupera el token desde la copia de seguridad. Cubre el borrado
    externo del cache (git clean, limpieza de disco) y la corrupcion por
    un corte a mitad de escritura: el usuario ni se entera."""
    bak = _backup_path()
    if not bak.exists():
        return False
    try:
        shutil.copy2(bak, _CACHE_PATH)
    except OSError as e:
        logger.warning(f"Spotify: no se pudo restaurar el respaldo: {e}")
        return False
    logger.warning("Spotify: token restaurado desde la copia de seguridad.")
    return True


def _borrar_tokens() -> None:
    """Borra cache Y respaldo. Solo se usa cuando Spotify confirmo que el
    token esta muerto (invalid_grant/revocado) o antes de reautorizar: si
    se borrara solo el cache, el respaldo resucitaria un token muerto."""
    _CACHE_PATH.unlink(missing_ok=True)
    _backup_path().unlink(missing_ok=True)


def _leer_token(auth):
    """get_cached_token() SIN tragar el error: lo anota en el log y lo deja
    en `_ultimo_error_token` para que `_cliente_o_error` decida el mensaje
    (red transitoria vs token muerto)."""
    global _ultimo_error_token
    try:
        return auth.get_cached_token()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"Spotify: no se pudo validar/refrescar el token: {e!r}")
        _ultimo_error_token = e
        return None


def _es_error_auth(e: Exception) -> bool:
    """El fallo es de autenticacion/token, no de reproduccion."""
    if getattr(e, "http_status", None) == 401:
        return True
    n = type(e).__name__.lower()
    m = str(e).lower()
    return ("oauth" in n or "invalid_grant" in m or "refresh token" in m
            or "no token" in m or "revoked" in m)


def _es_error_de_red(e: Exception | None) -> bool:
    """El fallo fue de CONECTIVIDAD, no de token: un bache de red no revoca
    la cuenta, asi que no se debe borrar el cache ni pedir reautorizacion."""
    if e is None:
        return False
    try:
        import requests
    except ImportError:
        return False
    return isinstance(e, (requests.exceptions.ConnectionError,
                          requests.exceptions.Timeout))


def _intentar_refresco() -> str:
    """Renovacion manual del access token usando el refresh_token guardado.

    Devuelve:
      - "ok":     token fresco listo; la operacion puede reintentarse.
      - "muerto": Spotify rechazo el refresh_token (o no hay): reautorizar.
      - "red":    no se pudo saber por un fallo de conectividad: NO se toca
                  nada, el token sigue siendo valido; reintentar mas tarde.
    """
    try:
        from spotipy.oauth2 import SpotifyOAuth
    except ImportError:
        return "muerto"
    if not _CACHE_PATH.exists():
        _restaurar_respaldo()
    try:
        datos = json.loads(_CACHE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "muerto"
    refresh_token = datos.get("refresh_token")
    if not refresh_token:
        return "muerto"
    cfg = get_secrets()["spotify"]
    auth = SpotifyOAuth(
        client_id=cfg["client_id"], client_secret=cfg["client_secret"],
        redirect_uri=cfg.get("redirect_uri", DEFAULT_REDIRECT_URI),
        scope=SCOPES, cache_path=str(_CACHE_PATH), open_browser=False,
    )
    try:
        auth.refresh_access_token(refresh_token)  # guarda el token fresco
    except Exception as e:  # noqa: BLE001
        logger.warning(f"Spotify: el refresco manual fallo: {e!r}")
        return "red" if _es_error_de_red(e) else "muerto"
    _respaldar_cache()
    logger.info("Spotify: access token renovado manualmente.")
    return "ok"


def reauthorize() -> str:
    """Borra el token cacheado y corre el flujo OAuth (abre el navegador una
    vez). Para el comando `--reauth-spotify`, no para una peticion normal."""
    if not has_credentials():
        return ("Spotify no está configurado, señor. Agregue client_id y "
                "client_secret a secrets.yaml.")
    try:
        import spotipy  # noqa: F401
        from spotipy.oauth2 import SpotifyOAuth
    except ImportError:
        return "Falta instalar la libreria de Spotify: pip install spotipy."
    _borrar_tokens()
    cfg = get_secrets()["spotify"]
    auth = SpotifyOAuth(
        client_id=cfg["client_id"], client_secret=cfg["client_secret"],
        redirect_uri=cfg.get("redirect_uri", DEFAULT_REDIRECT_URI),
        scope=SCOPES, cache_path=str(_CACHE_PATH), open_browser=True,
    )
    try:
        auth.get_access_token(as_dict=False)
    except Exception as e:  # noqa: BLE001
        # Tipico: el puerto 8888 del callback esta ocupado por otra app, o el
        # usuario cerro el navegador. Sin este mensaje salia un traceback.
        logger.error(f"Spotify: fallo la autorizacion: {e!r}")
        return (f"No pude completar la autorización de Spotify, señor: {e}. "
                "Si otra aplicación está usando el puerto 8888, ciérrela e "
                "inténtelo de nuevo.")
    if not _CACHE_PATH.exists():
        # spotipy traga los OSError al escribir el cache (solo un warning en
        # su propio logger): sin este chequeo el usuario autoriza en vano
        # una y otra vez sin saber que el token nunca se guardo.
        logger.error(f"Spotify: autorizacion completada pero no se pudo "
                     f"escribir el token en {_CACHE_PATH}")
        return ("La autorización se completo pero no pude guardar el token en "
                f"{_CACHE_PATH}, señor. Verifique los permisos de la carpeta data/.")
    _respaldar_cache()
    return "Spotify autorizado, señor. Ya puedo reproducir su música."


def _pc_device(devices: list[dict]) -> dict | None:
    return next((d for d in devices if d.get("type") == "Computer"), None)


def _abrir_spotify_y_esperar(sp) -> str | None:
    """Abre la app de Spotify en este PC y espera a que aparezca como
    dispositivo Connect. None si no esta instalada o no llega a tiempo."""
    spotify_bin = shutil.which("spotify")
    if not spotify_bin:
        return None
    try:
        subprocess.Popen([spotify_bin], stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError as e:
        logger.error(f"No se pudo abrir Spotify: {e}")
        return None

    for _ in range(ESPERA_APERTURA_SEGUNDOS):
        time.sleep(1)
        pc = _pc_device(sp.devices().get("devices", []))
        if pc:
            return pc["id"]
    return None


def _device_id(sp) -> str | None:
    """ID del dispositivo Spotify Connect a usar.

    Prefiere SIEMPRE este PC sobre el celular, un altavoz u otro aparato de
    la cuenta: JARVIS corre en este equipo, y el usuario espera que la
    musica suene aqui. Si la app no esta abierta, la abre y espera; el flag
    "is_active" de Spotify no sirve para decidir esto por si solo -- marca
    como activo el ultimo dispositivo usado, que a menudo es el celular.
    Solo si no se puede abrir la app en este PC se cae al dispositivo activo
    o, en su defecto, al primero disponible.
    """
    devices = sp.devices().get("devices", [])
    esta_pc = _pc_device(devices)
    if esta_pc:
        return esta_pc["id"]

    abierto = _abrir_spotify_y_esperar(sp)
    if abierto:
        return abierto

    if not devices:
        return None
    activo = next((d for d in devices if d.get("is_active")), None)
    return (activo or devices[0])["id"]


_PALABRAS_VACIAS_MIN = 2  # ignora "el", "la", "de", "yo"... al comparar titulos


def _resolver_artista(sp, nombre: str) -> dict | None:
    """Busca un artista por nombre libre. Tolera tildes/mayusculas distintas
    (la busqueda de artista de Spotify es mucho mas permisiva que su filtro
    de campo `artist:`, que exige coincidencia casi exacta con tildes)."""
    items = sp.search(q=nombre, type="artist", limit=1).get("artists", {}).get("items", [])
    return items[0] if items else None


def _mejor_por_palabras(titulo: str, tracks: list[dict]) -> dict | None:
    """De una lista de canciones candidatas, la que mas se parece al titulo
    pedido por solapamiento de palabras (Jaccard: interseccion / union).
    None si ninguna comparte nada -- mejor no inventar una coincidencia sin
    ninguna relacion.

    Existe porque los pedidos de cancion suelen ser una PARAFRASIS de la
    letra, no el titulo exacto ("yo soy el rey" por "El Rey"): exigir texto
    exacto (via `track:"..."`) falla justo en el caso mas comun.

    Se usa la proporcion (Jaccard), no el conteo simple de palabras en
    comun: contar a secas empataba "El Rey" (comparte "rey") con "Soy
    Mexico" (comparte "soy") en 1 palabra cada una, y el desempate quedaba
    a merced del orden de iteracion de un set (no determinista entre
    ejecuciones). El titulo mas CORTO y mas parecido en proporcion al
    pedido gana ese empate porque "el rey" es una porcion mayor de "yo soy
    el rey" que "soy mexico".
    """
    palabras_pedido = set(titulo.lower().split())
    if not palabras_pedido or not tracks:
        return None
    mejor, mejor_puntaje = None, 0.0
    for t in tracks:
        palabras_track = set(t.get("name", "").lower().split())
        interseccion = palabras_pedido & palabras_track
        if not interseccion:
            continue
        puntaje = len(interseccion) / len(palabras_pedido | palabras_track)
        if puntaje > mejor_puntaje:
            mejor, mejor_puntaje = t, puntaje
    return mejor


# Cuantas palabras del titulo probar, combinadas con el filtro de artista.
# "artist-top-tracks" esta bloqueado para apps nuevas (403, restriccion de
# Spotify) y `artist:"X" <varias palabras>` falla si el titulo es una
# parafrasis de la letra en vez del titulo exacto (measured: "artist:X yo
# soy el rey" -> 0 resultados). Probar UNA palabra significativa a la vez
# si funciona, y varias palabras cortas ("yo", "soy", "el") no distinguen
# nada -- se descartan.
_PALABRAS_A_PROBAR = 3


def _buscar_por_artista(sp, query: str) -> dict | None:
    """Si el usuario dijo '<cancion> de <artista>' (patron muy comun en
    espanol): resuelve el artista primero (tolera tildes) y prueba, una por
    una, las palabras mas significativas del titulo combinadas con el
    filtro exacto de artista -- acumula candidatos y se queda con el que
    mas palabras comparte con lo pedido. None si el patron no aplica, el
    artista no existe en Spotify, o ninguna palabra encontro nada.
    """
    m = _TITULO_ARTISTA.match(query.strip())
    if not m:
        return None
    titulo, nombre_artista = m.group(1).strip(), m.group(2).strip()
    if not titulo or not nombre_artista:
        return None
    artista = _resolver_artista(sp, nombre_artista)
    if artista is None:
        return None
    nombre_canonico = artista["name"].replace('"', "")

    palabras = sorted({w for w in titulo.lower().split()
                       if len(w) > _PALABRAS_VACIAS_MIN},
                      key=len, reverse=True)
    candidatos: dict[str, dict] = {}
    for palabra in palabras[:_PALABRAS_A_PROBAR]:
        items = sp.search(q=f'artist:"{nombre_canonico}" {palabra}',
                          type="track", limit=5).get("tracks", {}).get("items", [])
        for it in items:
            candidatos[it["uri"]] = it
    return _mejor_por_palabras(titulo, list(candidatos.values()))


def _buscar_track(sp, query: str) -> dict | None:
    """Busca una cancion. Si el patron '<cancion> de <artista>' aplica y
    encuentra algo entre lo mas popular de ese artista, se usa eso (mucho
    mas preciso); si no, se cae a la busqueda de texto libre de Spotify.
    """
    track = _buscar_por_artista(sp, query)
    if track:
        return track
    items = sp.search(q=query, type="track",
                      limit=CANDIDATOS_BUSQUEDA).get("tracks", {}).get("items", [])
    if not items:
        return None
    # El ranking de relevancia de Spotify a veces pone una version poco
    # conocida antes que la cancion exacta que se pidio (ver "I Wanna Be
    # Yours" -> "I WANNA BE YOUR SLAVE" de Maneskin). Sin "popularity"
    # disponible, una coincidencia EXACTA de nombre (sin importar mayusculas)
    # es la mejor senal barata que queda para desempatar a favor de la
    # version que el usuario realmente pidio.
    exacta = next((t for t in items
                   if t.get("name", "").lower() == query.strip().lower()), None)
    return exacta or items[0]


def _cliente_o_error(plan: ActionPlan):
    """Cliente autenticado de Spotify, o None tras dejar `plan` en ERROR con
    el mensaje accionable correspondiente (sin credenciales, falta spotipy,
    o sin token cacheado valido -- pide reautorizar). Extraido para no
    repetir este chequeo en cada funcion de tools/spotify.py."""
    if not has_credentials():
        plan.status = ActionStatus.ERROR
        plan.result = (
            "Spotify no está configurado, señor. Cree una app gratis en "
            "developer.spotify.com/dashboard y agregue client_id y "
            "client_secret a secrets.yaml."
        )
        return None

    global _ultimo_error_token
    _ultimo_error_token = None  # solo vale lo que ESTE _client() deje
    sp = _client()
    if sp is None:
        plan.status = ActionStatus.ERROR
        try:
            import spotipy  # noqa: F401
        except ImportError:
            plan.result = "Falta instalar la libreria de Spotify: pip install spotipy."
        else:
            # Se consume aqui para no filtrar estado a llamadas futuras.
            error_token, _ultimo_error_token = _ultimo_error_token, None
            if _es_error_de_red(error_token):
                # Bache de red al refrescar: el token SIGUE ahi. Borrarlo
                # convertia un problema transitorio en una reautorizacion
                # forzada -- causa historica del "vuelve a fallar".
                plan.result = RED_MSG
            else:
                # spotipy esta, pero no hay token cacheado valido: reautorizar.
                _borrar_tokens()
                plan.result = REAUTH_MSG
        return None
    return sp


def _manejar_error_spotify(e: Exception, plan: ActionPlan, *,
                            msg_403: str | None = None,
                            msg_404: str | None = None,
                            msg_generic: str | None = None) -> None:
    """Traduce una excepcion de spotipy/la Web API a un ActionPlan.ERROR con
    mensaje accionable, mutando `plan` in-place. Mismo contrato de errores
    HTTP para las ~18 funciones de este modulo (auth/403/404/429/generico):
    se extrae porque es literalmente el mismo bloque, no una abstraccion
    prematura sobre codigo que aun podria divergir."""
    msg = str(e)
    plan.status = ActionStatus.ERROR
    plan.error = msg
    status = getattr(e, "http_status", None)
    if _es_error_auth(e):
        # Antes de declarar el token muerto se intenta renovar con el
        # refresh_token: un 401 a mitad de operacion (p. ej. el access token
        # expiro entre la validacion y la llamada) se sana solo y el usuario
        # solo tiene que repetir el pedido -- NUNCA ve un "reautorice" falso.
        estado = _intentar_refresco()
        if estado == "ok":
            plan.result = ("Tuve un tropiezo de autenticación con Spotify, señor, "
                           "pero renove el acceso. Inténtelo de nuevo.")
        elif estado == "red":
            plan.result = RED_MSG
        else:
            # token muerto de verdad (invalid_grant/revocado): borrar todo
            # y dar el comando de reautorizacion.
            _borrar_tokens()
            plan.result = REAUTH_MSG
    elif status == 403 or "premium" in msg.lower():
        plan.result = msg_403 or (
            "Spotify rechazo la acción, señor. Esta función requiere una "
            "cuenta Premium.")
    elif status == 404:
        plan.result = msg_404 or (
            "El dispositivo dejo de estar disponible, señor. Inténtelo de nuevo.")
    elif status == 429:
        plan.result = "Spotify esta limitando las solicitudes, señor. Espere un momento."
    else:
        prefix = msg_generic or "No pude completar la acción en Spotify"
        plan.result = f"{prefix}, señor: {msg}"
    logger.error(f"Error en Spotify: {e}")


MSG_SIN_DISPOSITIVO = (
    "No pude abrir Spotify en este equipo, señor. Verifique que "
    "este instalado, o abralo usted mismo e intente de nuevo."
)
MSG_NO_SONO = (
    "Spotify aceptó la orden pero no empezó a sonar, señor. Compruebe que la "
    "app este abierta y con la sesión iniciada, e inténtelo de nuevo."
)
# La Web API contesta 204 (exito) aunque el dispositivo luego NO arranque:
# sin comprobarlo, JARVIS afirmaba estar reproduciendo mientras el usuario no
# oia nada. Tras mandar "reproducir" se sondea el estado unas pocas veces.
_VERIFICAR_INTENTOS = 3
_VERIFICAR_ESPERA = 1.0


def _dispositivo_control(sp) -> str | None:
    """Dispositivo a usar para CONTROLAR lo que suena (pausa, siguiente,
    volumen, aleatorio, repeticion, cola).

    A diferencia de `_device_id` (que SIEMPRE prefiere este PC porque ahi se
    espera escuchar la musica que se PIDE), aqui manda el dispositivo que esta
    ACTIVO ahora mismo -- que es donde esta sonando la musica, sea este PC, el
    celular o un parlante -- y solo si no hay ninguno activo se cae a este PC
    (abriendolo si hace falta). Antes estos comandos se enviaban sin
    `device_id`, y Spotify los aplicaba a "cualquier dispositivo activo": con
    la app cerrada, `pausa` o `siguiente` fallaban con 404.
    """
    devices = sp.devices().get("devices", [])
    activo = next((d for d in devices if d.get("is_active")), None)
    if activo:
        return activo["id"]
    return _device_id(sp)


def _dispositivo_control_o_error(sp, plan: ActionPlan):
    """`_dispositivo_control` o ERROR accionable (mutando `plan`)."""
    device_id = _dispositivo_control(sp)
    if device_id is None:
        plan.status = ActionStatus.ERROR
        plan.result = MSG_SIN_DISPOSITIVO
        return None
    return device_id


def _arranco_de_verdad(sp, device_id: str) -> bool:
    """True si el dispositivo esta sonando AHORA; False si sigue parado.

    Si no se puede consultar el estado, se da por bueno: que falle la
    comprobacion no debe convertirse en un error falso sobre algo que quizas
    si empezo a sonar.
    """
    for _ in range(_VERIFICAR_INTENTOS):
        time.sleep(_VERIFICAR_ESPERA)
        try:
            actual = sp.current_playback() or {}
        except Exception:  # noqa: BLE001
            return True
        dispositivo = (actual.get("device") or {}).get("id")
        if actual.get("is_playing") and dispositivo == device_id:
            return True
    return False


def _confirmar_estado(sp, predicado) -> bool:
    """Sondea `sp.current_playback()` unas pocas veces y confirma que
    `predicado(estado)` se cumple -- la misma idea de `_arranco_de_verdad`,
    generalizada. La Web API de Spotify contesta 204 (exito) aunque el
    dispositivo remoto nunca reaccione de verdad: antes, pausa/reanudar/
    siguiente/anterior/volumen/aleatorio/repetir/transferir afirmaban
    "listo, senor" sin comprobar nada, a diferencia de `play_song` y
    compania (que sí usan `_arranco_de_verdad`) -- inconsistente dentro del
    propio archivo, y en contra de lo que `catalog.py` ya declara como
    `verify=` para estas mismas herramientas. Si no se puede consultar el
    estado, se da por bueno: que falle la comprobación no debe inventar un
    error sobre algo que quizás sí funcionó."""
    for _ in range(_VERIFICAR_INTENTOS):
        time.sleep(_VERIFICAR_ESPERA)
        try:
            actual = sp.current_playback() or {}
        except Exception:  # noqa: BLE001
            return True
        if predicado(actual):
            return True
    return False


def _reproducir(sp, device_id: str, **kwargs) -> bool:
    """Manda reproducir y COMPRUEBA que empieza a sonar.

    Segundo intento con el dispositivo recien resuelto: la app tarda en
    registrarse y el `device_id` con el que se mando la orden puede quedar
    obsoleto entre la busqueda y el play.
    """
    sp.start_playback(device_id=device_id, **kwargs)
    if _arranco_de_verdad(sp, device_id):
        return True
    otro = _dispositivo_control(sp)
    if otro and otro != device_id:
        sp.start_playback(device_id=otro, **kwargs)
        return _arranco_de_verdad(sp, otro)
    return False


def play_song(query: str) -> ActionPlan:
    """Busca una cancion (o artista) por nombre y la reproduce en Spotify."""
    query = (query or "").strip()
    plan = ActionPlan(action="reproducir_spotify", params={"cancion": query},
                      risk=RiskLevel.EXECUTE, reason="Reproducir en Spotify")

    if not query:
        plan.status = ActionStatus.ERROR
        plan.result = "¿Qué canción desea escuchar, señor?"
        return plan

    sp = _cliente_o_error(plan)
    if sp is None:
        return plan

    try:
        track = _buscar_track(sp, query)
        if track is None:
            plan.status = ActionStatus.ERROR
            plan.result = f"No encontré '{query}' en Spotify, señor."
            return plan

        device_id = _device_id(sp)
        if device_id is None:
            plan.status = ActionStatus.ERROR
            plan.result = MSG_SIN_DISPOSITIVO
            return plan

        if not _reproducir(sp, device_id, uris=[track["uri"]]):
            plan.status = ActionStatus.ERROR
            plan.result = MSG_NO_SONO
            return plan
        artistas = ", ".join(a["name"] for a in track.get("artists", []))
        nombre = track.get("name", query)
        plan.result = (f"Reproduciendo '{nombre}' de {artistas} en Spotify, señor."
                       if artistas else
                       f"Reproduciendo '{nombre}' en Spotify, señor.")
        plan.status = ActionStatus.EXECUTED
    except Exception as e:
        _manejar_error_spotify(
            e, plan,
            msg_403=("Spotify rechazo la reproducción, señor. Esta función "
                     "requiere una cuenta Premium."),
            msg_404=("El dispositivo dejo de estar disponible justo antes de "
                     "reproducir, señor. Inténtelo de nuevo."),
            msg_generic="No pude reproducir en Spotify")
    return plan


# ==========================================================================
# Paquete 1 -- Control avanzado por API
#
# A diferencia del control MPRIS generico de media_controls.py (pausa/
# siguiente/anterior/volumen del sistema, funciona con cualquier reproductor
# local), estas funciones hablan directo con la Web API de Spotify: siguen
# funcionando aunque el dispositivo activo sea remoto (celular, parlante
# Connect), y cubren capacidades que MPRIS no tiene (shuffle, repeat, cola,
# volumen del dispositivo Connect en vez del sistema operativo).
# ==========================================================================

def pause_playback() -> ActionPlan:
    """Pausa la reproduccion en Spotify via la Web API."""
    plan = ActionPlan(action="pausar_spotify", risk=RiskLevel.EXECUTE,
                      reason="Pausar en Spotify")
    sp = _cliente_o_error(plan)
    if sp is None:
        return plan
    try:
        device_id = _dispositivo_control_o_error(sp, plan)
        if device_id is None:
            return plan
        sp.pause_playback(device_id=device_id)
        if _confirmar_estado(sp, lambda s: s.get("is_playing") is False):
            plan.result = "Pausado, señor."
            plan.status = ActionStatus.EXECUTED
        else:
            plan.status = ActionStatus.ERROR
            plan.result = ("Spotify aceptó la orden pero la música sigue sonando, "
                           "señor. Inténtelo de nuevo.")
    except Exception as e:
        _manejar_error_spotify(
            e, plan,
            msg_403="No hay música reproduciéndose en Spotify para pausar, señor.",
            msg_generic="No pude pausar Spotify")
    return plan


def resume_playback() -> ActionPlan:
    """Reanuda la reproduccion en Spotify via la Web API."""
    plan = ActionPlan(action="reanudar_spotify", risk=RiskLevel.EXECUTE,
                      reason="Reanudar en Spotify")
    sp = _cliente_o_error(plan)
    if sp is None:
        return plan
    try:
        device_id = _dispositivo_control_o_error(sp, plan)
        if device_id is None:
            return plan
        sp.start_playback(device_id=device_id)
        if _confirmar_estado(sp, lambda s: s.get("is_playing") is True):
            plan.result = "Reanudado, señor."
            plan.status = ActionStatus.EXECUTED
        else:
            plan.status = ActionStatus.ERROR
            plan.result = MSG_NO_SONO
    except Exception as e:
        _manejar_error_spotify(
            e, plan,
            msg_403=("No hay nada para reanudar en Spotify, señor. Pida una "
                     "canción primero."),
            msg_generic="No pude reanudar Spotify")
    return plan


def next_track() -> ActionPlan:
    """Salta a la siguiente cancion en Spotify via la Web API."""
    plan = ActionPlan(action="siguiente_cancion_spotify", risk=RiskLevel.EXECUTE,
                      reason="Siguiente canción en Spotify")
    sp = _cliente_o_error(plan)
    if sp is None:
        return plan
    try:
        device_id = _dispositivo_control_o_error(sp, plan)
        if device_id is None:
            return plan
        antes = (sp.current_playback() or {}).get("item") or {}
        id_antes = antes.get("id")
        sp.next_track(device_id=device_id)
        if _confirmar_estado(sp, lambda s: ((s.get("item") or {}).get("id")) != id_antes):
            plan.result = "Siguiente canción, señor."
            plan.status = ActionStatus.EXECUTED
        else:
            plan.status = ActionStatus.ERROR
            plan.result = ("Spotify aceptó la orden pero sigue sonando la misma "
                           "canción, señor. Inténtelo de nuevo.")
    except Exception as e:
        _manejar_error_spotify(e, plan, msg_generic="No pude saltar la canción en Spotify")
    return plan


def previous_track() -> ActionPlan:
    """Vuelve a la cancion anterior en Spotify via la Web API."""
    plan = ActionPlan(action="cancion_anterior_spotify", risk=RiskLevel.EXECUTE,
                      reason="Canción anterior en Spotify")
    sp = _cliente_o_error(plan)
    if sp is None:
        return plan
    try:
        device_id = _dispositivo_control_o_error(sp, plan)
        if device_id is None:
            return plan
        antes = (sp.current_playback() or {}).get("item") or {}
        id_antes = antes.get("id")
        sp.previous_track(device_id=device_id)
        if _confirmar_estado(sp, lambda s: ((s.get("item") or {}).get("id")) != id_antes):
            plan.result = "Canción anterior, señor."
            plan.status = ActionStatus.EXECUTED
        else:
            plan.status = ActionStatus.ERROR
            plan.result = ("Spotify aceptó la orden pero sigue sonando la misma "
                           "canción, señor. Inténtelo de nuevo.")
    except Exception as e:
        _manejar_error_spotify(
            e, plan,
            msg_403=("Spotify no me dejo retroceder, señor. Lo impide durante "
                     "los primeros segundos de la canción: inténtelo en un momento."),
            msg_generic="No pude volver a la canción anterior en Spotify")
    return plan


def set_volume(nivel: int) -> ActionPlan:
    """Fija el volumen de reproduccion en Spotify (0-100) en el dispositivo
    Connect activo -- a diferencia del volumen del sistema operativo, esto
    funciona aunque el dispositivo sea un celular o un parlante remoto."""
    nivel = max(0, min(100, int(nivel)))
    plan = ActionPlan(action="volumen_spotify", params={"nivel": nivel},
                      risk=RiskLevel.EXECUTE,
                      reason=f"Fijar volumen de Spotify a {nivel}")
    sp = _cliente_o_error(plan)
    if sp is None:
        return plan
    try:
        device_id = _dispositivo_control_o_error(sp, plan)
        if device_id is None:
            return plan
        sp.volume(nivel, device_id=device_id)
        # +/-2 de tolerancia: Spotify a veces redondea el volumen recibido.
        if _confirmar_estado(
            sp, lambda s: abs((s.get("device") or {}).get("volume_percent", -999) - nivel) <= 2
        ):
            plan.result = f"Volumen de Spotify al {nivel}%, señor."
            plan.status = ActionStatus.EXECUTED
        else:
            plan.status = ActionStatus.ERROR
            plan.result = ("Spotify aceptó la orden pero el volumen no cambió, "
                           "señor. Inténtelo de nuevo.")
    except Exception as e:
        _manejar_error_spotify(e, plan, msg_generic="No pude ajustar el volumen de Spotify")
    return plan


def set_shuffle(activar: bool) -> ActionPlan:
    """Activa o desactiva el modo aleatorio en Spotify."""
    activar = bool(activar)
    plan = ActionPlan(action="aleatorio_spotify", params={"activar": activar},
                      risk=RiskLevel.EXECUTE,
                      reason="Activar aleatorio" if activar else "Desactivar aleatorio")
    sp = _cliente_o_error(plan)
    if sp is None:
        return plan
    try:
        device_id = _dispositivo_control_o_error(sp, plan)
        if device_id is None:
            return plan
        sp.shuffle(activar, device_id=device_id)
        if _confirmar_estado(sp, lambda s: s.get("shuffle_state") == activar):
            plan.result = ("Modo aleatorio activado, señor." if activar
                           else "Modo aleatorio desactivado, señor.")
            plan.status = ActionStatus.EXECUTED
        else:
            plan.status = ActionStatus.ERROR
            plan.result = ("Spotify aceptó la orden pero el modo aleatorio no "
                           "cambio, señor. Inténtelo de nuevo.")
    except Exception as e:
        _manejar_error_spotify(e, plan, msg_generic="No pude cambiar el modo aleatorio de Spotify")
    return plan


_REPEAT_MODOS = {"cancion": "track", "lista": "context", "no": "off"}


def set_repeat(modo: str) -> ActionPlan:
    """Fija el modo de repeticion en Spotify: 'cancion' (repite la pista
    actual), 'lista' (repite la playlist/album/contexto) o 'no' (apagado)."""
    modo = (modo or "").strip().lower()
    plan = ActionPlan(action="repetir_spotify", params={"modo": modo},
                      risk=RiskLevel.EXECUTE, reason=f"Repetir: {modo}")
    if modo not in _REPEAT_MODOS:
        plan.status = ActionStatus.ERROR
        plan.result = "Diga si quiere repetir la canción, la lista, o desactivarlo, señor."
        return plan
    sp = _cliente_o_error(plan)
    if sp is None:
        return plan
    try:
        device_id = _dispositivo_control_o_error(sp, plan)
        if device_id is None:
            return plan
        sp.repeat(_REPEAT_MODOS[modo], device_id=device_id)
        objetivo = _REPEAT_MODOS[modo]
        if _confirmar_estado(sp, lambda s: s.get("repeat_state") == objetivo):
            mensajes = {"cancion": "Repitiendo esta canción, señor.",
                        "lista": "Repitiendo la lista, señor.",
                        "no": "Repetición desactivada, señor."}
            plan.result = mensajes[modo]
            plan.status = ActionStatus.EXECUTED
        else:
            plan.status = ActionStatus.ERROR
            plan.result = ("Spotify aceptó la orden pero la repetición no "
                           "cambio, señor. Inténtelo de nuevo.")
    except Exception as e:
        _manejar_error_spotify(e, plan, msg_generic="No pude cambiar la repetición en Spotify")
    return plan


def now_playing() -> ActionPlan:
    """Que esta sonando ahora mismo en Spotify (solo lectura)."""
    plan = ActionPlan(action="que_suena_spotify", risk=RiskLevel.READ,
                      reason="Consultar que suena en Spotify")
    sp = _cliente_o_error(plan)
    if sp is None:
        return plan
    try:
        actual = sp.current_playback()
        item = (actual or {}).get("item")
        if not item:
            plan.result = "No hay nada sonando en Spotify, señor."
            plan.status = ActionStatus.EXECUTED
            return plan
        nombre = item.get("name", "?")
        artistas = ", ".join(a["name"] for a in item.get("artists", []))
        dispositivo = (actual.get("device") or {}).get("name", "un dispositivo")
        estado = "sonando" if actual.get("is_playing") else "en pausa"
        base = f"'{nombre}' de {artistas}" if artistas else f"'{nombre}'"
        plan.result = f"{base} esta {estado} en {dispositivo}, señor."
        plan.status = ActionStatus.EXECUTED
    except Exception as e:
        _manejar_error_spotify(e, plan, msg_generic="No pude consultar que suena en Spotify")
    return plan


def add_to_queue(query: str) -> ActionPlan:
    """Agrega una cancion a la cola de Spotify sin interrumpir lo que suena."""
    query = (query or "").strip()
    plan = ActionPlan(action="agregar_a_cola_spotify", params={"cancion": query},
                      risk=RiskLevel.EXECUTE, reason="Agregar a la cola de Spotify")
    if not query:
        plan.status = ActionStatus.ERROR
        plan.result = "¿Qué canción agrego a la cola, señor?"
        return plan
    sp = _cliente_o_error(plan)
    if sp is None:
        return plan
    try:
        track = _buscar_track(sp, query)
        if track is None:
            plan.status = ActionStatus.ERROR
            plan.result = f"No encontré '{query}' en Spotify, señor."
            return plan
        device_id = _dispositivo_control_o_error(sp, plan)
        if device_id is None:
            return plan
        sp.add_to_queue(track["uri"], device_id=device_id)
        artistas = ", ".join(a["name"] for a in track.get("artists", []))
        nombre = track.get("name", query)
        plan.result = (f"Agregue '{nombre}' de {artistas} a la cola, señor."
                       if artistas else f"Agregue '{nombre}' a la cola, señor.")
        plan.status = ActionStatus.EXECUTED
    except Exception as e:
        _manejar_error_spotify(e, plan,
                               msg_generic="No pude agregar la canción a la cola de Spotify")
    return plan


# ==========================================================================
# Paquete 2 -- Playlists y descubrimiento
# ==========================================================================

def _resolver_playlist(sp, nombre: str) -> dict | list[dict] | None:
    """(playlist) si hay una coincidencia clara por nombre parcial entre las
    playlists del usuario (hasta las primeras 50); la lista de candidatas si
    hay varias; None si ninguna. Mismo patron que _resolver_dispositivo."""
    low = (nombre or "").strip().lower()
    if not low:
        return None
    playlists = sp.current_user_playlists(limit=50).get("items", [])
    cand = [p for p in playlists if low in (p.get("name") or "").lower()]
    if len(cand) == 1:
        return cand[0]
    return cand or None


def play_playlist(name: str) -> ActionPlan:
    """Reproduce una playlist propia del usuario por nombre parcial."""
    name = (name or "").strip()
    plan = ActionPlan(action="reproducir_playlist_spotify", params={"name": name},
                      risk=RiskLevel.EXECUTE, reason="Reproducir playlist en Spotify")
    if not name:
        plan.status = ActionStatus.ERROR
        plan.result = "¿Qué playlist quiere escuchar, señor?"
        return plan
    sp = _cliente_o_error(plan)
    if sp is None:
        return plan
    try:
        r = _resolver_playlist(sp, name)
        if r is None:
            plan.status = ActionStatus.BLOCKED
            plan.result = f"No encuentro ninguna playlist suya que case con '{name}', señor."
            return plan
        if isinstance(r, list):
            plan.status = ActionStatus.BLOCKED
            plan.result = (
                f"Hay varias playlists que casan con '{name}', señor: "
                + ", ".join(p.get("name", "?") for p in r) + ". Dime el nombre exacto.")
            return plan
        device_id = _device_id(sp)
        if device_id is None:
            plan.status = ActionStatus.ERROR
            plan.result = MSG_SIN_DISPOSITIVO
            return plan
        if not _reproducir(sp, device_id, context_uri=r["uri"]):
            plan.status = ActionStatus.ERROR
            plan.result = MSG_NO_SONO
            return plan
        plan.result = f"Reproduciendo la playlist '{r.get('name', name)}', señor."
        plan.status = ActionStatus.EXECUTED
    except Exception as e:
        _manejar_error_spotify(e, plan, msg_generic="No pude reproducir la playlist en Spotify")
    return plan


def play_album(query: str) -> ActionPlan:
    """Busca y reproduce un album completo en Spotify."""
    query = (query or "").strip()
    plan = ActionPlan(action="reproducir_album_spotify", params={"query": query},
                      risk=RiskLevel.EXECUTE, reason="Reproducir álbum en Spotify")
    if not query:
        plan.status = ActionStatus.ERROR
        plan.result = "¿Qué álbum quiere escuchar, señor?"
        return plan
    sp = _cliente_o_error(plan)
    if sp is None:
        return plan
    try:
        items = sp.search(q=query, type="album", limit=5).get("albums", {}).get("items", [])
        if not items:
            plan.status = ActionStatus.ERROR
            plan.result = f"No encontré el álbum '{query}' en Spotify, señor."
            return plan
        exacto = next((a for a in items
                       if a.get("name", "").lower() == query.lower()), None)
        album = exacto or items[0]
        device_id = _device_id(sp)
        if device_id is None:
            plan.status = ActionStatus.ERROR
            plan.result = MSG_SIN_DISPOSITIVO
            return plan
        if not _reproducir(sp, device_id, context_uri=album["uri"]):
            plan.status = ActionStatus.ERROR
            plan.result = MSG_NO_SONO
            return plan
        artistas = ", ".join(a["name"] for a in album.get("artists", []))
        nombre = album.get("name", query)
        plan.result = (f"Reproduciendo el álbum '{nombre}' de {artistas}, señor."
                       if artistas else f"Reproduciendo el álbum '{nombre}', señor.")
        plan.status = ActionStatus.EXECUTED
    except Exception as e:
        _manejar_error_spotify(e, plan, msg_generic="No pude reproducir el álbum en Spotify")
    return plan


def play_radio(query: str) -> ActionPlan:
    """Inicia una 'radio' basada en un artista o cancion. El endpoint oficial
    de recomendaciones (`recommendations`, como `artist-top-tracks`) esta
    restringido por Spotify para apps nuevas sin "extended quota mode" y
    puede fallar: si lo hace, se cae a reproducir el catalogo del artista
    resuelto, o la propia cancion buscada como ultimo recurso -- nunca se
    finge una radio que no se pudo armar."""
    query = (query or "").strip()
    plan = ActionPlan(action="radio_spotify", params={"query": query},
                      risk=RiskLevel.EXECUTE, reason="Iniciar radio en Spotify")
    if not query:
        plan.status = ActionStatus.ERROR
        plan.result = "¿De qué artista o canción hago la radio, señor?"
        return plan
    sp = _cliente_o_error(plan)
    if sp is None:
        return plan
    try:
        device_id = _device_id(sp)
        if device_id is None:
            plan.status = ActionStatus.ERROR
            plan.result = MSG_SIN_DISPOSITIVO
            return plan

        artista = _resolver_artista(sp, query)
        track = None if artista else _buscar_track(sp, query)
        if not artista and track is None:
            plan.status = ActionStatus.ERROR
            plan.result = f"No encontré '{query}' en Spotify, señor."
            return plan

        seed_uris = None
        try:
            if artista:
                rec = sp.recommendations(seed_artists=[artista["id"]], limit=20)
            else:
                rec = sp.recommendations(seed_tracks=[track["id"]], limit=20)
            seed_uris = [t["uri"] for t in rec.get("tracks", [])] or None
        except Exception:
            seed_uris = None

        if seed_uris:
            if not _reproducir(sp, device_id, uris=seed_uris):
                plan.status = ActionStatus.ERROR
                plan.result = MSG_NO_SONO
                return plan
            plan.result = f"Radio de '{query}' iniciada, señor."
            plan.status = ActionStatus.EXECUTED
            return plan

        if artista:
            if not _reproducir(sp, device_id, context_uri=artista["uri"]):
                plan.status = ActionStatus.ERROR
                plan.result = MSG_NO_SONO
                return plan
            plan.result = (
                "Spotify no me dio recomendaciones para esta cuenta, señor. "
                f"Reproduciendo el catálogo de {artista['name']} en su lugar.")
            plan.status = ActionStatus.EXECUTED
            return plan

        if not _reproducir(sp, device_id, uris=[track["uri"]]):
            plan.status = ActionStatus.ERROR
            plan.result = MSG_NO_SONO
            return plan
        nombre = track.get("name", query)
        plan.result = (
            "Spotify no me dio recomendaciones para esta cuenta, señor. "
            f"Reproduciendo '{nombre}' en su lugar.")
        plan.status = ActionStatus.EXECUTED
    except Exception as e:
        _manejar_error_spotify(e, plan, msg_generic="No pude iniciar la radio en Spotify")
    return plan


# ==========================================================================
# Paquete 3 -- Multi-dispositivo
# ==========================================================================

def _resolver_dispositivo(objetivo: str, devices: list[dict]) -> dict | list[dict] | None:
    """(device) si hay una coincidencia clara por nombre parcial; la lista
    de candidatos si hay varias; None si ninguna. Mismo patron que
    tools/bluetooth.py::_resolver."""
    low = (objetivo or "").strip().lower()
    if not low:
        return None
    cand = [d for d in devices if low in (d.get("name") or "").lower()]
    if len(cand) == 1:
        return cand[0]
    return cand or None


def _formatear_dispositivos(devices: list[dict]) -> str:
    if not devices:
        return "no hay ninguno"
    return ", ".join(
        f"{'* ' if d.get('is_active') else ''}{d.get('name', '?')}" for d in devices)


def list_devices() -> ActionPlan:
    """Lista los dispositivos Spotify Connect disponibles (solo lectura)."""
    plan = ActionPlan(action="listar_dispositivos_spotify", risk=RiskLevel.READ,
                      reason="Listar dispositivos Spotify Connect")
    sp = _cliente_o_error(plan)
    if sp is None:
        return plan
    try:
        devices = sp.devices().get("devices", [])
        if not devices:
            plan.result = "No veo ningún dispositivo Spotify Connect disponible, señor."
        else:
            plan.result = f"Dispositivos de Spotify, señor: {_formatear_dispositivos(devices)}."
        plan.status = ActionStatus.EXECUTED
    except Exception as e:
        _manejar_error_spotify(e, plan, msg_generic="No pude listar los dispositivos de Spotify")
    return plan


def transfer_playback(device: str) -> ActionPlan:
    """Cambia la reproduccion de Spotify a otro dispositivo Connect por
    nombre parcial (celular, parlante, este PC...)."""
    device = (device or "").strip()
    plan = ActionPlan(action="cambiar_dispositivo_spotify", params={"device": device},
                      risk=RiskLevel.EXECUTE, reason="Cambiar dispositivo de Spotify")
    if not device:
        plan.status = ActionStatus.ERROR
        plan.result = "¿A qué dispositivo cambio la música, señor?"
        return plan
    sp = _cliente_o_error(plan)
    if sp is None:
        return plan
    try:
        devices = sp.devices().get("devices", [])
        r = _resolver_dispositivo(device, devices)
        if r is None:
            plan.status = ActionStatus.BLOCKED
            plan.result = (
                f"No encuentro ningún dispositivo que case con '{device}', señor. "
                f"Disponibles: {_formatear_dispositivos(devices)}.")
            return plan
        if isinstance(r, list):
            plan.status = ActionStatus.BLOCKED
            plan.result = (
                f"Hay varios dispositivos que casan con '{device}', señor: "
                + ", ".join(d.get("name", "?") for d in r) + ". Dime el nombre exacto.")
            return plan
        sp.transfer_playback(device_id=r["id"], force_play=True)
        destino = r["id"]
        if _confirmar_estado(sp, lambda s: (s.get("device") or {}).get("id") == destino):
            plan.result = f"Música en {r.get('name', device)}, señor."
            plan.status = ActionStatus.EXECUTED
        else:
            plan.status = ActionStatus.ERROR
            plan.result = (f"Spotify aceptó la orden pero la música no se movió a "
                           f"{r.get('name', device)}, señor. Inténtelo de nuevo.")
    except Exception as e:
        _manejar_error_spotify(e, plan, msg_generic="No pude cambiar el dispositivo de Spotify")
    return plan


# ==========================================================================
# Paquete 4 -- Biblioteca personal
# ==========================================================================

def like_current_track() -> ActionPlan:
    """Guarda la cancion que suena ahora en 'Me Gusta' (Liked Songs)."""
    plan = ActionPlan(action="guardar_en_favoritos_spotify", risk=RiskLevel.CREATE,
                      reason="Guardar canción actual en Me Gusta")
    sp = _cliente_o_error(plan)
    if sp is None:
        return plan
    try:
        actual = sp.current_playback()
        item = (actual or {}).get("item")
        if not item:
            plan.status = ActionStatus.ERROR
            plan.result = "No hay ninguna canción sonando en Spotify para guardar, señor."
            return plan
        sp.current_user_saved_tracks_add([item["id"]])
        artistas = ", ".join(a["name"] for a in item.get("artists", []))
        nombre = item.get("name", "?")
        # No usa current_playback (es otra API: biblioteca, no reproduccion),
        # asi que no reusa _confirmar_estado -- mismo principio: no basta
        # con que la llamada no explote, hay que releer el dato real.
        guardada = True
        for _ in range(_VERIFICAR_INTENTOS):
            time.sleep(_VERIFICAR_ESPERA)
            try:
                guardada = bool(sp.current_user_saved_tracks_contains([item["id"]])[0])
            except Exception:  # noqa: BLE001
                guardada = True
                break
            if guardada:
                break
        if guardada:
            plan.result = (f"Guarde '{nombre}' de {artistas} en Me Gusta, señor."
                           if artistas else f"Guarde '{nombre}' en Me Gusta, señor.")
            plan.status = ActionStatus.EXECUTED
        else:
            plan.status = ActionStatus.ERROR
            plan.result = (f"Spotify aceptó la orden pero '{nombre}' no quedó "
                           "guardada en Me Gusta, señor. Inténtelo de nuevo.")
    except Exception as e:
        _manejar_error_spotify(e, plan, msg_generic="No pude guardar la canción en Me Gusta")
    return plan


def recently_played(limite: int = 10) -> ActionPlan:
    """Lista lo reproducido recientemente en Spotify (solo lectura)."""
    limite = 10 if limite is None else int(limite)
    limite = max(1, min(50, limite))
    plan = ActionPlan(action="reproducido_recientemente_spotify", params={"limite": limite},
                      risk=RiskLevel.READ, reason="Consultar reproducido recientemente")
    sp = _cliente_o_error(plan)
    if sp is None:
        return plan
    try:
        items = sp.current_user_recently_played(limit=limite).get("items", [])
        if not items:
            plan.result = "No hay historial reciente en Spotify, señor."
            plan.status = ActionStatus.EXECUTED
            return plan
        vistos: set[str] = set()
        lineas = []
        for it in items:
            track = it.get("track", {})
            nombre = track.get("name", "?")
            artistas = ", ".join(a["name"] for a in track.get("artists", []))
            etiqueta = f"{nombre} - {artistas}" if artistas else nombre
            if etiqueta in vistos:
                continue
            vistos.add(etiqueta)
            lineas.append(etiqueta)
        plan.result = "Reproducido recientemente, señor: " + "; ".join(lineas) + "."
        plan.status = ActionStatus.EXECUTED
    except Exception as e:
        _manejar_error_spotify(e, plan, msg_generic="No pude consultar el historial de Spotify")
    return plan


def resume_last_played() -> ActionPlan:
    """Reanuda lo ultimo reproducido en Spotify. Si queda un contexto activo
    (pausado), lo retoma; si la sesion se perdio del todo, cae al historial
    reciente y reproduce la ultima cancion escuchada."""
    plan = ActionPlan(action="reanudar_ultimo_spotify", risk=RiskLevel.EXECUTE,
                      reason="Reanudar lo último reproducido en Spotify")
    sp = _cliente_o_error(plan)
    if sp is None:
        return plan
    try:
        actual = sp.current_playback()
        if actual and actual.get("item"):
            device_id = _dispositivo_control_o_error(sp, plan)
            if device_id is None:
                return plan
            sp.start_playback(device_id=device_id)
            nombre = actual["item"].get("name", "?")
            plan.result = f"Retomando '{nombre}', señor."
            plan.status = ActionStatus.EXECUTED
            return plan

        recientes = sp.current_user_recently_played(limit=1).get("items", [])
        if not recientes:
            plan.status = ActionStatus.ERROR
            plan.result = "No tengo nada reciente que reanudar en Spotify, señor."
            return plan
        track = recientes[0].get("track", {})
        device_id = _device_id(sp)
        if device_id is None:
            plan.status = ActionStatus.ERROR
            plan.result = MSG_SIN_DISPOSITIVO
            return plan
        if not _reproducir(sp, device_id, uris=[track["uri"]]):
            plan.status = ActionStatus.ERROR
            plan.result = MSG_NO_SONO
            return plan
        nombre = track.get("name", "?")
        artistas = ", ".join(a["name"] for a in track.get("artists", []))
        plan.result = (f"Reanudando '{nombre}' de {artistas}, señor."
                       if artistas else f"Reanudando '{nombre}', señor.")
        plan.status = ActionStatus.EXECUTED
    except Exception as e:
        _manejar_error_spotify(e, plan, msg_generic="No pude reanudar lo último en Spotify")
    return plan
