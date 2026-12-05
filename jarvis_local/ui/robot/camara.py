"""Cámara opcional (Fase 6): detecta tu cara en local para que el robot te mire.

Apagada por defecto (`vision.camara: false`): privacidad. Sin nube, sin guardar
fotogramas; solo se conserva la posición normalizada de la cara. Si falta `cv2` o la
cámara, `CamaraNoDisponible` trae un mensaje accionable y el robot sigue con el cursor.
"""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable

log = logging.getLogger(__name__)

AUSENCIA_SALUDO_S = 300.0   # más de 5 min fuera -> "bienvenido de vuelta"
AUSENCIA_CONFIRMA_S = 5.0   # sin cara tanto tiempo = te fuiste (evita parpadeos)
FPS = 3.0


class CamaraNoDisponible(RuntimeError):
    """No hay cámara o falta OpenCV; el mensaje dice qué hacer."""


def mirada_desde_cara(cx: float, cy: float, ancho: int, alto: int) -> tuple[float, float]:
    """Centro de la cara en píxeles -> mirada en [-1, 1]. X espejada (como un espejo:
    si estás a tu derecha en la imagen, el robot mira hacia ese lado de la pantalla)."""
    if ancho <= 0 or alto <= 0:
        raise ValueError("tamaño de imagen inválido")
    x = -((cx / ancho) * 2 - 1)
    y = -((cy / alto) * 2 - 1)
    return max(-1.0, min(1.0, x)), max(-1.0, min(1.0, y))


class SeguidorPresencia:
    """Detecta ausencia y regreso con reloj inyectable. `ver(True/False)` devuelve
    "regreso" una sola vez cuando vuelves tras una ausencia larga, "ausente" al irte."""

    def __init__(self, reloj: Callable[[], float] = time.monotonic, *,
                 saludo_tras_s: float = AUSENCIA_SALUDO_S,
                 confirma_s: float = AUSENCIA_CONFIRMA_S) -> None:
        self._reloj, self._saludo, self._confirma = reloj, saludo_tras_s, confirma_s
        self._visto = reloj()
        self._ausente_desde: float | None = None
        self._ausente = False

    def ver(self, hay_cara: bool) -> str | None:
        ahora = self._reloj()
        if hay_cara:
            evento = None
            desde = ahora if self._ausente_desde is None else self._ausente_desde
            if self._ausente and (ahora - desde) >= self._saludo:
                evento = "regreso"
            self._visto, self._ausente, self._ausente_desde = ahora, False, None
            return evento
        if not self._ausente and ahora - self._visto >= self._confirma:
            self._ausente, self._ausente_desde = True, self._visto
            return "ausente"
        return None


def _cargar_cv2():
    try:
        import cv2
    except ImportError as exc:
        raise CamaraNoDisponible(
            "Falta OpenCV para la cámara. Instálalo con: pip install opencv-python-headless") from exc
    return cv2


class CamaraCaras:
    """Hilo de baja frecuencia (3 fps). `al_mirar(x, y)` recibe la mirada normalizada;
    `al_evento("regreso"|"ausente")` los cambios de presencia. `abrir` y `detector`
    son inyectables para los tests."""

    def __init__(self, al_mirar: Callable[[float, float], None],
                 al_evento: Callable[[str], None], *, indice: int = 0,
                 abrir: Callable[[int], object] | None = None,
                 detector: Callable[[object], tuple[float, float, int, int] | None] | None = None,
                 reloj: Callable[[], float] = time.monotonic) -> None:
        self._al_mirar, self._al_evento, self._indice = al_mirar, al_evento, indice
        self._abrir, self._detector = abrir, detector
        self._seguidor = SeguidorPresencia(reloj)
        self._parar = threading.Event()
        self._hilo: threading.Thread | None = None

    def iniciar(self) -> None:
        cap = self._abrir_camara()
        self._hilo = threading.Thread(target=self._bucle, args=(cap,), name="camara-caras", daemon=True)
        self._hilo.start()

    def detener(self) -> None:
        self._parar.set()
        if self._hilo is not None:
            self._hilo.join(timeout=2)

    def _abrir_camara(self):
        if self._abrir is not None:
            return self._abrir(self._indice)
        cv2 = _cargar_cv2()
        cap = cv2.VideoCapture(self._indice)
        if not cap.isOpened():
            raise CamaraNoDisponible(
                f"No se pudo abrir la cámara {self._indice}. Revisa que no la use otra app "
                "y que tengas permiso sobre /dev/video*.")
        return cap

    def _detectar(self):
        if self._detector is not None:
            return self._detector
        cv2 = _cargar_cv2()
        clasificador = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")

        def detectar(frame):
            gris = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            caras = clasificador.detectMultiScale(gris, 1.2, 5, minSize=(60, 60))
            if len(caras) == 0:
                return None
            x, y, w, h = max(caras, key=lambda c: c[2] * c[3])
            alto, ancho = gris.shape[:2]
            return x + w / 2, y + h / 2, ancho, alto
        return detectar

    def _bucle(self, cap) -> None:
        try:
            detectar = self._detectar()
            while not self._parar.is_set():
                ok, frame = cap.read()
                cara = detectar(frame) if ok else None
                if cara is not None:
                    self._al_mirar(*mirada_desde_cara(*cara))
                evento = self._seguidor.ver(cara is not None)
                if evento:
                    self._al_evento(evento)
                self._parar.wait(1.0 / FPS)
        except Exception:  # la cámara es un extra: nunca tumba el robot
            log.exception("La cámara se detuvo")
        finally:
            try:
                cap.release()
            except Exception:
                log.debug("release de la cámara falló", exc_info=True)
