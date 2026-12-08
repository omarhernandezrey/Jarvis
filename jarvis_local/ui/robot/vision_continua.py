"""Visión continua OPCIONAL del robot (Fase 7), apagada por defecto (`vision.continua: false`).

Cada `intervalo` segundos captura la pantalla EN LOCAL y calcula un hash perceptual simple
(average hash 8x8). Solo si cambió (distancia de Hamming > umbral) pregunta a Claude, que
cuesta. Respeta el presupuesto de Claude (`claude_usage.excedido`): al agotarse se detiene
y no vuelve a capturar. Reloj (`esperar`), capturador, cliente de visión y presupuesto son
inyectables, así que `tick()` se prueba sin hilos, red ni portal.
"""
from __future__ import annotations

import io
import threading
from collections.abc import Callable

from jarvis_local.logging_config import get_logger

logger = get_logger(__name__)

INTERVALO_MINIMO_S = 5.0
INTERVALO_DEFECTO_S = 30.0
UMBRAL_CAMBIO = 6  # bits de 64 que deben cambiar para contar como "otra pantalla"
PREGUNTA = "Resume en una frase qué hay ahora en la pantalla."


def hash_perceptual(datos: bytes) -> int:
    """Average hash de 64 bits: miniatura 8x8 en grises, cada bit = pixel > media."""
    from PIL import Image

    with Image.open(io.BytesIO(datos)) as img:
        pix = list(img.convert("L").resize((8, 8), Image.Resampling.BILINEAR).tobytes())
    media = sum(pix) / len(pix)
    return sum(1 << i for i, p in enumerate(pix) if p > media)


def distancia(a: int, b: int) -> int:
    return (a ^ b).bit_count()


def cargar_config(cfg: object) -> dict:
    """`vision` de config.yaml -> {continua: bool, intervalo: float>=5}. Valores raros = defecto."""
    cfg = cfg if isinstance(cfg, dict) else {}
    try:
        intervalo = float(cfg.get("continua_intervalo_s", INTERVALO_DEFECTO_S))
    except (TypeError, ValueError):
        intervalo = INTERVALO_DEFECTO_S
    if intervalo != intervalo:  # NaN
        intervalo = INTERVALO_DEFECTO_S
    return {"continua": cfg.get("continua") is True, "intervalo": max(INTERVALO_MINIMO_S, intervalo)}


class VisionContinua:
    """`vision` necesita `describir_datos(datos, pregunta, señalar=False)` (VisionClaude)."""

    def __init__(self, vision, capturador: Callable[[], bytes], *, intervalo: float,
                 presupuesto_excedido: Callable[[], str],
                 al_describir: Callable[[str], None] | None = None,
                 al_observar: Callable[[bool], None] | None = None,
                 esperar: Callable[[float], bool] | None = None) -> None:
        self._vision = vision
        self._capturador = capturador
        self._intervalo = max(INTERVALO_MINIMO_S, float(intervalo))
        self._excedido = presupuesto_excedido
        self._al_describir = al_describir
        self._al_observar = al_observar    # True al empezar a capturar/analizar, False al acabar (F7)
        self._parar = threading.Event()
        self._esperar = esperar or self._parar.wait  # True = hay que parar
        self._ultimo: int | None = None
        self._hilo: threading.Thread | None = None
        self.detenida_por = ""
        self.ultima_descripcion = ""

    def tick(self) -> bool:
        """Una vuelta. Devuelve si preguntó a Claude. Con el presupuesto agotado se detiene."""
        if self._excedido():
            self.detenida_por = "presupuesto"
            self._parar.set()
            logger.warning("Visión continua detenida: presupuesto de Claude agotado")
            return False
        self._observar(True)
        try:
            return self._vuelta()
        finally:
            self._observar(False)

    def _observar(self, activo: bool) -> None:
        """El robot se muestra observando mientras captura y consulta (nunca rompe la visión)."""
        if self._al_observar is None:
            return
        try:
            self._al_observar(activo)
        except Exception:
            logger.exception("Visión continua: fallo al avisar de la observación")

    def _vuelta(self) -> bool:
        try:
            datos = self._capturador()
            actual = hash_perceptual(datos)
        except Exception as e:  # portal caído / imagen corrupta: se reintenta en la próxima vuelta
            logger.warning("Visión continua: no se pudo capturar (%s)", e)
            return False
        if self._ultimo is not None and distancia(actual, self._ultimo) <= UMBRAL_CAMBIO:
            return False
        self._ultimo = actual
        try:
            texto = self._vision.describir_datos(datos, PREGUNTA, señalar=False)
        except Exception as e:
            logger.warning("Visión continua: Claude no respondió (%s)", e)
            return False
        self.ultima_descripcion = texto
        if self._al_describir is not None:
            try:
                self._al_describir(texto)
            except Exception:
                logger.exception("Visión continua: fallo al entregar la descripción")
        return True

    def _bucle(self) -> None:
        while not self._parar.is_set():
            self.tick()
            if self._parar.is_set() or self._esperar(self._intervalo):
                break

    def iniciar(self) -> None:
        if self._hilo is not None and self._hilo.is_alive():
            return
        self._parar.clear()
        self.detenida_por = ""
        self._hilo = threading.Thread(target=self._bucle, name="vision-continua", daemon=True)
        self._hilo.start()

    def detener(self) -> None:
        self._parar.set()
        if self._hilo is not None:
            self._hilo.join(timeout=2.0)
            self._hilo = None
