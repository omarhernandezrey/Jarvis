"""Restaura tildes y eñes que Haiku omite en el chat.

Medido 2026-12-07: con el mismo prompt, Haiku escribió «senor Omar»,
«sesion», «energia» en 12 de 12 respuestas; Sonnet, en 0 de 6. Corregir el
prompt no lo resolvió, así que se repara la salida.

Solo se tocan palabras SIN AMBIGÜEDAD: su forma sin tilde no existe en
español (nada de «mas», «esta», «si», «como», «tu», «solo», «publico»,
«ano»...). Así la reparación nunca cambia el sentido de una frase.
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Iterator

_PALABRAS = {
    # trato
    "senor": "señor", "senora": "señora", "senores": "señores",
    # adverbios y nexos
    "tambien": "también", "despues": "después", "ademas": "además",
    "todavia": "todavía", "aqui": "aquí", "alli": "allí", "ahi": "ahí",
    "asi": "así", "jamas": "jamás", "quizas": "quizás", "segun": "según",
    "detras": "detrás", "atras": "atrás", "ningun": "ningún", "algun": "algún",
    "comun": "común", "rapidamente": "rápidamente", "facilmente": "fácilmente",
    "unicamente": "únicamente", "practicamente": "prácticamente",
    "automaticamente": "automáticamente", "basicamente": "básicamente",
    # -ía
    "dia": "día", "dias": "días", "energia": "energía", "bateria": "batería",
    "baterias": "baterías", "tecnologia": "tecnología", "categoria": "categoría",
    "garantia": "garantía", "economia": "economía", "mayoria": "mayoría",
    "compania": "compañía", "alegria": "alegría", "geografia": "geografía",
    "fotografia": "fotografía", "biologia": "biología", "teoria": "teoría",
    "melodia": "melodía", "policia": "policía",
    # -sión / -xión
    # (sin «decision», «version», «precision»...: también son inglés)
    "sesion": "sesión", "conexion": "conexión", "ocasion": "ocasión",
    "pasion": "pasión", "comprension": "comprensión", "reflexion": "reflexión",
    "razon": "razón", "corazon": "corazón", "cancion": "canción",
    # esdrújulas y agudas frecuentes
    "util": "útil", "utiles": "útiles", "facil": "fácil", "dificil": "difícil",
    "rapido": "rápido", "rapida": "rápida", "rapidos": "rápidos", "rapidas": "rápidas",
    # (sin «practica», «ultimo», «pagina»: también son formas verbales)
    "practico": "práctico", "tecnico": "técnico",
    "tecnica": "técnica", "basico": "básico", "basica": "básica",
    "electrico": "eléctrico", "electrica": "eléctrica", "logico": "lógico",
    "logica": "lógica", "musica": "música", "telefono": "teléfono",
    "proposito": "propósito", "minimo": "mínimo", "maximo": "máximo",
    "unico": "único", "unica": "única", "metodo": "método", "codigo": "código",
    "espanol": "español", "espanola": "española", "manana": "mañana",
    "pequeno": "pequeño", "pequena": "pequeña",
}

# Singular en -ción: en español toda palabra que acaba en «cion» la lleva
# (el plural «-ciones» no). En inglés el sufijo es «-tion», así que no choca.
_CION = re.compile(r"\b([A-Za-zÁÉÍÓÚáéíóúÑñ]{2,})cion\b")
_PALABRA = re.compile(r"\b[A-Za-z]+\b")

# Sustantivos que sin tilde también son verbos («él practica»): solo tras un
# determinante, donde el verbo no cabe («una buena practica» → práctica).
_TRAS_DETERMINANTE = re.compile(
    r"\b((?:la|una|buena|mala|esa|esta|otra|cada|su|mi|nuestra|primera|segunda)\s+)"
    r"(practica|pagina|ultima|critica|musica)\b", re.I)
_SUSTANTIVOS = {"practica": "práctica", "pagina": "página", "ultima": "última",
                "critica": "crítica", "musica": "música"}


def _con_caso(original: str, corregida: str) -> str:
    if original.isupper() and len(original) > 1:
        return corregida.upper()
    if original[0].isupper():
        return corregida[0].upper() + corregida[1:]
    return corregida


def _reparar_palabra(m: re.Match) -> str:
    w = m.group(0)
    nueva = _PALABRAS.get(w.lower())
    return _con_caso(w, nueva) if nueva else w


def restaurar_tildes(texto: str) -> str:
    """Pone tildes/eñes en las palabras sin ambigüedad. Idempotente."""
    if not texto:
        return texto
    texto = _PALABRA.sub(_reparar_palabra, texto)
    texto = _TRAS_DETERMINANTE.sub(
        lambda m: m.group(1) + _con_caso(m.group(2), _SUSTANTIVOS[m.group(2).lower()]), texto)
    return _CION.sub(lambda m: m.group(1) + ("CIÓN" if m.group(0).isupper() else "ción"),
                     texto)


_COLA_DE_PALABRA = re.compile(r"[A-Za-zÁÉÍÓÚáéíóúÑñÜü]+$")


def restaurar_tildes_stream(tokens: Iterable[str]) -> Iterator[str]:
    """Igual que `restaurar_tildes` sobre un stream: retiene solo la palabra
    que pueda estar a medias entre dos trozos («se» + «nor»)."""
    pendiente = ""
    for token in tokens:
        pendiente += token
        cola = _COLA_DE_PALABRA.search(pendiente)
        corte = cola.start() if cola else len(pendiente)
        if corte:
            yield restaurar_tildes(pendiente[:corte])
            pendiente = pendiente[corte:]
    if pendiente:
        yield restaurar_tildes(pendiente)
