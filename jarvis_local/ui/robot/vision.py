"""Punto de conexión para que el robot vea la pantalla (fase futura, con la API de Claude).

Hoy no se captura ni se envía nada: `obtener_vision()` devuelve un proveedor que avisa de
forma accionable. Cuando se active, bastará con implementar `VisionPantalla` (capturar la
pantalla + preguntar a Claude con la clave de `.env`) y devolverlo aquí; el runtime del
robot ya lo guarda en `RobotRuntime.vision`.
"""
from __future__ import annotations

from typing import Protocol


class VisionNoDisponible(RuntimeError):
    """La lectura de pantalla aún no está activada."""


class VisionPantalla(Protocol):
    def describir(self, pregunta: str) -> str:
        """Captura la pantalla y responde `pregunta` sobre lo que se ve."""
        ...


class VisionDesactivada:
    def describir(self, pregunta: str) -> str:
        raise VisionNoDisponible(
            "La lectura de pantalla todavía no está activada: llegará en la fase que conecte "
            "el robot con la API de Claude.")


def obtener_vision() -> VisionPantalla:
    return VisionDesactivada()
