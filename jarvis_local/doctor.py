"""JARVIS Local - Diagnóstico del entorno (TAREA D1).

    python -m jarvis_local.cli doctor

Comprueba, una por una, las dependencias que JARVIS necesita y dice cuáles
están LISTAS y cuáles FALTAN, con la acción concreta para arreglarlo. No
modifica nada.
"""
from __future__ import annotations

import shutil
import socket

OK = "  [ OK ] "
NO = "  [FALTA] "
WARN = "  [ ~~ ] "


def _linea(estado: str, nombre: str, detalle: str = "") -> tuple[bool, str]:
    ok = estado is OK
    return ok, f"{estado}{nombre}" + (f"  — {detalle}" if detalle else "")


def _check_red() -> tuple[bool, str]:
    try:
        socket.create_connection(("1.1.1.1", 53), timeout=3).close()
        return _linea(OK, "Internet", "hay conexión")
    except OSError:
        return _linea(WARN, "Internet", "sin conexión — clima/wiki/empleo no funcionarán")


def _modelo_soporta_tools(c, modelo: str) -> bool | None:
    """True/False si se puede determinar por /api/show; None si no se sabe."""
    try:
        caps = c.get_model_info(modelo).get("capabilities")
        if isinstance(caps, list):
            return "tools" in caps
    except Exception:  # noqa: BLE001
        pass
    return None


def _check_ollama() -> list[tuple[bool, str]]:
    from jarvis_local.config import get_config
    from jarvis_local.ollama_client.client import OllamaClient

    cfg = get_config()["ollama"]
    c = OllamaClient()
    if not c.is_running():
        return [_linea(NO, "Ollama", f"no responde en {cfg['host']} — arráncalo: `ollama serve`")]

    out = [_linea(OK, "Ollama", cfg["host"])]
    instalados = {m.get("name", "").split(":")[0] for m in c.list_models()}
    agente = cfg.get("agent_model", cfg.get("model", "llama3.2:3b"))
    requeridos = {
        "chat": cfg.get("model", "llama3.2:3b"),
        "agente (routing)": agente,
        "memoria semántica": "bge-m3",
    }
    for rol, modelo in requeridos.items():
        base = modelo.split(":")[0]
        if base in instalados:
            out.append(_linea(OK, f"Modelo {rol}", modelo))
        else:
            out.append(_linea(NO, f"Modelo {rol}", f"falta {modelo} — `ollama pull {modelo}`"))

    # El modelo de routing DEBE soportar tool calling nativo. Si no, el agente
    # no puede elegir herramientas (ver docs/AUDITORIA_2026-09.md §7).
    if agente.split(":")[0] in instalados and _modelo_soporta_tools(c, agente) is False:
        out.append(_linea(NO, "Tool calling",
                          f"{agente} no soporta 'tools' — usa un modelo con "
                          "function calling (llama3.2:3b, qwen2.5:3b)"))
    return out


def _check_claude() -> list[tuple[bool, str]]:
    """Cerebro en la nube (opcional). Hace UNA petición mínima de prueba,
    salvo que el presupuesto local esté agotado (no se gasta más), y
    muestra lo gastado hoy, en el mes y lo que queda."""
    from jarvis_local.config import get_config
    from jarvis_local.ollama_client import claude_usage
    from jarvis_local.ollama_client.claude import ClaudeClient, leer_api_key

    if not (get_config().get("claude") or {}).get("enabled", False):
        return [_linea(WARN, "Claude (API)", "desactivado en config.yaml (claude.enabled)")]
    c = ClaudeClient.desde_config()
    if c is None:
        if leer_api_key():
            return [_linea(WARN, "Claude (API)", "forzado a local con JARVIS_NO_CLAUDE")]
        return [_linea(WARN, "Claude (API)",
                       "sin API key — ponla en secrets.yaml (anthropic.api_key); "
                       "mientras tanto todo va por Ollama")]
    agotado = claude_usage.excedido()
    if agotado:
        vuelve = "el mes que viene" if agotado == "mensual" else "mañana"
        estado = _linea(WARN, "Claude (API)",
                        f"en pausa: presupuesto {agotado} agotado, vuelve {vuelve} "
                        "(no se hizo la petición de prueba)")
    else:
        ok, detalle = c.ping()
        estado = _linea(OK if ok else NO, "Claude (API)", detalle)
    c.close()
    gasto = claude_usage.resumen().removeprefix("Gasto Claude: ")
    return [estado, _linea(WARN if agotado else OK, "Claude (gasto)", gasto)]


def _check_secrets() -> list[tuple[bool, str]]:
    from jarvis_local.config import BASE_DIR, get_secrets

    f = BASE_DIR / "secrets.yaml"
    if not f.exists():
        return [_linea(WARN, "secrets.yaml", "no existe — correo/Wolfram/Calendar/Spotify off "
                       "(copia secrets.example.yaml)")]
    try:
        s = get_secrets()
    except Exception as e:  # noqa: BLE001
        return [_linea(NO, "secrets.yaml", f"no se pudo leer: {e}")]

    out = [_linea(OK, "secrets.yaml", "legible")]
    email = s.get("email", {}) or {}
    out.append(_linea(OK if email.get("address") and email.get("app_password") else WARN,
                      "Correo (SMTP)",
                      "configurado" if email.get("address") else "sin address/app_password"))
    out.append(_linea(OK if (s.get("wolframalpha", {}) or {}).get("app_id") else WARN,
                      "WolframAlpha", "app_id presente" if (s.get("wolframalpha", {}) or {}).get("app_id")
                      else "sin app_id"))
    return out


def _check_google_calendar() -> tuple[bool, str]:
    from jarvis_local.config import BASE_DIR

    cred = BASE_DIR / "credentials.json"
    tok = BASE_DIR / "token.json"
    if not cred.exists():
        return _linea(WARN, "Google Calendar", "sin credentials.json (opcional)")
    if not tok.exists():
        return _linea(WARN, "Google Calendar",
                      "sin autorizar — `python -m jarvis_local.cli --reauth-calendar`")
    try:
        from jarvis_local.tools.gcalendar import ReauthRequired, _get_service
        _get_service()
        return _linea(OK, "Google Calendar", "token válido")
    except ReauthRequired:
        return _linea(NO, "Google Calendar",
                      "token caducado — `python -m jarvis_local.cli --reauth-calendar`")
    except Exception as e:  # noqa: BLE001
        return _linea(WARN, "Google Calendar", f"no verificable: {e}")


def _check_spotify() -> tuple[bool, str]:
    from jarvis_local.config import BASE_DIR
    from jarvis_local.tools import spotify as S

    if not S.has_credentials():
        return _linea(WARN, "Spotify", "sin client_id/secret en secrets.yaml (opcional)")
    cache = BASE_DIR / "data" / ".spotify_cache"
    if not cache.exists() and not cache.with_name(cache.name + ".bak").exists():
        return _linea(WARN, "Spotify",
                      "sin autorizar — `python -m jarvis_local.cli --reauth-spotify`")
    try:
        import spotipy  # noqa: F401
    except ImportError:
        return _linea(WARN, "Spotify", "falta la libreria spotipy")
    # Validacion REAL: `_client()` lee el token, lo refresca si expiro y hasta
    # lo restaura desde la copia de seguridad si el cache falta o se corrompio.
    if S._client() is not None:
        return _linea(OK, "Spotify", "token válido")
    if S._es_error_de_red(S._ultimo_error_token):
        return _linea(WARN, "Spotify", "no verificable sin conexión a internet")
    return _linea(NO, "Spotify",
                  "token caducado — `python -m jarvis_local.cli --reauth-spotify`")


def _check_microfono() -> tuple[bool, str]:
    try:
        import sounddevice as sd
        entradas = [d for d in sd.query_devices() if d.get("max_input_channels", 0) > 0]
        if entradas:
            return _linea(OK, "Micrófono", f"{len(entradas)} dispositivo(s) de entrada")
        return _linea(WARN, "Micrófono", "sin dispositivos de entrada — la voz no captará")
    except Exception as e:  # noqa: BLE001
        return _linea(WARN, "Micrófono", f"no verificable: {e}")


def _check_voz_salida() -> list[tuple[bool, str]]:
    """Las dos capas de voz. Antes no se comprobaba ninguna, asi que la
    unica forma de enterarse de que Jarvis se habia quedado mudo era
    hablarle y no oir nada (paso el 2026-11-23 con el 403 de Microsoft a
    edge-tts 7.2.8). Aqui se ve antes de usarlo."""
    try:
        from jarvis_local.voice import tts
    except Exception as e:  # noqa: BLE001
        return [_linea(NO, "Voz (salida)", f"no se pudo cargar el módulo: {e}")]

    out: list[tuple[bool, str]] = []

    # Capa 1: edge-tts. Se comprueba la VERSION, no solo que importe: el
    # fallo real fue una version instalada que Microsoft empezo a rechazar.
    _MIN_EDGE = (7, 3, 1)
    try:
        import edge_tts
        v = getattr(edge_tts, "__version__", "0")
        partes = tuple(int(p) for p in v.split(".")[:3])
        if partes >= _MIN_EDGE:
            out.append(_linea(OK, "Voz principal", f"edge-tts {v} ({tts._EDGE_VOICE})"))
        else:
            out.append(_linea(
                WARN, "Voz principal",
                f"edge-tts {v} es anterior a "
                f"{'.'.join(map(str, _MIN_EDGE))}: Microsoft responde 403 a esas "
                "versiones — `pip install -U edge-tts`",
            ))
    except Exception as e:  # noqa: BLE001
        out.append(_linea(WARN, "Voz principal", f"edge-tts no utilizable: {e}"))

    # Capa 2: la red de seguridad. Si falta, un fallo de la capa 1 vuelve a
    # significar silencio total -- por eso es WARN y no informativo.
    if tts.is_piper_available():
        out.append(_linea(OK, "Voz de respaldo (local)", tts._PIPER_VOICE))
    else:
        out.append(_linea(
            WARN, "Voz de respaldo (local)",
            f"sin instalar — si la voz principal falla, Jarvis se queda mudo. "
            f"Instálala: `{tts.piper_download_hint()}`",
        ))
    return out


def _check_navegador() -> tuple[bool, str]:
    for exe in ("google-chrome", "chromium", "chromium-browser", "chrome"):
        if shutil.which(exe):
            return _linea(OK, "Navegador (Selenium)", exe)
    return _linea(WARN, "Navegador (Selenium)", "no se encontró Chrome/Chromium en PATH")


def diagnosticar() -> tuple[bool, str]:
    """Corre todos los chequeos. Devuelve (todo_ok, informe_texto)."""
    grupos: list[list[tuple[bool, str]]] = [
        [_check_red()],
        _check_ollama(),
        _check_claude(),
        _check_secrets(),
        [_check_google_calendar()],
        [_check_spotify()],
        [_check_microfono()],
        _check_voz_salida(),
        [_check_navegador()],
    ]
    lineas = ["JARVIS · diagnóstico del entorno", "=" * 34]
    criticos_ok = True
    for grupo in grupos:
        for _ok, texto in grupo:
            lineas.append(texto)
            if texto.startswith(NO):
                criticos_ok = False
    lineas.append("")
    lineas.append("Todo lo esencial está listo." if criticos_ok
                  else "Hay elementos en FALTA (arriba). Lo marcado con ~~ es opcional.")
    return criticos_ok, "\n".join(lineas)


def main() -> int:
    ok, informe = diagnosticar()
    print(informe)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
