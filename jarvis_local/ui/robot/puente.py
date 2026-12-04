"""El objeto `robot` que la escena three.js escucha por QWebChannel.

Python -> escena: `estado(str)`, `nivel(float)`, `cursor(float, float)`, `sinCursor()`.
Escena -> Python: `listo()` cuando la escena se ha enlazado (se le reenvía el estado).
"""
from __future__ import annotations

import math

from PySide6.QtCore import QObject, Signal, Slot

ESTADOS = ("idle", "listening", "thinking", "speaking")


def normalizar_cursor(cursor: tuple[float, float], centro: tuple[float, float],
                      pantalla: tuple[float, float, float, float]) -> tuple[float, float]:
    """Cursor global -> (-1..1, -1..1) respecto al robot, como `normalizarCursor` del
    portafolio: el radio es la distancia del robot al borde más lejano de la pantalla.
    y crece hacia abajo. `pantalla` = (x, y, ancho, alto)."""
    px, py, ancho, alto = pantalla
    cx, cy = centro[0] - px, centro[1] - py
    radio_x = max(cx, ancho - cx, 1.0)
    radio_y = max(cy, alto - cy, 1.0)
    x = (cursor[0] - centro[0]) / radio_x
    y = (cursor[1] - centro[1]) / radio_y
    return max(-1.0, min(1.0, x)), max(-1.0, min(1.0, y))


class RobotBridge(QObject):
    estado = Signal(str)
    nivel = Signal(float)
    cursor = Signal(float, float)
    sinCursor = Signal()  # noqa: N815 (nombre que ve JS)
    conectado = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._estado = "idle"
        self._listo = False

    @property
    def estado_actual(self) -> str:
        return self._estado

    @property
    def escena_lista(self) -> bool:
        return self._listo

    def poner_estado(self, estado: str) -> None:
        """Estado de Jarvis (idle/listening/thinking/speaking). Lo desconocido se ignora."""
        if estado not in ESTADOS or estado == self._estado:
            return
        self._estado = estado
        self.estado.emit(estado)

    def poner_nivel(self, nivel: float) -> None:
        """Nivel de voz 0..1 (el reactor del pecho late con él)."""
        try:
            n = float(nivel)
        except (TypeError, ValueError):
            return
        if math.isfinite(n):
            self.nivel.emit(max(0.0, min(1.0, n)))

    @Slot()
    def listo(self) -> None:
        self._listo = True
        if self._estado != "idle":
            self.estado.emit(self._estado)
        self.conectado.emit()
