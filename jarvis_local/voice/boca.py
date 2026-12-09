"""Forma de la boca a partir del audio que suena (sincronía labial del robot).

Función pura: de un bloque de audio sale (apertura, redondez), ambas en [0, 1].
 - apertura: nivel en dBFS, lineal entre `DB_CERRADA` (0) y `DB_ABIERTA` (1).
 - redondez: reparto de energía entre las vocales «oscuras» (o/u, 250-900 Hz)
   y las «claras» (e/i/consonantes, 900-3500 Hz).
Sin dependencias fuera de numpy.
"""
from __future__ import annotations

import numpy as np

DB_CERRADA = -45.0
DB_ABIERTA = -15.0
BANDA_BAJA = (250.0, 900.0)
BANDA_ALTA = (900.0, 3500.0)
_R_MIN = 0.4
_R_ANCHO = 0.4
_EPS = 1e-12


def _acotar(v: float) -> float:
    return float(min(1.0, max(0.0, v)))


def forma_boca(chunk: np.ndarray, sr: int) -> tuple[float, float]:
    """(apertura, redondez) de un bloque mono. Entrada vacía o no finita -> (0, 0)."""
    try:
        x = np.asarray(chunk, dtype=np.float64).reshape(-1)
        if x.size == 0 or sr <= 0 or not np.all(np.isfinite(x)):
            return 0.0, 0.0
        rms = float(np.sqrt(np.mean(x * x)))
    except (TypeError, ValueError):
        return 0.0, 0.0
    if rms <= 0.0:
        return 0.0, 0.0
    db = 20.0 * np.log10(rms)
    apertura = _acotar((db - DB_CERRADA) / (DB_ABIERTA - DB_CERRADA))
    if apertura == 0.0:
        return 0.0, 0.0

    espectro = np.abs(np.fft.rfft(x * np.hanning(x.size))) ** 2
    freqs = np.fft.rfftfreq(x.size, d=1.0 / sr)
    baja = float(espectro[(freqs >= BANDA_BAJA[0]) & (freqs < BANDA_BAJA[1])].sum())
    alta = float(espectro[(freqs >= BANDA_ALTA[0]) & (freqs < BANDA_ALTA[1])].sum())
    total = baja + alta
    if total <= _EPS:
        return apertura, 0.0
    redondez = _acotar(((baja / total) - _R_MIN) / _R_ANCHO)
    return apertura, redondez
