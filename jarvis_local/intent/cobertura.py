"""¿La intención que eligió el parser cubre TODA la frase? (PLAN_CEREBRO §5.10)

El parser resuelve UNA intención por frase. Si la frase pide más cosas, se
quedaba con una y descartaba el resto en silencio: «dime cuántos núcleos
tiene mi computador, cuánto espacio queda en el disco y qué clima hace en
Bogotá» ejecutaba solo el clima (banco T3, claude_real); la primera cláusula
de T5 —Chrome + Wikipedia + nota + volumen— solo el volumen.

No se añade vocabulario. Se reutilizan los dos detectores que ya existen: el
propio parser y el selector de herramientas del agente. La frase se trocea
por comas, «;» e «y»; un trozo queda SIN CUBRIR si pide otra herramienta:
  - el parser, aplicado al trozo solo, resuelve un contrato distinto; o
  - el parser no lo resuelve, pero el selector del agente le asigna con
    puntuación ≥ 2 una herramienta distinta (los rellenos —«hola jarvis»,
    «que está muy bajo»— puntúan 0-1 y no cuentan).
Medido sobre 2191 frases de tests y bancos antes de activarlo: solo cambian
de ruta T3, la cláusula de T5 y frases que ya eran compuestas o ya esperaban
no ir al parser (§5.10).
"""
from __future__ import annotations

import re

_TROZOS = re.compile(r"\s*[,;]\s*|\s+y\s+", re.IGNORECASE)
_PUNTUACION_MINIMA = 2   # una pista multipalabra o dos palabras del vocabulario


def _plano(texto: str) -> str:
    from jarvis_local.intent.parser import _sin_tildes
    return " ".join(_sin_tildes(texto).lower().split())


def _es_herramienta(intent) -> bool:
    return intent.tool is not None and intent.kind not in ("chat", "ambiguous")


def _contrato_de() -> dict[str, str]:
    from jarvis_local.tools import catalog
    mapa: dict[str, str] = {}
    for c in catalog.CONTRACTS:
        for n in (c.name, *c.aliases, *c.parser_intents):
            mapa.setdefault(n, c.name)
    return mapa


def trozos(mensaje: str) -> list[str]:
    """Trozos con al menos dos palabras (los sueltos —«Rust», «Jarvis»— son
    argumentos o vocativos, no peticiones)."""
    from jarvis_local.intent.parser import _CORTESIA
    limpio = _CORTESIA.sub(" ", mensaje)
    partes = (p.strip(" .¿?¡!") for p in _TROZOS.split(limpio))
    return [p for p in partes if len(p.split()) >= 2]


def trozos_sin_cubrir(mensaje: str) -> list[tuple[str, str]]:
    """(trozo, herramienta que pide) de lo que la intención elegida deja fuera.
    Vacío si el parser no resuelve la frase (eso ya lo decide la cascada) o si
    la cubre entera (cada trozo es la propia intención o su argumento).
    Solo parsea y puntúa: no ejecuta nada."""
    from jarvis_local.agent.selector import score_tools
    from jarvis_local.intent.parser import parse_intent

    elegida = parse_intent(mensaje)
    if not _es_herramienta(elegida):
        return []
    partes = trozos(mensaje)
    if len(partes) < 2:
        return []
    contrato = _contrato_de()
    mio = contrato.get(elegida.tool, elegida.tool)
    # Lo que la intención ya capturó como argumento está cubierto: en
    # «recuerda que vivo en Bogotá y trabajo en Globant» el segundo trozo es
    # parte del dato, no otra petición.
    capturado = _plano(" ".join(str(v) for v in elegida.arguments.values()))
    fuera: list[tuple[str, str]] = []
    for parte in partes:
        if _plano(parte) in capturado:
            continue
        intent = parse_intent(parte)
        if _es_herramienta(intent):
            otro = contrato.get(intent.tool, intent.tool)
            if otro != mio:
                fuera.append((parte, otro))
            continue
        puntos = score_tools(parte)
        if puntos and puntos[0][1] >= _PUNTUACION_MINIMA and puntos[0][0] != mio:
            fuera.append((parte, puntos[0][0]))
    return fuera


def cobertura_incompleta(mensaje: str) -> bool:
    return bool(trozos_sin_cubrir(mensaje))
