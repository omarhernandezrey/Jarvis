"""Paseo del robot por la pantalla: lógica pura (sin Qt), con reloj y azar inyectables.

El robot descansa un rato, elige un punto del área de trabajo y vuela hasta él con
arranque y frenada suaves. Mientras está bloqueado (chat abierto, Jarvis ocupado,
arrastre) no se mueve. Si el usuario lo arrastra, `reubicar()` lo deja donde lo soltaron
y descansa más antes del siguiente vuelo.
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass

VELOCIDAD_MAX = 140.0          # px/s
ACELERACION = 160.0            # px/s²
DESCANSO_S = (12.0, 30.0)      # pausa entre vuelos
DESCANSO_TRAS_ARRASTRE_S = 45.0
DISTANCIA_MIN = 160.0          # no merece la pena volar menos
LLEGADA_PX = 2.0


@dataclass(frozen=True)
class Rect:
    x: int
    y: int
    ancho: int
    alto: int


@dataclass(frozen=True)
class Paso:
    x: int
    y: int
    vx: float   # -1..1 (fracción de VELOCIDAD_MAX)
    vy: float


class Paseo:
    def __init__(self, area: Rect, tamano: tuple[int, int], inicio: tuple[int, int], *,
                 rng: random.Random | None = None) -> None:
        self._rng = rng or random.Random()
        self._tamano = tamano
        self._area = area
        self._x, self._y = float(inicio[0]), float(inicio[1])
        self._destino: tuple[float, float] | None = None
        self._velocidad = 0.0
        self._descanso = self._rng.uniform(*DESCANSO_S)

    @property
    def volando(self) -> bool:
        return self._destino is not None

    @property
    def posicion(self) -> tuple[int, int]:
        return round(self._x), round(self._y)

    def cambiar_area(self, area: Rect, tamano: tuple[int, int]) -> None:
        self._area, self._tamano = area, tamano
        self._x, self._y = self._dentro(self._x, self._y)

    def reubicar(self, x: int, y: int) -> None:
        """El usuario movió la ventana: se acepta su sitio y se descansa más."""
        self._x, self._y = float(x), float(y)
        self._destino = None
        self._velocidad = 0.0
        self._descanso = DESCANSO_TRAS_ARRASTRE_S

    def _dentro(self, x: float, y: float) -> tuple[float, float]:
        a, (w, h) = self._area, self._tamano
        return (min(max(x, a.x), a.x + max(a.ancho - w, 0)),
                min(max(y, a.y), a.y + max(a.alto - h, 0)))

    def _elegir_destino(self) -> tuple[float, float] | None:
        a, (w, h) = self._area, self._tamano
        libre_x, libre_y = a.ancho - w, a.alto - h
        if libre_x <= 0 and libre_y <= 0:
            return None
        for _ in range(8):
            d = (a.x + self._rng.uniform(0, max(libre_x, 0)), a.y + self._rng.uniform(0, max(libre_y, 0)))
            if math.dist(d, (self._x, self._y)) >= DISTANCIA_MIN:
                return d
        return None

    def paso(self, dt: float, *, bloqueado: bool) -> Paso:
        """Avanza `dt` segundos. Bloqueado: frena en seco y no cuenta el descanso."""
        dt = max(0.0, min(dt, 0.25)) if math.isfinite(dt) else 0.0
        if bloqueado:
            self._destino = None
            self._velocidad = 0.0
            return Paso(*self.posicion, 0.0, 0.0)
        if self._destino is None:
            self._descanso -= dt
            if self._descanso > 0:
                return Paso(*self.posicion, 0.0, 0.0)
            self._destino = self._elegir_destino()
            self._descanso = self._rng.uniform(*DESCANSO_S)
            if self._destino is None:
                return Paso(*self.posicion, 0.0, 0.0)
        dx, dy = self._destino[0] - self._x, self._destino[1] - self._y
        distancia = math.hypot(dx, dy)
        if distancia <= LLEGADA_PX:
            self._x, self._y = self._destino
            self._destino = None
            self._velocidad = 0.0
            return Paso(*self.posicion, 0.0, 0.0)
        # Frena a tiempo: v² = 2·a·d.
        tope = min(VELOCIDAD_MAX, math.sqrt(2 * ACELERACION * distancia))
        self._velocidad = min(self._velocidad + ACELERACION * dt, tope)
        avance = min(self._velocidad * dt, distancia)
        ux, uy = dx / distancia, dy / distancia
        self._x += ux * avance
        self._y += uy * avance
        k = self._velocidad / VELOCIDAD_MAX
        return Paso(*self.posicion, ux * k, uy * k)
