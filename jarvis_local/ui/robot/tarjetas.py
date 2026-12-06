"""Registro de tarjetas (Fase 8): convierte el resultado de una herramienta en el payload
de una tarjeta de la tablet y engancha los ganchos `_tarjeta_hook` de las herramientas.

Cada conversor devuelve un dict ya validado por `tarjeta_validar` o None (nunca lanza): una
herramienta que no sabe pintarse sigue respondiendo en texto. `instalar(emitir)` recibe
la función que lleva la tarjeta a la tablet (en el robot: una señal Qt hacia el hilo de la UI,
porque las herramientas corren en hilos de trabajo).
"""
from __future__ import annotations

import logging
from collections.abc import Callable

from jarvis_local.ui.robot.tarjeta_validar import validar_tarjeta
from jarvis_local.utf16 import recortar_utf16

log = logging.getLogger(__name__)

# Códigos WMO (Open-Meteo) -> icono de la tarjeta de clima.
_ICONO_WMO = {0: "sol", 1: "sol", 2: "nube", 3: "nube", 45: "niebla", 48: "niebla"}
for _c in (51, 53, 55, 61, 63, 65, 66, 67, 80, 81, 82):
    _ICONO_WMO[_c] = "lluvia"
for _c in (71, 73, 75, 77, 85, 86):
    _ICONO_WMO[_c] = "nieve"
for _c in (95, 96, 99):
    _ICONO_WMO[_c] = "tormenta"


def _recorte(valor: object, maximo: int) -> str:
    return recortar_utf16(" ".join(str(valor).split()), maximo)


def _num(valor: object) -> float | None:
    return float(valor) if isinstance(valor, (int, float)) and not isinstance(valor, bool) else None


def tarjeta_clima(datos: dict) -> dict | None:
    """`datos` = {ciudad, descripcion, codigo, temperatura, maxima, minima} (de `get_weather`)."""
    try:
        tarjeta: dict = {
            "tipo": "clima", "ciudad": _recorte(datos["ciudad"], 80),
            "descripcion": _recorte(datos.get("descripcion", ""), 80),
            "icono": _ICONO_WMO.get(datos.get("codigo"), "nube"),
            "temperatura": _num(datos["temperatura"]),
        }
        for campo in ("maxima", "minima"):
            valor = _num(datos.get(campo))
            if valor is not None:
                tarjeta[campo] = valor
        return validar_tarjeta(tarjeta)
    except (KeyError, TypeError, AttributeError):
        return None


def tarjeta_agenda(eventos: list[tuple[str, str]]) -> dict | None:
    """`eventos` = [(hora o fecha, título)] (de `upcoming_events`)."""
    try:
        return validar_tarjeta({
            "tipo": "agenda", "titulo": "Próximos eventos",
            "eventos": [{"hora": _recorte(h, 20), "titulo": _recorte(t, 120) or "(sin título)"}
                        for h, t in list(eventos)[:20]],
        })
    except (TypeError, ValueError):
        return None


def tarjeta_memoria(payload: dict) -> dict | None:
    """El payload de `ver_memoria` ya es la tarjeta; solo se valida."""
    return validar_tarjeta(payload)


def tarjeta_plan(pasos: list[dict], titulo: str = "Plan del día") -> dict | None:
    """Recorta textos, descarta pasos vacíos o inválidos y limita a 20 (un paso malo no tumba la tarjeta)."""
    limpios: list[dict] = []
    try:
        for paso in list(pasos):
            if not isinstance(paso, dict):
                continue
            texto = _recorte(paso.get("texto", ""), 160)
            if not texto:
                continue
            limpio: dict = {"texto": texto}
            if "hora" in paso:
                limpio["hora"] = _recorte(paso["hora"] if paso["hora"] is not None else "", 20)
            if isinstance(paso.get("hecho"), bool):
                limpio["hecho"] = paso["hecho"]
            limpios.append(limpio)
            if len(limpios) >= 20:
                break
    except (TypeError, ValueError):
        return None
    return validar_tarjeta({"tipo": "plan", "titulo": _recorte(titulo, 80), "pasos": limpios})


def tarjeta_correos(correos: list[tuple[str, str]]) -> dict | None:
    try:
        return validar_tarjeta({"tipo": "correos", "correos": [
            {"de": _recorte(d, 80) or "?", "asunto": _recorte(a, 120)} for d, a in list(correos)[:20]]})
    except (TypeError, ValueError):
        return None


def _con_emision(conversor: Callable, emitir: Callable[[dict], None]) -> Callable:
    def _gancho(entrada):
        tarjeta = conversor(entrada)
        if tarjeta is None:
            log.warning("Tarjeta %s descartada: no cumple el esquema", conversor.__name__)
            return
        emitir(tarjeta)
    return _gancho


def instalar(emitir: Callable[[dict], None]) -> None:
    """Engancha clima, agenda y memoria: cada resultado de herramienta emite su tarjeta."""
    from jarvis_local.tools import dia, gcalendar, gmail, memoria, weather
    gmail._tarjeta_hook = _con_emision(tarjeta_correos, emitir)  # noqa: SLF001
    dia._tarjeta_hook = _con_emision(tarjeta_plan, emitir)  # noqa: SLF001
    weather._tarjeta_hook = _con_emision(tarjeta_clima, emitir)  # noqa: SLF001
    gcalendar._tarjeta_hook = _con_emision(tarjeta_agenda, emitir)  # noqa: SLF001
    memoria._tarjeta_hook = _con_emision(tarjeta_memoria, emitir)  # noqa: SLF001


def desinstalar() -> None:
    from jarvis_local.tools import dia, gcalendar, gmail, memoria, weather
    gmail._tarjeta_hook = None  # noqa: SLF001
    dia._tarjeta_hook = None  # noqa: SLF001
    weather._tarjeta_hook = None  # noqa: SLF001
    gcalendar._tarjeta_hook = None  # noqa: SLF001
    memoria._tarjeta_hook = None  # noqa: SLF001
