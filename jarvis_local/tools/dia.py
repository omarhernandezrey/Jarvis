"""
JARVIS Local - "Preparame el dia" (herramienta compuesta)

Junta cuatro fuentes de SOLO LECTURA -- agenda de hoy (Google Calendar), clima,
recordatorios del dia y correos sin leer (Gmail) -- las resume y propone un
plan con bloques horarios.

Reglas:
  - Cada fuente es independiente: si una falla (sin red, sin autorizar), las
    demas salen igual y la que fallo dice por que, con su error accionable.
  - Esta herramienta NO ejecuta nada. Lo que sugiere (crear recordatorios)
    queda en `acciones_propuestas`; cada accion pasa despues por su propia
    herramienta y por la politica de seguridad (`safety/policy.py`): las
    irreversibles siempre piden /confirmar.
  - El payload serializable para la tarjeta de plan de la tablet sale de
    `construir_tarjeta()`; el de la ultima ejecucion, de `ultima_tarjeta()`.
"""
from __future__ import annotations

import contextlib
import copy
import threading
from collections.abc import Callable
from datetime import datetime, time, timedelta

from jarvis_local.safety.no_confiable import marcar_no_confiable, neutralizar
from jarvis_local.safety.policy import ActionPlan, ActionStatus, RiskLevel

_DIAS = ["lunes", "martes", "miercoles", "jueves", "viernes", "sabado", "domingo"]
_MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio",
          "agosto", "septiembre", "octubre", "noviembre", "diciembre"]

INICIO_JORNADA = time(8, 0)
FIN_JORNADA = time(20, 0)
ALMUERZO = (time(13, 0), time(14, 0))
MIN_BLOQUE = timedelta(minutes=30)
MAX_ENFOQUE = timedelta(minutes=90)
PAUSA = timedelta(minutes=15)
BLOQUE_CORREO = timedelta(minutes=30)
MAX_CORREOS = 5

_lock = threading.Lock()
_ultima: dict | None = None
# La tablet del robot (Fase 8) recibe aquí [{hora, texto, hecho}] para pintar el plan del día.
_tarjeta_hook: Callable[[list[dict]], None] | None = None


class FuenteNoDisponible(RuntimeError):
    """Una fuente no se pudo consultar; `str(e)` es el motivo para el usuario."""


def _ahora() -> datetime:
    """Reloj del modulo (los tests lo sustituyen)."""
    return datetime.now().astimezone()


# ── fuentes (cada una se puede sustituir por un doble en los tests) ─────────

def _local(dt: datetime, ahora: datetime) -> datetime:
    """Lleva `dt` a la zona de `ahora` (o lo deja naive si `ahora` lo es)."""
    if ahora.tzinfo is None:
        return dt.astimezone().replace(tzinfo=None) if dt.tzinfo else dt
    return dt.astimezone(ahora.tzinfo) if dt.tzinfo else dt.replace(tzinfo=ahora.tzinfo)


def eventos_de_hoy(ahora: datetime) -> list[dict]:
    """Eventos de Calendar desde `ahora` hasta el final del dia:
    [{titulo, inicio, fin, todo_el_dia}] con `inicio`/`fin` datetime o None."""
    from jarvis_local.tools import gcalendar
    try:
        import googleapiclient  # noqa: F401
    except ImportError as e:
        raise FuenteNoDisponible(gcalendar.SETUP_MSG) from e
    if not gcalendar.CREDENTIALS_FILE.exists():
        raise FuenteNoDisponible(
            "Google Calendar no esta configurado. Autoricelo con: "
            "python -m jarvis_local.cli --reauth-calendar\n" + gcalendar.SETUP_MSG)
    try:
        servicio = gcalendar._get_service()
    except gcalendar.ReauthRequired as e:
        raise FuenteNoDisponible(gcalendar.REAUTH_MSG) from e
    consciente = ahora if ahora.tzinfo else ahora.astimezone()
    fin_dia = consciente.replace(hour=23, minute=59, second=59, microsecond=0)
    try:
        items = servicio.events().list(
            calendarId="primary", timeMin=consciente.isoformat(),
            timeMax=fin_dia.isoformat(), maxResults=20, singleEvents=True,
            orderBy="startTime").execute().get("items", [])
    except Exception as e:
        raise FuenteNoDisponible(f"No pude consultar el calendario: {e}") from e
    eventos = []
    for ev in items:
        titulo = str(ev.get("summary") or "(sin titulo)")
        inicio_txt = (ev.get("start") or {}).get("dateTime")
        fin_txt = (ev.get("end") or {}).get("dateTime")
        if not inicio_txt:
            eventos.append({"titulo": titulo, "inicio": None, "fin": None,
                            "todo_el_dia": True})
            continue
        try:
            inicio = _local(datetime.fromisoformat(inicio_txt), ahora)
            fin = _local(datetime.fromisoformat(fin_txt), ahora) if fin_txt else None
        except ValueError:
            continue
        eventos.append({"titulo": titulo, "inicio": inicio, "fin": fin,
                        "todo_el_dia": False})
    return eventos


def clima_actual() -> str:
    from jarvis_local.tools.briefing import _seccion_clima
    texto = _seccion_clima()
    if not texto:
        raise FuenteNoDisponible("No pude consultar el clima (sin red o sin ubicacion).")
    return texto.strip()


def recordatorios_de_hoy(ahora: datetime) -> list[dict]:
    """Recordatorios pendientes con fecha de hoy: [{texto, hora: datetime}]."""
    from jarvis_local.tools import reminders
    try:
        items = reminders._load_store()
    except Exception as e:
        raise FuenteNoDisponible(f"No pude leer los recordatorios: {e}") from e
    hoy = []
    for item in items:
        try:
            cuando = _local(datetime.fromisoformat(str(item["when"])), ahora)
        except (KeyError, ValueError):
            continue
        if cuando.date() == ahora.date() and cuando >= ahora:
            hoy.append({"texto": str(item.get("text", "")), "hora": cuando})
    return sorted(hoy, key=lambda r: r["hora"])


def correos_sin_leer() -> list[dict]:
    from jarvis_local.tools import gmail
    try:
        return gmail.leer_correos(MAX_CORREOS, solo_no_leidos=True)
    except gmail.GmailNoAutorizado as e:
        raise FuenteNoDisponible(str(e)) from e
    except Exception as e:
        raise FuenteNoDisponible(f"No pude consultar Gmail: {e}") from e


# ── plan de bloques (funcion pura) ──────────────────────────────────────────

def _redondear(dt: datetime, minutos: int = 15) -> datetime:
    base = dt.replace(second=0, microsecond=0)
    resto = base.minute % minutos
    if resto or dt.second or dt.microsecond:
        base += timedelta(minutes=minutos - resto)
    return base


def _hm(dt: datetime) -> str:
    return dt.strftime("%H:%M")


def _bloque(inicio: datetime, fin: datetime, titulo: str, tipo: str) -> dict:
    return {"inicio": _hm(inicio), "fin": _hm(fin), "titulo": titulo, "tipo": tipo}


def proponer_bloques(ahora: datetime, eventos: list[dict],
                     recordatorios: list[dict], n_correos: int) -> list[dict]:
    """Bloques horarios para lo que queda de jornada, en orden.

    Los eventos con hora y el almuerzo son fijos; los huecos se reparten en
    una revision de correo (si hay sin leer) y bloques de trabajo enfocado de
    hasta 90 min con pausas. Los recordatorios se anotan a su hora."""
    dia = ahora.date()

    def _a(h: time) -> datetime:
        return datetime.combine(dia, h, tzinfo=ahora.tzinfo)

    inicio = max(_redondear(ahora), _a(INICIO_JORNADA))
    fin = _a(FIN_JORNADA)

    fijos: list[tuple[datetime, datetime, str, str]] = []
    for ev in eventos:
        if ev.get("todo_el_dia") or not ev.get("inicio"):
            continue
        ev_ini = _local(ev["inicio"], ahora)
        ev_fin = (_local(ev["fin"], ahora) if ev.get("fin")
                  else ev_ini + timedelta(hours=1))
        if ev_fin <= inicio or ev_ini >= fin or ev_fin <= ev_ini:
            continue
        fijos.append((max(ev_ini, inicio), min(ev_fin, fin),
                      str(ev.get("titulo", "")), "evento"))
    alm_ini, alm_fin = max(_a(ALMUERZO[0]), inicio), min(_a(ALMUERZO[1]), fin)
    if alm_fin - alm_ini >= MIN_BLOQUE and not any(
            f_ini < alm_fin and f_fin > alm_ini for f_ini, f_fin, _, _ in fijos):
        fijos.append((alm_ini, alm_fin, "Almuerzo", "pausa"))
    fijos.sort(key=lambda f: f[0])

    bloques: list[tuple[datetime, dict]] = []
    correo_pendiente = n_correos > 0

    def _llenar(desde: datetime, hasta: datetime) -> None:
        nonlocal correo_pendiente
        cursor = desde
        if correo_pendiente and hasta - cursor >= BLOQUE_CORREO:
            titulo = (f"Revisar correo ({n_correos} sin leer)" if n_correos > 1
                      else "Revisar correo (1 sin leer)")
            bloques.append((cursor, _bloque(cursor, cursor + BLOQUE_CORREO,
                                            titulo, "correo")))
            cursor += BLOQUE_CORREO
            correo_pendiente = False
        while hasta - cursor >= MIN_BLOQUE:
            tramo = min(MAX_ENFOQUE, hasta - cursor)
            bloques.append((cursor, _bloque(cursor, cursor + tramo,
                                            "Trabajo enfocado", "enfoque")))
            cursor += tramo
            if hasta - cursor >= PAUSA + MIN_BLOQUE:
                bloques.append((cursor, _bloque(cursor, cursor + PAUSA,
                                                "Pausa", "pausa")))
                cursor += PAUSA

    cursor = inicio
    for f_ini, f_fin, titulo, tipo in fijos:
        if f_ini > cursor:
            _llenar(cursor, f_ini)
        bloques.append((f_ini, _bloque(f_ini, f_fin, titulo, tipo)))
        cursor = max(cursor, f_fin)
    if fin > cursor:
        _llenar(cursor, fin)

    for rec in recordatorios:
        hora = rec.get("hora")
        if not isinstance(hora, datetime):
            continue
        hora = _local(hora, ahora)
        if hora.date() == dia and hora >= ahora:
            bloques.append((hora, _bloque(hora, hora, str(rec.get("texto", "")),
                                          "recordatorio")))
    bloques.sort(key=lambda b: b[0])
    return [b for _, b in bloques]


# ── acciones propuestas (nunca se ejecutan aqui) ────────────────────────────

def requiere_confirmacion(herramienta: str) -> bool:
    """Lo decide el catalogo (riesgo DELETE/CRITICAL o `needs_confirmation`).
    Una herramienta desconocida se trata como peligrosa."""
    from jarvis_local.tools import catalog
    contrato = catalog.by_name(herramienta)
    if contrato is None:
        return True
    return bool(contrato.needs_confirmation
                or contrato.risk.value >= RiskLevel.DELETE.value)


def _riesgo(herramienta: str) -> str:
    from jarvis_local.tools import catalog
    contrato = catalog.by_name(herramienta)
    return contrato.risk.name if contrato is not None else RiskLevel.CRITICAL.name


def _acciones(bloques: list[dict]) -> list[dict]:
    """Un recordatorio por bloque de correo o de enfoque (maximo 3)."""
    acciones = []
    for b in bloques:
        if b["tipo"] not in ("correo", "enfoque"):
            continue
        acciones.append({
            "herramienta": "crear_recordatorio",
            "argumentos": {"texto": b["titulo"], "hora": b["inicio"]},
            "descripcion": f"Recordatorio a las {b['inicio']}: {b['titulo']}",
            "riesgo": _riesgo("crear_recordatorio"),
            "requiere_confirmacion": requiere_confirmacion("crear_recordatorio"),
        })
        if len(acciones) == 3:
            break
    return acciones


# ── herramienta ─────────────────────────────────────────────────────────────

def _seccion(fuente, *args) -> dict:
    try:
        return {"ok": True, "datos": fuente(*args), "error": ""}
    except FuenteNoDisponible as e:
        return {"ok": False, "datos": None, "error": str(e)}
    except Exception as e:  # una fuente rota no tumba el plan del dia
        return {"ok": False, "datos": None, "error": f"Fallo inesperado: {e}"}


def _breve(error: str) -> str:
    """Primera linea del error (la accionable); el detalle queda en la tarjeta."""
    lineas = [ln.strip() for ln in str(error).strip().splitlines() if ln.strip()]
    if not lineas:
        return ""
    if lineas[0].endswith(":") and len(lineas) > 1:   # "...autorice con:" + comando
        return f"{lineas[0]} {lineas[1]}"
    return lineas[0]


def _texto(tarjeta: dict) -> str:
    sec = tarjeta["secciones"]
    lineas = [f"Plan para hoy, {tarjeta['fecha_texto']}, senor."]

    clima = sec["clima"]
    lineas.append(f"Clima: {clima['texto']}" if clima["ok"]
                  else f"Clima: no disponible. {_breve(clima['error'])}")

    ag = sec["eventos"]
    if not ag["ok"]:
        lineas.append(f"Agenda: no disponible. {_breve(ag['error'])}")
    elif not ag["items"]:
        lineas.append("Agenda: sin eventos para lo que queda del dia.")
    else:
        lineas.append(f"Agenda ({len(ag['items'])}):")
        lineas += [f"  - {e['inicio'] or 'todo el dia'}: {e['titulo']}"
                   for e in ag["items"]]

    rec = sec["recordatorios"]
    if not rec["ok"]:
        lineas.append(f"Recordatorios: no disponibles. {_breve(rec['error'])}")
    elif not rec["items"]:
        lineas.append("Recordatorios: ninguno para hoy.")
    else:
        lineas.append(f"Recordatorios ({len(rec['items'])}):")
        lineas += [f"  - {r['hora']}: {r['texto']}" for r in rec["items"]]

    co = sec["correos"]
    if not co["ok"]:
        lineas.append(f"Correo: no disponible. {_breve(co['error'])}")
    elif not co["items"]:
        lineas.append("Correo: nada sin leer.")
    else:
        lineas.append(f"Correo sin leer ({len(co['items'])}):")
        lineas += marcar_no_confiable(
            [f"  - {neutralizar(c['de'])}: {neutralizar(c['asunto'])}" for c in co["items"]])

    if tarjeta["bloques"]:
        lineas.append("Bloques propuestos:")
        lineas += [f"  {b['inicio']}-{b['fin']} {b['titulo']}"
                   if b["inicio"] != b["fin"] else f"  {b['inicio']} {b['titulo']}"
                   for b in tarjeta["bloques"]]
    else:
        lineas.append("La jornada de hoy ya termino: no propongo bloques.")

    if tarjeta["acciones_propuestas"]:
        lineas.append("No he ejecutado nada. Si quiere, creo recordatorios para "
                      "estos bloques; cualquier accion irreversible (enviar "
                      "correo, borrar, apagar) se la pedire confirmar antes.")
    return "\n".join(lineas)


def construir_tarjeta(ahora: datetime | None = None) -> dict:
    """Payload serializable (JSON) del plan del dia. No ejecuta acciones."""
    ahora = ahora or _ahora()
    eventos = _seccion(eventos_de_hoy, ahora)
    clima = _seccion(clima_actual)
    recordatorios = _seccion(recordatorios_de_hoy, ahora)
    correos = _seccion(correos_sin_leer)

    bloques = proponer_bloques(
        ahora, eventos["datos"] or [], recordatorios["datos"] or [],
        len(correos["datos"] or []))
    tarjeta = {
        "tipo": "plan_dia",
        "fecha": ahora.date().isoformat(),
        "fecha_texto": (f"{_DIAS[ahora.weekday()]} {ahora.day} de "
                        f"{_MESES[ahora.month - 1]}"),
        "generado": ahora.isoformat(timespec="seconds"),
        "secciones": {
            "eventos": {"ok": eventos["ok"], "error": eventos["error"], "items": [
                {"titulo": e["titulo"],
                 "inicio": _hm(e["inicio"]) if e.get("inicio") else "",
                 "fin": _hm(e["fin"]) if e.get("fin") else "",
                 "todo_el_dia": bool(e.get("todo_el_dia"))}
                for e in eventos["datos"] or []]},
            "clima": {"ok": clima["ok"], "error": clima["error"],
                      "texto": clima["datos"] or ""},
            "recordatorios": {"ok": recordatorios["ok"],
                              "error": recordatorios["error"], "items": [
                {"texto": r["texto"], "hora": _hm(r["hora"])}
                for r in recordatorios["datos"] or []]},
            "correos": {"ok": correos["ok"], "error": correos["error"], "items": [
                {"de": str(c.get("de", "")), "asunto": str(c.get("asunto", "")),
                 "fecha": str(c.get("fecha", ""))}
                for c in correos["datos"] or []]},
        },
        "bloques": bloques,
        "acciones_propuestas": _acciones(bloques),
    }
    tarjeta["resumen"] = _texto(tarjeta)
    return tarjeta


def ultima_tarjeta() -> dict | None:
    """Copia de la ultima tarjeta generada (para la tablet), o None."""
    with _lock:
        return copy.deepcopy(_ultima)


def preparar_dia(ahora: datetime | None = None) -> ActionPlan:
    """Herramienta `preparame_el_dia`: resume el dia y propone bloques."""
    global _ultima
    plan = ActionPlan(action="preparame_el_dia", risk=RiskLevel.READ,
                      reason="Resumen y plan del dia (solo lectura)")
    try:
        tarjeta = construir_tarjeta(ahora)
    except Exception as e:
        plan.status = ActionStatus.ERROR
        plan.error = str(e)
        plan.result = f"No pude preparar el dia: {e}"
        return plan
    with _lock:
        _ultima = copy.deepcopy(tarjeta)
    # La tarjeta NO va en plan.params: la auditoria guarda los parametros y
    # no debe quedarse con remitentes y asuntos de correo.
    plan.result = tarjeta["resumen"]
    if _tarjeta_hook is not None:
        pasos = [{"hora": b["inicio"], "texto": b["titulo"], "hecho": False}
                 for b in tarjeta["bloques"]]
        if pasos:
            with contextlib.suppress(Exception):  # la vista nunca tumba la herramienta
                _tarjeta_hook(pasos)
    plan.status = ActionStatus.EXECUTED
    return plan
