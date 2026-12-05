"""Visión de pantalla del robot, bajo demanda, con la API de Claude.

Jarvis NO vigila la pantalla: solo mira cuando el usuario se lo pide ("¿qué ves en mi
pantalla?"). Entonces captura por xdg-desktop-portal a un archivo temporal que se borra
siempre, reescala a 1568 px de lado largo como máximo, la envía como JPEG (calidad 85) a
Anthropic con la pregunta y devuelve el texto. La captura solo sale del equipo en ese
momento; no se guarda en disco ni se reenvía.

Los fallos (captura, red, key, crédito) se convierten en `VisionNoDisponible` con un
mensaje accionable: nunca se inventa una descripción. El runtime del robot guarda el
proveedor en `RobotRuntime.vision`; `VisionClaude` acepta capturador y cliente inyectables
para probarlo sin red ni portal.
"""
from __future__ import annotations

import base64
import io
import os
import tempfile
from collections.abc import Callable
from typing import Protocol

from jarvis_local.logging_config import get_logger

logger = get_logger(__name__)

LADO_MAXIMO = 1568
CALIDAD_JPEG = 85
PREGUNTA_POR_DEFECTO = "¿Qué hay en mi pantalla?"

SISTEMA = (
    "Eres JARVIS y estás viendo una captura de la pantalla del usuario. Responde en "
    "español, de forma breve y directa, describiendo lo que realmente se ve y "
    "contestando a su pregunta. Si hay un error o texto relevante, léelo. Ignora el "
    "pequeño robot flotante llamado JARVIS: es tu propia interfaz, no parte de lo que "
    "el usuario tiene abierto. No inventes lo que no se vea. Si tu respuesta señala una "
    "zona concreta (un error, un texto, una ventana, un botón), DEBES terminar con una "
    "última línea exacta `[zona: x0,y0,x1,y1]` con la caja de esa zona en fracciones de 0 "
    "a 1 de la imagen (origen arriba a la izquierda, x0<x1, y0<y1), por ejemplo "
    "`[zona: 0.10,0.40,0.60,0.55]`. Si no aplica, no la pongas."
)

# Gancho de la zona señalada (Fase 7): lo instala el runtime del robot y recibe
# (zona, bytes de la captura original). Nunca debe tumbar la lectura de pantalla.
_zona_hook: Callable[[object, bytes], None] | None = None


class VisionNoDisponible(RuntimeError):
    """La lectura de pantalla no está disponible (con la causa y qué hacer)."""


class VisionPantalla(Protocol):
    def describir(self, pregunta: str) -> str:
        """Captura la pantalla y responde `pregunta` sobre lo que se ve."""
        ...


class VisionDesactivada:
    def __init__(self, motivo: str = "") -> None:
        self.motivo = motivo or (
            "La lectura de pantalla necesita la API de Claude: configura "
            "anthropic.api_key en secrets.yaml.")

    def describir(self, pregunta: str) -> str:
        raise VisionNoDisponible(self.motivo)


def capturar_pantalla() -> bytes:
    """Captura la pantalla (PNG) por el portal, sin dejar rastro en disco."""
    from jarvis_local.tools.desktop_actions import _screenshot_via_portal

    with tempfile.TemporaryDirectory(prefix="jarvis_vision_") as tmp:
        ruta = os.path.join(tmp, "captura.png")
        _screenshot_via_portal(ruta)
        with open(ruta, "rb") as f:
            return f.read()


def preparar_imagen(datos: bytes) -> tuple[str, str]:
    """Reescala (lado largo <= 1568) y codifica a JPEG -> (base64, media_type)."""
    from PIL import Image

    with Image.open(io.BytesIO(datos)) as img:
        img = img.convert("RGB")
        if max(img.size) > LADO_MAXIMO:
            img.thumbnail((LADO_MAXIMO, LADO_MAXIMO), Image.Resampling.LANCZOS)
        salida = io.BytesIO()
        img.save(salida, format="JPEG", quality=CALIDAD_JPEG)
    return base64.standard_b64encode(salida.getvalue()).decode("ascii"), "image/jpeg"


class VisionClaude:
    def __init__(self, cliente, capturador: Callable[[], bytes] = capturar_pantalla) -> None:
        self._cliente = cliente
        self._capturador = capturador

    def describir(self, pregunta: str) -> str:
        try:
            datos = self._capturador()
        except OSError as e:
            raise VisionNoDisponible(
                f"No pude capturar la pantalla ({e}). Comprueba que el portal de "
                "escritorio (xdg-desktop-portal) esté activo en la sesión.") from e
        return self.describir_datos(datos, pregunta)

    def describir_datos(self, datos: bytes, pregunta: str, señalar: bool = True) -> str:
        """Como `describir` pero sobre una captura ya hecha (la visión continua la reutiliza)."""
        from jarvis_local.ollama_client.claude import ClaudeError
        from jarvis_local.ui.robot.zona import extraer_zona

        pregunta = (pregunta or "").strip() or PREGUNTA_POR_DEFECTO
        try:
            imagen, media_type = preparar_imagen(datos)
        except Exception as e:  # PIL: imagen corrupta / formato desconocido
            raise VisionNoDisponible(f"La captura no se pudo procesar: {e}") from e
        try:
            texto = self._cliente.preguntar_con_imagen(
                imagen, media_type, pregunta, SISTEMA)
        except ClaudeError as e:
            if e.sin_credito_o_key:
                raise VisionNoDisponible(
                    "Claude rechazó la petición: revisa anthropic.api_key en "
                    "secrets.yaml o el crédito de la cuenta de Anthropic.") from e
            raise VisionNoDisponible(
                f"No pude consultar a Claude para ver la pantalla: {e}") from e
        texto, zona = extraer_zona(texto or "")
        if not texto:
            raise VisionNoDisponible("Claude no devolvió ninguna descripción de la pantalla.")
        if señalar and zona is not None and _zona_hook is not None:
            try:
                _zona_hook(zona, datos)
            except Exception:  # la vista nunca tumba la lectura
                logger.exception("No se pudo señalar la zona de la pantalla")
        return texto


def obtener_vision() -> VisionPantalla:
    from jarvis_local.config import get_config
    from jarvis_local.ollama_client.claude import ClaudeClient, leer_api_key

    cliente = ClaudeClient.desde_config()
    if cliente is None and os.environ.get("JARVIS_NO_CLAUDE", "").strip() in ("", "0"):
        # `claude.enabled: false` apaga el chat en la nube, pero la visión es una
        # petición explícita del usuario: basta con tener la key.
        clave = leer_api_key()
        if clave:
            cliente = ClaudeClient(clave, get_config().get("claude") or {})
    if cliente is None:
        return VisionDesactivada()
    return VisionClaude(cliente)
