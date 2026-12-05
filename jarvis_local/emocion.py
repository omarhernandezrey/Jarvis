"""Emoción de cada respuesta de Jarvis.

Claude marca su respuesta con una etiqueta `[emocion:felicidad]` (nombres del contrato del
robot, `robot_web/src/lib/robot/contrato.json`). La etiqueta se quita ANTES de mostrar,
guardar o hablar el texto —también cuando llega partida en tokens (`FiltroEmocion`)— y la
emoción queda anotada (`registrar` / `tomar`) para el gesto del robot y la prosodia de la voz.

Con Ollama no se pide etiqueta (los modelos locales no la respetan de forma fiable):
`clasificar` deduce la emoción con reglas de palabras; si nada encaja no hay emoción.
"""
from __future__ import annotations

import re
import threading
import unicodedata
from collections.abc import Iterable, Iterator

from jarvis_local.avisos import emociones_validas

EMOCIONES: tuple[str, ...] = emociones_validas()

# Formas habituales que no son el nombre del contrato (`feliz` -> `felicidad`). Solo se
# aceptan al LEER la etiqueta; hacia el robot viaja siempre el nombre del contrato.
_ALIAS_BASE = {
    "feliz": "felicidad", "alegre": "felicidad", "alegria": "felicidad", "contento": "felicidad",
    "sorprendido": "sorpresa", "asombro": "sorpresa",
    "triste": "tristeza", "pena": "tristeza",
    "curioso": "curiosidad",
    "coqueto": "coqueteria",
    "sonoliento": "sueno", "cansado": "sueno", "dormido": "sueno",
    "riendo": "risa", "divertido": "risa",
    "confuso": "confusion", "confundido": "confusion", "duda": "confusion",
    "pensativo": "pensamiento", "pensando": "pensamiento", "pensar": "pensamiento",
    "entusiasmado": "entusiasmo", "emocionado": "entusiasmo",
}
ALIAS: dict[str, str] = {k: v for k, v in _ALIAS_BASE.items() if v in EMOCIONES}

INTENSIDAD_ETIQUETA = 1.0
INTENSIDAD_REGLAS = 0.7

_ABRE = "[emocion:"
_MAX_NOMBRE = 24
_MAX_ETIQUETA = len(_ABRE) + _MAX_NOMBRE + 4
_LETRAS = r"a-zA-ZáéíóúüñÁÉÍÓÚÜÑ_"
_ETIQUETA = re.compile(rf"\[emoci[oó]n:\s*([{_LETRAS}]{{1,{_MAX_NOMBRE}}})\s*\]", re.IGNORECASE)
_RESTO_PARCIAL = re.compile(rf"\s*[{_LETRAS}]{{0,{_MAX_NOMBRE}}}\s*")


def _sin_tildes(texto: str) -> str:
    plano = unicodedata.normalize("NFD", texto.replace("ñ", "\x00").replace("Ñ", "\x00"))
    return "".join(c for c in plano if unicodedata.category(c) != "Mn").replace("\x00", "n")


def normalizar(nombre: object) -> str | None:
    """Nombre o alias -> emoción del contrato; None si no es ninguna."""
    if not isinstance(nombre, str):
        return None
    clave = _sin_tildes(nombre.strip().lower())
    if clave in EMOCIONES:
        return clave
    return ALIAS.get(clave)


def instruccion() -> str:
    """Texto fijo (no cambia entre turnos: no rompe la caché del prompt) que pide la etiqueta."""
    return (
        "\n\nEMOCIÓN: empieza SIEMPRE tu respuesta con una etiqueta entre corchetes que "
        "indique el tono, por ejemplo [emocion:felicidad]. Valores permitidos: "
        + ", ".join(EMOCIONES)
        + ". Usa solo uno y solo al principio. La etiqueta no se muestra ni se lee en voz "
        "alta: no la menciones ni la expliques."
    )


def extraer(texto: str) -> tuple[str, str | None]:
    """(texto sin etiquetas, emoción del contrato o None).

    Se quitan TODAS las etiquetas, también las de nombre desconocido (no deben verse ni
    oírse); gana la primera válida."""
    if not isinstance(texto, str) or "[" not in texto:
        return texto, None
    emocion: str | None = None

    def _quitar(m: re.Match[str]) -> str:
        nonlocal emocion
        if emocion is None:
            emocion = normalizar(m.group(1))
        return ""

    limpio = _ETIQUETA.sub(_quitar, texto)
    if limpio == texto:
        return texto, None
    limpio = re.sub(r"[ \t]{2,}", " ", limpio)
    limpio = re.sub(r"[ \t]+\n", "\n", limpio)
    return limpio.strip(), emocion


def _puede_ser_etiqueta(s: str) -> bool:
    """`s` empieza por '[' y todavía podría acabar siendo una etiqueta completa."""
    if len(s) > _MAX_ETIQUETA:
        return False
    plano = _sin_tildes(s.lower())
    if len(plano) <= len(_ABRE):
        return _ABRE.startswith(plano)
    return plano.startswith(_ABRE) and _RESTO_PARCIAL.fullmatch(s[len(_ABRE):]) is not None


class FiltroEmocion:
    """Quita la etiqueta de un texto que llega por trozos (streaming).

    Solo retiene lo que aún puede ser una etiqueta (desde un '[' compatible con
    `[emocion:`): un `[1]` o un `[texto]` cualquiera sale sin retraso. `cerrar()`
    devuelve lo retenido si el stream acaba con una etiqueta a medias."""

    def __init__(self) -> None:
        self.emocion: str | None = None
        self._pendiente = ""
        self._comer_espacios = False
        self._emitido = False

    def _salida(self, texto: str) -> str:
        if self._comer_espacios:
            texto = texto.lstrip(" \t\r\n") if not self._emitido else texto.lstrip(" \t")
            if texto:
                self._comer_espacios = False
        if texto:
            self._emitido = True
        return texto

    def alimentar(self, trozo: str) -> str:
        if not trozo:
            return ""
        buf = self._pendiente + trozo
        self._pendiente = ""
        partes: list[str] = []
        while buf:
            i = buf.find("[")
            if i < 0:
                partes.append(self._salida(buf))
                break
            if i:
                partes.append(self._salida(buf[:i]))
                buf = buf[i:]
            m = _ETIQUETA.match(buf)
            if m:
                if self.emocion is None:
                    self.emocion = normalizar(m.group(1))
                self._comer_espacios = True
                buf = buf[m.end():]
                continue
            if _puede_ser_etiqueta(buf):
                self._pendiente = buf
                break
            partes.append(self._salida("["))
            buf = buf[1:]
        return "".join(partes)

    def cerrar(self) -> str:
        resto, self._pendiente = self._pendiente, ""
        return self._salida(resto) if resto else ""


def filtrar_stream(tokens: Iterable[str]) -> Iterator[str]:
    """Envuelve un stream de tokens: emite el texto limpio y, al acabar (también si se
    corta), anota la emoción encontrada."""
    filtro = FiltroEmocion()
    try:
        for token in tokens:
            limpio = filtro.alimentar(token)
            if limpio:
                yield limpio
        resto = filtro.cerrar()
        if resto:
            yield resto
    finally:
        registrar(filtro.emocion)


# ── última emoción marcada por el modelo ────────────────────────────────
_cerrojo = threading.Lock()
_ultima: str | None = None


def registrar(emocion: str | None) -> None:
    """Anota (o borra, con None) la emoción de la respuesta en curso."""
    global _ultima
    valor = normalizar(emocion) if emocion else None
    with _cerrojo:
        _ultima = valor


def tomar() -> str | None:
    """Devuelve la emoción anotada y la borra (una respuesta, un gesto)."""
    global _ultima
    with _cerrojo:
        valor, _ultima = _ultima, None
    return valor


# ── clasificador por reglas (respuestas de Ollama, herramientas, avisos) ────
# El orden importa: gana la primera regla que encaje (primero lo que no salió bien).
_REGLAS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("tristeza", ("lo siento", "lo lamento", "lamento ", "lamentablemente", "no pude",
                  "no fue posible", "no he podido", "ocurrio un error", "hubo un error",
                  "malas noticias", "por desgracia")),
    ("confusion", ("no entendi", "no entiendo", "no te entendi", "no estoy seguro",
                   "puedes repetir", "podrias repetir", "no me queda claro", "no se a que te refieres")),
    ("risa", ("re:(?:ja|je|ji){2,}", "que gracioso", "muy gracioso")),
    ("entusiasmo", ("excelente", "genial", "fantastico", "increible", "felicidades",
                    "enhorabuena", "felicitaciones", "que buena noticia", "bravo")),
    ("sorpresa", ("vaya,", "guau", "wow", "no me lo esperaba", "sorprendente", "que sorpresa")),
    ("sueno", ("buenas noches", "que descanses", "dulces suenos", "hora de dormir")),
    ("pensamiento", ("dejame pensar", "dejame ver", "veamos", "analicemos", "pensandolo bien",
                     "depende de")),
    ("coqueteria", ("a tus ordenes", "para servirte", "siempre es un placer", "encantado de")),
    ("felicidad", ("listo", "hecho", "con gusto", "me alegra", "perfecto", "claro que si",
                   "por supuesto", "buenos dias", "bienvenido", "de nada", "gracias")),
    ("curiosidad", ("que interesante", "curioso", "cuentame mas", "me intriga")),
)


def _patron(palabra: str) -> str:
    """Palabra completa; `re:` = expresión regular tal cual (también de palabra completa);
    con espacio al borde = literal (p. ej. «lamento » seguido de algo)."""
    if palabra.startswith("re:"):
        return rf"(?<![a-z])(?:{palabra[3:]})(?![a-z])"
    if palabra.strip() != palabra:
        return re.escape(palabra)
    return rf"(?<![a-z]){re.escape(palabra)}(?![a-z])"


_PATRONES = tuple(
    (nombre, re.compile("|".join(_patron(p) for p in palabras)))
    for nombre, palabras in _REGLAS if nombre in EMOCIONES
)


def clasificar(texto: str) -> str | None:
    """Emoción deducida por palabras, o None si el texto es neutro."""
    if not isinstance(texto, str) or not texto.strip():
        return None
    plano = _sin_tildes(texto.lower())
    for nombre, patron in _PATRONES:
        if patron.search(plano):
            return nombre
    # Una respuesta que devuelve la pregunta al usuario: curiosidad.
    if plano.rstrip().endswith("?") and "curiosidad" in EMOCIONES:
        return "curiosidad"
    return None


def de_respuesta(texto: str) -> tuple[str, str | None, float]:
    """Para quien muestra/habla la respuesta final: (texto limpio, emoción, intensidad).

    Prioridad: etiqueta anotada por el cliente de Claude > etiqueta que aún venga en el
    texto > reglas."""
    limpio, en_texto = extraer(texto or "")
    marcada = tomar() or en_texto
    if marcada:
        return limpio, marcada, INTENSIDAD_ETIQUETA
    deducida = clasificar(limpio)
    return limpio, deducida, INTENSIDAD_REGLAS if deducida else 0.0
