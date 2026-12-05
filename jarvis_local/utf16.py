"""Longitudes en unidades UTF-16 (como `string.length` de JS).

El validador de tarjetas de la escena (JS) cuenta unidades UTF-16: un emoji vale 2.
Recortar por code points de Python deja pasar textos que luego la escena rechaza.
"""
from __future__ import annotations


def largo_utf16(s: str) -> int:
    return len(s.encode("utf-16-le", errors="surrogatepass")) // 2


def recortar_utf16(s: str, maximo: int) -> str:
    """Recorta `s` a como mucho `maximo` unidades UTF-16 sin partir un par sustituto."""
    if maximo <= 0:
        return ""
    total = 0
    for i, ch in enumerate(s):
        total += 2 if ord(ch) > 0xFFFF else 1
        if total > maximo:
            return s[:i]
    return s
