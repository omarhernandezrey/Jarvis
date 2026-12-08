"""
JARVIS Local - Gmail (solo lectura)

`correos_recientes`: remitente, asunto y fecha de los ultimos correos de la
bandeja de entrada. Scope `gmail.readonly`: este modulo NO envia, borra ni
marca nada. No se lee el cuerpo de los mensajes.

Sin autorizar devuelve un error accionable; la autorizacion (una vez, en el
navegador) se hace con `python -m jarvis_local.tools.gauth`.
"""
from __future__ import annotations

import contextlib
from collections.abc import Callable
from email.utils import parseaddr, parsedate_to_datetime

from jarvis_local.safety.no_confiable import marcar_no_confiable, neutralizar
from jarvis_local.safety.policy import ActionPlan, ActionStatus, RiskLevel
from jarvis_local.tools import gauth, gcalendar

LIMITE_MAXIMO = 20
_MAX_TEXTO = 120     # asunto/remitente recortados: es texto ajeno, no fiable


class GmailNoAutorizado(RuntimeError):
    """Falta algo que solo el usuario puede resolver (librerias, cliente
    OAuth o permiso). `str(e)` es el mensaje accionable completo."""


def _no_autorizado(detalle: str = "") -> GmailNoAutorizado:
    mensaje = gauth.MSG_AUTORIZA_GMAIL
    return GmailNoAutorizado(f"{mensaje}\n{detalle}" if detalle else mensaje)


def _limpio(texto: str) -> str:
    plano = " ".join(str(texto or "").split())
    return plano if len(plano) <= _MAX_TEXTO else plano[:_MAX_TEXTO - 1] + "…"


def _servicio():
    """Servicio de Gmail sin interaccion, o `GmailNoAutorizado`."""
    if not gcalendar.CREDENTIALS_FILE.exists():
        raise _no_autorizado(gauth.MSG_FALTA_CLIENTE)
    if not gauth.GMAIL_TOKEN_FILE.exists():
        raise _no_autorizado()
    try:
        from googleapiclient.discovery import build
    except ImportError as e:
        raise _no_autorizado(gauth.MSG_FALTAN_LIBRERIAS) from e
    try:
        creds = gauth.cargar_credenciales(gauth.GMAIL_TOKEN_FILE, gauth.GMAIL_SCOPES)
    except gcalendar.ReauthRequired as e:
        raise _no_autorizado("El permiso caduco o fue revocado.") from e
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


def _fecha(valor: str) -> str:
    try:
        return parsedate_to_datetime(valor).astimezone().strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        return ""


def _es_rechazo_de_permiso(error: Exception) -> bool:
    """401/403 de la API: token sin el scope de Gmail o API sin activar."""
    estado = getattr(getattr(error, "resp", None), "status", None)
    return str(estado) in ("401", "403")


def leer_correos(limite: int = 5, solo_no_leidos: bool = False) -> list[dict]:
    """Correos de la bandeja de entrada, del mas reciente al mas antiguo:
    [{id, de, asunto, fecha, no_leido}]. Lanza `GmailNoAutorizado` si falta
    el permiso; cualquier otro fallo (red, API) sube tal cual."""
    try:
        limite = int(limite)
    except (TypeError, ValueError):
        limite = 5
    limite = max(1, min(limite, LIMITE_MAXIMO))
    servicio = _servicio()
    etiquetas = ["INBOX", "UNREAD"] if solo_no_leidos else ["INBOX"]
    try:
        mensajes = servicio.users().messages()
        ids = mensajes.list(userId="me", labelIds=etiquetas,
                            maxResults=limite).execute().get("messages", [])
        correos = []
        for ref in ids:
            msg = mensajes.get(userId="me", id=ref["id"], format="metadata",
                               metadataHeaders=["From", "Subject", "Date"]).execute()
            cab = {str(h.get("name", "")).lower(): h.get("value", "")
                   for h in (msg.get("payload") or {}).get("headers", [])}
            nombre, direccion = parseaddr(cab.get("from", ""))
            correos.append({
                "id": str(ref["id"]),
                "de": _limpio(nombre or direccion or "(desconocido)"),
                "asunto": _limpio(cab.get("subject", "") or "(sin asunto)"),
                "fecha": _fecha(cab.get("date", "")),
                "no_leido": "UNREAD" in (msg.get("labelIds") or []),
            })
        return correos
    except Exception as e:
        if _es_rechazo_de_permiso(e):
            raise _no_autorizado(
                "Google rechazo el acceso (permiso insuficiente o API de Gmail "
                "sin activar en el proyecto).") from e
        raise


# La tablet del robot (Fase 8) recibe aquí [(remitente, asunto)] para pintar su tarjeta.
_tarjeta_hook: Callable[[list[tuple[str, str]]], None] | None = None


def correos_recientes(limite: int = 5, solo_no_leidos: bool = False) -> ActionPlan:
    plan = ActionPlan(action="correos_recientes",
                      params={"limite": limite, "solo_no_leidos": bool(solo_no_leidos)},
                      risk=RiskLevel.READ,
                      reason="Consultar correos recientes de Gmail (solo lectura)")
    try:
        correos = leer_correos(limite, solo_no_leidos)
    except GmailNoAutorizado as e:
        plan.status = ActionStatus.ERROR
        plan.error = "Gmail sin autorizar"
        plan.result = str(e)
        return plan
    except Exception as e:
        plan.status = ActionStatus.ERROR
        plan.error = str(e)
        plan.result = f"No pude consultar Gmail: {e}"
        return plan
    if not correos:
        plan.result = ("No tiene correos sin leer, señor." if solo_no_leidos
                       else "Su bandeja de entrada está vacía, señor.")
    else:
        titulo = ("Sus correos sin leer, señor:" if solo_no_leidos
                  else "Sus correos recientes, señor:")
        lineas = [f"  - {neutralizar(c['de'])}: {neutralizar(c['asunto'])}"
                  + (" (sin leer)" if c["no_leido"] and not solo_no_leidos else "")
                  for c in correos]
        # Remitente y asunto los escribe un tercero: bloque delimitado como DATOS.
        plan.result = titulo + "\n" + "\n".join(marcar_no_confiable(lineas))
    if correos and _tarjeta_hook is not None:
        with contextlib.suppress(Exception):  # la vista nunca tumba la herramienta
            _tarjeta_hook([(c["de"], c["asunto"]) for c in correos])
    plan.status = ActionStatus.EXECUTED
    return plan
