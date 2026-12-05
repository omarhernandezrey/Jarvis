"""Voces elegibles de Jarvis (`voice.voz`) y la orden "cambia tu voz".

El catálogo es una lista cerrada de voces neurales de Edge TTS en español: en
config.yaml se guarda solo el NOMBRE corto (nunca una ruta ni un archivo del usuario).

Límite real: clonar una voz (la tuya o la de otra persona) necesita un modelo pesado
(XTTS v2 u OpenVoice) y GPU, que no están instalados en esta máquina. No se finge:
`clonar_voz` falla con un error que dice qué haría falta.
"""
from __future__ import annotations

import os
import re
import tempfile
import unicodedata
from pathlib import Path

# nombre corto -> (voz de Edge TTS, descripción que se dice al usuario)
VOCES: dict[str, tuple[str, str]] = {
    "jorge": ("es-MX-JorgeNeural", "Jorge, hombre, México"),
    "gonzalo": ("es-CO-GonzaloNeural", "Gonzalo, hombre, Colombia"),
    "tomas": ("es-AR-TomasNeural", "Tomás, hombre, Argentina"),
    "alonso": ("es-US-AlonsoNeural", "Alonso, hombre, Estados Unidos"),
    "alvaro": ("es-ES-AlvaroNeural", "Álvaro, hombre, España"),
    "dalia": ("es-MX-DaliaNeural", "Dalia, mujer, México"),
    "salome": ("es-CO-SalomeNeural", "Salomé, mujer, Colombia"),
    "elvira": ("es-ES-ElviraNeural", "Elvira, mujer, España"),
}
VOZ_POR_DEFECTO = "jorge"


class VozDesconocida(ValueError):
    """El nombre no está en el catálogo."""


class ClonacionNoDisponible(RuntimeError):
    """Clonar una voz no es posible en esta instalación."""


MENSAJE_CLONACION = (
    "No puedo clonar una voz: hace falta un modelo de clonación (XTTS v2 u OpenVoice) y "
    "una GPU, y ninguno está instalado en esta máquina. Lo que sí puedo es cambiar entre "
    "mis voces: " + ", ".join(VOCES) + ". Para clonar habría que instalar "
    "`TTS` (Coqui XTTS v2, unos 2 GB de modelo) en un equipo con GPU y grabar una muestra "
    "de voz de 10 a 30 segundos."
)


def _plano(texto: str) -> str:
    nfd = unicodedata.normalize("NFD", texto.lower())
    return "".join(c for c in nfd if unicodedata.category(c) != "Mn")


def normalizar_voz(nombre: object) -> str | None:
    """Nombre escrito por el usuario o leído de config -> clave del catálogo, o None."""
    if not isinstance(nombre, str):
        return None
    clave = _plano(nombre).strip()
    return clave if clave in VOCES else None


def voz_edge(nombre: str) -> str:
    clave = normalizar_voz(nombre)
    if clave is None:
        raise VozDesconocida(
            f"No tengo la voz «{str(nombre)[:40]}». Voces disponibles: {', '.join(VOCES)}.")
    return VOCES[clave][0]


def nombre_de_voz_edge(voz: str) -> str | None:
    """Voz de Edge TTS -> nombre corto del catálogo (None si es otra)."""
    return next((k for k, (edge, _d) in VOCES.items() if edge == voz), None)


def siguiente_voz(actual: str | None) -> str:
    """La voz que sigue en el catálogo (para "cambia tu voz" sin decir cuál)."""
    nombres = list(VOCES)
    clave = normalizar_voz(actual) if actual else None
    if clave is None:
        return nombres[0]
    return nombres[(nombres.index(clave) + 1) % len(nombres)]


def clonar_voz(*_args: object, **_kwargs: object) -> None:
    """Siempre falla: la clonación real no está instalada (ver el docstring del módulo)."""
    raise ClonacionNoDisponible(MENSAJE_CLONACION)


# ── persistencia en config.yaml ─────────────────────────────────────────
_LINEA_VOZ = re.compile(r"^(?P<sangria>[ \t]+)voz:[^\n]*$", re.MULTILINE)
_BLOQUE_VOICE = re.compile(r"^voice:[ \t]*(#[^\n]*)?$", re.MULTILINE)


def guardar_voz(nombre: str, ruta: Path | None = None) -> None:
    """Escribe `voice.voz: <nombre>` en config.yaml tocando SOLO esa línea (los
    comentarios y el resto de claves quedan como estaban). Solo acepta nombres del
    catálogo, así que nunca se guarda una ruta ni texto libre."""
    clave = normalizar_voz(nombre)
    if clave is None:
        raise VozDesconocida(f"Voz fuera del catálogo: {str(nombre)[:40]!r}")
    if ruta is None:
        from jarvis_local.config import CONFIG_FILE
        ruta = CONFIG_FILE
    texto = ruta.read_text(encoding="utf-8") if ruta.exists() else ""
    bloque = _BLOQUE_VOICE.search(texto)
    if bloque is None:
        separador = "" if not texto or texto.endswith("\n") else "\n"
        nuevo = f"{texto}{separador}voice:\n  voz: {clave}\n"
    else:
        # El bloque `voice:` llega hasta la siguiente clave sin sangría (o el final).
        fin = re.compile(r"^\S", re.MULTILINE).search(texto, bloque.end() + 1)
        hasta = fin.start() if fin else len(texto)
        linea = _LINEA_VOZ.search(texto, bloque.end(), hasta)
        if linea:
            nuevo = (texto[:linea.start()] + f"{linea.group('sangria')}voz: {clave}"
                     + texto[linea.end():])
        else:
            corte = bloque.end()
            nuevo = texto[:corte] + f"\n  voz: {clave}" + texto[corte:]
            if not nuevo.endswith("\n"):
                nuevo += "\n"
    # Escritura atómica: un corte a mitad no deja config.yaml truncado.
    fd, tmp = tempfile.mkstemp(dir=str(ruta.parent), prefix=".config-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(nuevo)
        if ruta.exists():
            os.chmod(tmp, ruta.stat().st_mode & 0o777)
        os.replace(tmp, ruta)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# ── órdenes en lenguaje natural ─────────────────────────────────────────
_CLONAR = re.compile(r"\b(clon\w*|imit\w*)\b.*\bvoz\b|\bvoz\b.*\b(clonad\w*|clonar)\b")
_LISTAR = re.compile(r"\b(que|cuales|cuantas)\s+voces\b|\blista\w*\s+(de\s+|las\s+|tus\s+)?voces\b"
                     r"|\bvoces\s+(tienes|disponibles|hay)\b")
_CAMBIAR = re.compile(r"\b(cambi\w*|pon\w*|usa\w*|elig\w*|escog\w*|quiero)\b[^.?!]*\b(tu|la|de|otra|una)\s+voz\b"
                      r"|\b(otra|cambio\s+de)\s+voz\b|\bhabla\s+(como|con\s+la\s+voz\s+de)\b")
# "sube la voz", "pon la voz más rápida": eso es volumen o velocidad, no cambio de voz.
_NO_ES_CAMBIO = re.compile(r"\b(volumen|rapid\w*|lent\w*|velocidad|alta|baja|fuerte|despacio)\b")
_DESTINO = re.compile(r"\b(?:a|por|de|como|llamada|llamado)\s+(?:la\s+de\s+|el\s+de\s+)?([a-z]{3,20})\s*$")


def _lista_hablada() -> str:
    return "; ".join(desc for _edge, desc in VOCES.values())


def manejar_texto(texto: str, *, tts=None, ruta_config: Path | None = None) -> str | None:
    """Atiende "cambia tu voz [a X]", "qué voces tienes" y "clona mi voz" sin pasar por
    el modelo. Devuelve la respuesta, o None si el texto no va de esto."""
    if not isinstance(texto, str) or "vo" not in texto.lower():
        return None
    plano = _plano(texto).strip().rstrip(".!?¡¿ ")
    if _CLONAR.search(plano):
        return MENSAJE_CLONACION
    if _LISTAR.search(plano):
        return f"Tengo {len(VOCES)} voces: {_lista_hablada()}. Dime «cambia tu voz a» y el nombre."
    if not _CAMBIAR.search(plano) or _NO_ES_CAMBIO.search(plano):
        return None
    if tts is None:
        from jarvis_local.voice import tts as _tts
        tts = _tts
    pedida = next((n for n in VOCES if re.search(rf"\b{n}\b", plano)), None)
    if pedida is None:
        destino = _DESTINO.search(plano)
        if destino and destino.group(1) not in ("voz", "otra", "mujer", "hombre", "favor"):
            return (f"No tengo la voz «{destino.group(1)}». Puedo usar: {_lista_hablada()}.")
        if re.search(r"\bmujer\b|\bfemenina\b", plano):
            pedida = "dalia"
        elif re.search(r"\bhombre\b|\bmasculina\b", plano):
            pedida = "jorge" if tts.voz_actual() != "jorge" else "gonzalo"
        else:
            pedida = siguiente_voz(tts.voz_actual())
    try:
        tts.elegir_voz(pedida, ruta_config=ruta_config)
    except VozDesconocida as e:
        return str(e)
    except OSError as e:
        return (f"Cambié a la voz de {VOCES[pedida][1]}, pero no pude guardarla en "
                f"config.yaml ({e.strerror or e}): al reiniciar volveré a la anterior.")
    return f"Listo, ahora hablo con la voz de {VOCES[pedida][1]}."
