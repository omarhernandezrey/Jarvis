"""Esquema estricto de las tarjetas de la tablet (rol `tarjeta` del puente).

El mismo esquema, con los mismos topes, vive en `robot_web/src/tarjetas.ts`: Python valida
antes de emitir y la escena vuelve a validar al recibir. Estricto = campos desconocidos,
tipos distintos o valores fuera de tope se RECHAZAN (nunca se "arreglan"). Los textos llegan
a la escena como `textContent`, jamás como HTML.
"""
from __future__ import annotations

import json
import math
import re
from collections.abc import Callable
from typing import Any

# Tope del JSON completo de una tarjeta (en unidades UTF-16, como `string.length` en JS).
MAX_TARJETA = 200_000
# Tope de la data URL de una imagen (va dentro del tope anterior).
MAX_IMAGEN = 150_000
CEREBROS = ("nube", "local")
ICONOS_CLIMA = ("sol", "nube", "lluvia", "tormenta", "nieve", "niebla")
MODOS_GRAFICO = ("barras", "lineas")
_DATA_URL = re.compile(r"data:image/(?:png|jpeg);base64,[A-Za-z0-9+/]+={0,2}")

Regla = Callable[[Any], bool]


def _largo(s: str) -> int:
    return len(s.encode("utf-16-le", errors="surrogatepass")) // 2


def texto(maximo: int, minimo: int = 0) -> Regla:
    return lambda v: isinstance(v, str) and minimo <= _largo(v) <= maximo


def numero(minimo: float = -1e9, maximo: float = 1e9) -> Regla:
    def _ok(v: Any) -> bool:
        if not isinstance(v, (int, float)) or isinstance(v, bool):
            return False
        try:
            return math.isfinite(v) and minimo <= v <= maximo
        except OverflowError:                   # int gigante (p. ej. 10**400): no cabe en float
            return False
    return _ok


def entero(minimo: int = 0, maximo: int = 1_000_000) -> Regla:
    return lambda v: isinstance(v, int) and not isinstance(v, bool) and minimo <= v <= maximo


def booleano(v: Any) -> bool:
    return isinstance(v, bool)


def uno_de(*opciones: str) -> Regla:
    return lambda v: isinstance(v, str) and v in opciones


def nulo_o(regla: Regla) -> Regla:
    return lambda v: v is None or regla(v)


def lista(regla: Regla, maximo: int, minimo: int = 0) -> Regla:
    return lambda v: isinstance(v, list) and minimo <= len(v) <= maximo and all(regla(x) for x in v)


def objeto(campos: dict[str, Regla], opcionales: tuple[str, ...] = ()) -> Regla:
    def _ok(v: Any) -> bool:
        if not isinstance(v, dict) or not all(isinstance(k, str) for k in v):
            return False
        if set(v) - set(campos):
            return False                                   # campo desconocido
        if any(k not in v for k in campos if k not in opcionales):
            return False                                   # falta un campo obligatorio
        return all(campos[k](x) for k, x in v.items())
    return _ok


def _imagen(v: Any) -> bool:
    return isinstance(v, str) and len(v) <= MAX_IMAGEN and bool(_DATA_URL.fullmatch(v))


def _grafico(v: Any) -> bool:
    base = objeto({
        "tipo": uno_de("grafico"), "modo": uno_de(*MODOS_GRAFICO), "titulo": texto(80),
        "etiquetas": lista(texto(20), 24, 1), "valores": lista(numero(), 24, 1),
    }, opcionales=("titulo",))
    return base(v) and len(v["etiquetas"]) == len(v["valores"])


_CORTO = texto(80)
_TITULO = texto(120, 1)
ESQUEMAS: dict[str, Regla] = {
    "clima": objeto({
        "tipo": uno_de("clima"), "ciudad": texto(80, 1), "descripcion": texto(80),
        "icono": uno_de(*ICONOS_CLIMA), "temperatura": numero(-90, 70),
        "maxima": nulo_o(numero(-90, 70)), "minima": nulo_o(numero(-90, 70)),
    }, opcionales=("maxima", "minima")),
    "agenda": objeto({
        "tipo": uno_de("agenda"), "titulo": _CORTO,
        "eventos": lista(objeto({"hora": texto(20), "titulo": _TITULO}), 20),
    }, opcionales=("titulo",)),
    "correos": objeto({
        "tipo": uno_de("correos"),
        "correos": lista(objeto({"de": texto(80, 1), "asunto": texto(120)}), 20),
    }),
    "codigo": objeto({
        "tipo": uno_de("codigo"), "lenguaje": texto(20), "texto": texto(4000, 1),
    }, opcionales=("lenguaje",)),
    "grafico": _grafico,
    "imagen": objeto({"tipo": uno_de("imagen"), "src": _imagen, "alt": texto(120)},
                     opcionales=("alt",)),
    # Es exactamente el payload de `tools.memoria.payload_memoria`.
    "memoria": objeto({
        "tipo": uno_de("memoria"), "version": entero(1, 99), "generado": texto(40),
        "perfil": objeto({"nombre": _CORTO, "proyectos": lista(texto(200), 20),
                          "preferencias": lista(texto(200), 20), "rutinas": lista(texto(200), 20)}),
        "recuerdos": lista(objeto({"id": texto(16), "texto": texto(200), "fecha": texto(10)}), 20),
        "ultima_sesion": nulo_o(objeto({"fecha": texto(10), "resumen": texto(600)})),
        "temas_abiertos": lista(texto(200), 20),
        "totales": objeto({"recuerdos": entero(), "perfil": entero()}),
    }),
    "plan": objeto({
        "tipo": uno_de("plan"), "titulo": _CORTO,
        "pasos": lista(objeto({"hora": texto(20), "texto": texto(160, 1), "hecho": booleano},
                              opcionales=("hora", "hecho")), 20, 1),
    }, opcionales=("titulo",)),
}
TIPOS = tuple(ESQUEMAS)


def _rechazar_constante(nombre: str):
    raise ValueError(f"constante JSON no válida: {nombre}")


def validar_tarjeta(entrada: Any) -> dict | None:
    """Devuelve la tarjeta válida (dict) o None. Acepta un dict o un texto JSON."""
    try:
        if isinstance(entrada, (str, bytes)):
            crudo = entrada.decode("utf-8") if isinstance(entrada, bytes) else entrada
            if _largo(crudo) > MAX_TARJETA:
                return None
            datos = json.loads(crudo, parse_constant=_rechazar_constante)
        else:
            datos = entrada
            if _largo(json.dumps(datos, ensure_ascii=False, allow_nan=False)) > MAX_TARJETA:
                return None
    except (ValueError, TypeError, RecursionError):
        return None
    if not isinstance(datos, dict):
        return None
    tipo = datos.get("tipo")
    esquema = ESQUEMAS.get(tipo) if isinstance(tipo, str) else None
    if esquema is None or not esquema(datos):
        return None
    return datos


def validar_cerebro(nombre: Any) -> str | None:
    return nombre if isinstance(nombre, str) and nombre in CEREBROS else None
