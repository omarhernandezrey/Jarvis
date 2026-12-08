"""Observador de actividad de herramientas, en proceso y thread-safe.

Los dos puntos donde de verdad se ejecuta una herramienta (`agent.registry.execute` y
`jarvis._execute_tool_write` / `_execute_tool_read`) avisan aquí: `inicio` justo antes de
ejecutar y `fin` al terminar (siempre, también si lanza). La interfaz (el robot) se
suscribe y muestra el trabajo EN TIEMPO REAL. Un oyente roto nunca rompe la herramienta.
"""
from __future__ import annotations

import contextlib
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class EventoActividad:
    tipo: Literal["inicio", "fin"]
    herramienta: str
    ok: bool | None = None            # solo en `fin`
    verificado: bool | None = None    # desenlace de VERIFY (None: no se pudo comprobar)
    comprobado: bool = False          # el plan traía bloque VERIFY (separa "no pudo" de "no hubo")
    vision: bool = False              # la herramienta mira la pantalla (el robot observa, no «trabaja»)


Oyente = Callable[[EventoActividad], None]

_candado = threading.Lock()
_oyentes: list[Oyente] = []


def suscribir(fn: Oyente) -> Callable[[], None]:
    """Registra un oyente; devuelve la función que lo da de baja (idempotente)."""
    with _candado:
        _oyentes.append(fn)

    def _baja() -> None:
        with _candado, contextlib.suppress(ValueError):
            _oyentes.remove(fn)

    return _baja


def _emitir(evento: EventoActividad) -> None:
    with _candado:
        copia = list(_oyentes)
    for fn in copia:
        try:
            fn(evento)
        except Exception:  # un oyente roto no rompe la herramienta
            log.exception("Oyente de actividad falló (%s %s)", evento.tipo, evento.herramienta)


def es_vision(herramienta: str) -> bool:
    """¿La herramienta captura la pantalla y la envía a Claude? Lo declara su contrato
    (`ToolContract.ve_pantalla`), por nombre canónico, alias o intent del parser."""
    try:
        from jarvis_local.tools.catalog import by_name
        contrato = by_name(herramienta)
    except Exception:  # el tipo es cosmético: nunca rompe la herramienta
        return False
    return bool(contrato is not None and contrato.ve_pantalla)


def inicio(herramienta: str) -> None:
    _emitir(EventoActividad("inicio", herramienta, vision=es_vision(herramienta)))


def fin(herramienta: str, ok: bool, verificado: bool | None = None,
        comprobado: bool = False) -> None:
    _emitir(EventoActividad("fin", herramienta, bool(ok), verificado, bool(comprobado),
                            es_vision(herramienta)))


def verificado_de(plan: object) -> bool | None:
    """Desenlace de VERIFY que `tools.verify.finish` pliega en `plan.params["verify"]`."""
    params = getattr(plan, "params", None)
    verif = params.get("verify") if isinstance(params, dict) else None
    ok = verif.get("ok") if isinstance(verif, dict) else None
    return ok if isinstance(ok, bool) else None


def comprobado_de(plan: object) -> bool:
    """¿El plan pasó por VERIFY? (trae el bloque `params["verify"]`, con o sin veredicto)."""
    params = getattr(plan, "params", None)
    return isinstance(params, dict) and isinstance(params.get("verify"), dict)


Desenlace = Literal["fallo", "verificado", "incierto", "hecho"]


def desenlace(ok: bool, verificado: bool | None, comprobado: bool) -> Desenlace:
    """Cómo terminó una herramienta, para que el cuerpo lo comunique.

    fallo: no se logró o VERIFY lo desmintió. verificado: VERIFY lo confirmó. incierto: VERIFY
    corrió pero no pudo decidir. hecho: sin VERIFY y sin error (una lectura: no se celebra).
    """
    if not ok or verificado is False:
        return "fallo"
    if verificado is True:
        return "verificado"
    return "incierto" if comprobado else "hecho"


def ok_de_plan(plan: object) -> bool:
    """Un plan ERROR/BLOCKED/REJECTED no cuenta como herramienta lograda."""
    estado = getattr(getattr(plan, "status", None), "value", None)
    return estado not in ("error", "blocked", "rejected")
