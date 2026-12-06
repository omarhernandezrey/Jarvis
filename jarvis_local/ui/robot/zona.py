"""Zona de la pantalla señalada por Claude (Fase 7): parseo y validación del bbox, recorte
con resalte (Pillow) y tarjeta de imagen para la tablet.

Claude termina su respuesta con `[zona: x0,y0,x1,y1]` (fracciones 0..1 de la captura). Aquí
se valida y se acota: un bbox inválido se descarta (la descripción en texto sigue válida).
"""
from __future__ import annotations

import base64
import io
import math
import re
from dataclasses import dataclass

from jarvis_local.ui.robot.tarjeta_validar import MAX_IMAGEN, validar_tarjeta

TOLERANCIA = 0.1       # fuera de [-0.1, 1.1] no son fracciones (¿píxeles?): se rechaza
MIN_LADO = 0.01        # una zona más fina que el 1 % de la pantalla no es una zona
MARGEN = 0.08          # contexto alrededor de la zona al recortar
_ETIQUETA = re.compile(r"\[\s*zona\s*:\s*([^\]]*)\]", re.IGNORECASE)
_PERMITIDOS = set("0123456789.,-+ eE")


@dataclass(frozen=True)
class Zona:
    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def centro(self) -> tuple[float, float]:
        return (self.x0 + self.x1) / 2, (self.y0 + self.y1) / 2


def validar_bbox(valores: object) -> Zona | None:
    """4 fracciones (x0, y0, x1, y1) -> Zona acotada a 0..1, o None si no es válida."""
    if not isinstance(valores, (list, tuple)) or len(valores) != 4:
        return None
    nums: list[float] = []
    for v in valores:
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            return None
        if not -TOLERANCIA <= v <= 1 + TOLERANCIA:
            return None
        nums.append(min(1.0, max(0.0, float(v))))
    x0, y0, x1, y1 = nums
    if x1 - x0 < MIN_LADO or y1 - y0 < MIN_LADO:
        return None
    return Zona(x0, y0, x1, y1)


def extraer_zona(texto: str) -> tuple[str, Zona | None]:
    """Quita la etiqueta `[zona: ...]` del texto y devuelve (texto limpio, zona válida | None).
    Con varias etiquetas manda la última."""
    zona: Zona | None = None
    for m in _ETIQUETA.finditer(texto or ""):
        cuerpo = m.group(1)
        if any(c not in _PERMITIDOS for c in cuerpo):
            zona = None
            continue
        try:
            zona = validar_bbox([float(p) for p in cuerpo.split(",")])
        except ValueError:
            zona = None
    return _ETIQUETA.sub("", texto or "").strip(), zona


def recortar_y_resaltar(datos: bytes, zona: Zona, maximo: int = MAX_IMAGEN) -> str:
    """Recorta la captura alrededor de `zona`, dibuja el marco y devuelve una data URL JPEG
    que cabe en `maximo` caracteres (reduce lado y calidad hasta que quepa)."""
    from PIL import Image, ImageDraw

    with Image.open(io.BytesIO(datos)) as original:
        img = original.convert("RGB")
    ancho, alto = img.size
    caja = (zona.x0 * ancho, zona.y0 * alto, zona.x1 * ancho, zona.y1 * alto)
    mx, my = (caja[2] - caja[0]) * MARGEN, (caja[3] - caja[1]) * MARGEN
    # El marco se dibuja sobre la captura completa y luego se recorta con margen.
    grosor = max(2, round(max(ancho, alto) / 400))
    ImageDraw.Draw(img).rectangle(caja, outline=(255, 60, 60), width=grosor)
    corte = (max(0, int(caja[0] - mx)), max(0, int(caja[1] - my)),
             min(ancho, int(caja[2] + mx) + 1), min(alto, int(caja[3] + my) + 1))
    img = img.crop(corte)
    lado = 640
    while lado >= 48:
        copia = img.copy()
        if max(copia.size) > lado:
            copia.thumbnail((lado, lado), Image.Resampling.LANCZOS)
        for calidad in (80, 65, 50, 35):
            salida = io.BytesIO()
            copia.save(salida, format="JPEG", quality=calidad)
            url = "data:image/jpeg;base64," + base64.b64encode(salida.getvalue()).decode("ascii")
            if len(url) <= maximo:
                return url
        lado = int(lado * 0.7)
    raise ValueError("La captura recortada no cabe en el tope de la tarjeta")


def tarjeta_zona(datos: bytes, zona: Zona,
                 alt: str = "Zona señalada en la pantalla") -> dict | None:
    """Tarjeta `imagen` validada con el recorte resaltado, o None si no se pudo."""
    try:
        return validar_tarjeta({"tipo": "imagen", "src": recortar_y_resaltar(datos, zona),
                                "alt": alt[:120]})
    except Exception:  # PIL / tope: la descripción en texto sigue siendo válida
        return None


def mirada_hacia(zona: Zona) -> tuple[float, float]:
    """Hacia dónde mira el robot (-1..1, y hacia abajo) para señalar el centro de la zona."""
    cx, cy = zona.centro
    return round((cx - 0.5) * 2, 3), round((cy - 0.5) * 2, 3)
