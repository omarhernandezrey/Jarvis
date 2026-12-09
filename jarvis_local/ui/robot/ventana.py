"""Ventana del robot: transparente, sin marco, siempre encima y fuera de la barra de tareas.

En GNOME Wayland una ventana Wayland nativa no puede pedir "siempre encima": por eso
`preparar_plataforma()` fuerza XWayland (xcb) antes de crear la QApplication.
Límite conocido: ni con xcb queda por encima de un video en pantalla completa de una
app Wayland nativa, y el cursor global solo se conoce cuando pasa por ventanas X11.
"""
from __future__ import annotations

import ctypes.util
import logging
import os
from collections.abc import Callable, MutableMapping

from PySide6.QtCore import QElapsedTimer, QPoint, QRect, Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QCursor, QGuiApplication, QRegion
from PySide6.QtWebChannel import QWebChannel
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile
from PySide6.QtWebEngineWidgets import QWebEngineView

from jarvis_local.ui.robot.esquema import ESQUEMA, HOST, RAIZ_APP, crear_manejador
from jarvis_local.ui.robot.paseo import Paseo, Rect
from jarvis_local.ui.robot.puente import RobotBridge, direccion_al_escritorio, normalizar_cursor

log = logging.getLogger(__name__)

TAMANO = (300, 360)   # encuadre normal: la caja precisa de todas las poses + llama cabe sin tocar el borde
# Con la tablet abierta la ventana ocupa toda la zona útil de la pantalla (ver `abrir_chat`).
CIERRE_MAX_MS = 1800         # tope de espera a que la escena aleje la cámara antes de encoger
MARGEN_PANTALLA = 24
INTERVALO_CURSOR_MS = 50
INTERVALO_PASEO_MS = 33
URL_ESCENA = f"{ESQUEMA.decode()}://{HOST}/index.html"


# Librerías del sistema sin las que Qt no carga el plugin xcb (Ubuntu no las trae por defecto).
LIBS_XCB = {"xcb-cursor": "libxcb-cursor0", "xkbcommon-x11": "libxkbcommon-x11-0",
            "xcb-icccm": "libxcb-icccm4", "xcb-keysyms": "libxcb-keysyms1", "xcb-xkb": "libxcb-xkb1"}


def faltan_libs_xcb() -> list[str]:
    """Paquetes apt que faltan para usar xcb (vacío = se puede)."""
    return [paquete for lib, paquete in LIBS_XCB.items() if ctypes.util.find_library(lib) is None]


def preparar_plataforma(entorno: MutableMapping[str, str] | None = None,
                        faltan: Callable[[], list[str]] = faltan_libs_xcb) -> str | None:
    """En Wayland usa xcb (siempre-encima real). Respeta un QT_QPA_PLATFORM ya puesto."""
    env = os.environ if entorno is None else entorno
    if env.get("QT_QPA_PLATFORM"):
        return env["QT_QPA_PLATFORM"]
    if env.get("WAYLAND_DISPLAY") and env.get("DISPLAY"):
        paquetes = faltan()
        if paquetes:
            log.warning("Faltan librerías para xcb (sudo apt install %s): el robot se abre en "
                        "Wayland y GNOME no lo dejará siempre encima.", " ".join(paquetes))
            return None
        env["QT_QPA_PLATFORM"] = "xcb"
        return "xcb"
    return None


def banderas_ventana() -> Qt.WindowType:
    return (Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool)


def geometria_ventana(actual: Rect, area: Rect, tamano: tuple[int, int]) -> Rect:
    """Nuevo rectángulo de `tamano` con el mismo centro horizontal y el mismo borde
    inferior que `actual` (el robot no salta al abrir/cerrar la tablet), dentro de `area`."""
    w, h = tamano
    x = actual.x + actual.ancho // 2 - w // 2
    y = actual.y + actual.alto - h
    x = min(max(x, area.x), area.x + max(area.ancho - w, 0))
    y = min(max(y, area.y), area.y + max(area.alto - h, 0))
    return Rect(x, y, w, h)


def desplazamiento_centros(pequena: Rect, grande: Rect) -> tuple[int, int]:
    """Centro de la ventana pequeña menos el de la grande, en píxeles de pantalla (y hacia
    abajo). La escena lo usa para dejar al robot quieto al cambiar el tamaño de la ventana."""
    return ((pequena.x + pequena.ancho // 2) - (grande.x + grande.ancho // 2),
            (pequena.y + pequena.alto // 2) - (grande.y + grande.alto // 2))


def region_robot(ancho: int, alto: int) -> QRegion:
    """Zona de la ventana que recibe el ratón: TODO el rectángulo.

    `setMask` recorta también el dibujo, no solo la entrada: la elipse de antes cortaba las
    manos y la tablet, que salen por los lados en varias poses. Qt no tiene una región de
    entrada distinta de la de dibujo, y la escena no reporta zonas transparentes, así que la
    única forma segura de no mutilar al robot es un rectángulo que lo contenga entero. La
    escena encuadra la caja de todas sus poses dentro de este rectángulo (con holgura)."""
    return QRegion(QRect(0, 0, ancho, alto))


class _Pagina(QWebEnginePage):
    """Lleva los mensajes de consola de la escena al log de Python."""

    def javaScriptConsoleMessage(self, nivel, mensaje, linea, origen):  # noqa: N802 (API Qt)
        if nivel == QWebEnginePage.JavaScriptConsoleMessageLevel.ErrorMessageLevel:
            log.error("escena: %s (%s:%s)", mensaje, origen, linea)
        else:
            log.info("escena: %s", mensaje)


class RobotWindow(QWebEngineView):
    def __init__(self, bridge: RobotBridge | None = None, *, pasear: bool = True) -> None:
        super().__init__()
        if not (RAIZ_APP / "index.html").is_file():
            raise FileNotFoundError(
                f"Falta la escena del robot en {RAIZ_APP}. Compílala con: cd robot_web && npm ci && npm run build")
        self.bridge = bridge or RobotBridge(self)
        self.setWindowFlags(banderas_ventana())
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setWindowTitle("Jarvis")
        self.resize(*TAMANO)

        self._perfil = QWebEngineProfile(self)  # sin nombre = sin disco (off-the-record)
        self._manejador = crear_manejador(RAIZ_APP)
        self._perfil.installUrlSchemeHandler(ESQUEMA, self._manejador)
        pagina = _Pagina(self._perfil, self)
        pagina.setBackgroundColor(QColor(Qt.GlobalColor.transparent))
        self._canal = QWebChannel(pagina)
        self._canal.registerObject("robot", self.bridge)
        pagina.setWebChannel(self._canal)
        self.setPage(pagina)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)

        self._ultimo_cursor: QPoint | None = None
        self._temporizador = QTimer(self)
        self._temporizador.setInterval(INTERVALO_CURSOR_MS)
        self._temporizador.timeout.connect(self._seguir_cursor)

        self.chat_abierto = False
        self._antes_del_chat: Rect | None = None   # ventana pequeña antes de abrir la tablet
        self._zona: tuple[int, int, int, int] | None = None  # rectángulo del robot (px de la ventana)
        self._volver_a: Rect | None = None  # destino del cierre, fijado en cerrar_chat
        self._cerrando = False        # la cámara se está alejando; la ventana aún es la grande
        self._temporizador_cierre = QTimer(self)
        self._temporizador_cierre.setSingleShot(True)
        self._temporizador_cierre.timeout.connect(self._encoger)
        self.bridge.alejadoListo.connect(self._encoger)
        self._pasear = pasear
        self._paseo: Paseo | None = None
        self._pos_puesta: QPoint | None = None
        self._reloj_paseo = QElapsedTimer()
        self._temporizador_paseo = QTimer(self)
        self._temporizador_paseo.setInterval(INTERVALO_PASEO_MS)
        self._temporizador_paseo.timeout.connect(self._pasear_paso)
        self.bridge.arrastrePedido.connect(self.arrastrar)
        self.bridge.zonaRobot.connect(self._poner_zona)

    def arrancar(self) -> None:
        self._colocar_en_esquina()
        self.setMask(region_robot(self.width(), self.height()))
        self.load(QUrl(URL_ESCENA))
        self.show()
        self._temporizador.start()
        if self._pasear:
            self._paseo = Paseo(self._area(), (self.width(), self.height()), (self.x(), self.y()))
            self._pos_puesta = self.pos()
            self._reloj_paseo.start()
            self._temporizador_paseo.start()

    def _area(self) -> Rect:
        pantalla = self.screen() or QGuiApplication.primaryScreen()
        if pantalla is None:
            return Rect(self.x(), self.y(), self.width(), self.height())
        g = pantalla.availableGeometry()
        m = MARGEN_PANTALLA
        return Rect(g.x() + m, g.y() + m, g.width() - 2 * m, g.height() - 2 * m)

    def _area_completa(self) -> Rect:
        """Toda la zona útil de la pantalla (sin márgenes): el chat grande debe verse entero."""
        pantalla = self.screen() or QGuiApplication.primaryScreen()
        if pantalla is None:
            return Rect(self.x(), self.y(), self.width(), self.height())
        g = pantalla.availableGeometry()
        return Rect(g.x(), g.y(), g.width(), g.height())

    # ── tablet / chat ────────────────────────────────────────────────────
    def abrir_chat(self) -> None:
        """Con la tablet grande la ventana ocupa TODA la zona útil de la pantalla (transparente y
        que deja pasar el ratón fuera del robot): el robot se arrastra dentro de la escena y solo
        el borde de la pantalla puede recortarlo, nunca el de una ventana invisible."""
        if self.chat_abierto:
            return
        self.chat_abierto = True
        if self._cerrando:
            # Se reabre mientras la cámara se alejaba: la ventana sigue siendo la grande.
            self._cancelar_cierre()
            self.bridge.chat.emit(True)
            self._dar_foco()
            return
        previa = self._rect_actual()
        destino = self._area_completa()
        # La escena sabe cómo era la ventana pequeña ANTES del cambio de tamaño (compensa la cámara).
        self.bridge.encuadre.emit(previa.ancho, previa.alto, *desplazamiento_centros(previa, destino))
        self._redimensionar((destino.ancho, destino.alto), destino=destino)
        real = self._rect_actual()
        if real != destino:
            self.bridge.encuadre.emit(previa.ancho, previa.alto, *desplazamiento_centros(previa, real))
        self._zona = None
        self.setMask(region_robot(real.ancho, real.alto))
        self._antes_del_chat = previa
        self.bridge.chat.emit(True)
        self._dar_foco()

    def _poner_zona(self, x: int, y: int, ancho: int, alto: int) -> None:
        """La escena dice dónde está el robot: fuera de ese rectángulo el ratón atraviesa la ventana."""
        if not (self.chat_abierto or self._cerrando):
            return
        x0, y0 = max(x, 0), max(y, 0)
        x1, y1 = min(x + ancho, self.width()), min(y + alto, self.height())
        if ancho <= 0 or x1 <= x0 or y1 <= y0:
            self._zona = None
            self.setMask(region_robot(self.width(), self.height()))
            return
        self._zona = (x0, y0, x1 - x0, y1 - y0)
        self.setMask(QRegion(QRect(*self._zona)))

    def _dar_foco(self) -> None:
        # Para escribir hace falta el foco del teclado (la ventana nace sin activarse).
        self.raise_()
        self.activateWindow()
        self.setFocus()

    def cerrar_chat(self) -> None:
        """Cierra el chat sin cortar al robot: la cámara se aleja con la ventana aún grande y
        SOLO cuando la escena avisa (`alejado`, o tras `CIERRE_MAX_MS`) se encoge la ventana,
        donde esté el robot en ese momento (puede haberlo arrastrado por la pantalla)."""
        if not self.chat_abierto:
            return
        self.chat_abierto = False
        self._cerrando = True
        grande = self._rect_actual()
        if self._zona is not None:
            zx, zy, zw, zh = self._zona
            referencia = Rect(grande.x + zx, grande.y + zy, zw, zh)
        else:
            referencia = self._antes_del_chat or grande
        destino = geometria_ventana(referencia, self._area(), TAMANO)
        self._volver_a = destino
        self.bridge.encuadre.emit(destino.ancho, destino.alto, *desplazamiento_centros(destino, grande))
        self.bridge.chat.emit(False)
        self._temporizador_cierre.start(CIERRE_MAX_MS)

    def _cancelar_cierre(self) -> None:
        self._cerrando = False
        self._volver_a = None
        self._temporizador_cierre.stop()

    def _encoger(self) -> None:
        if not self._cerrando:
            return
        volver_a = self._volver_a
        self._cancelar_cierre()
        self._antes_del_chat = None
        self._zona = None
        self._redimensionar(TAMANO, destino=volver_a)
        self.setMask(region_robot(*TAMANO))

    def alternar_chat(self) -> None:
        if self.chat_abierto:
            self.cerrar_chat()
        else:
            self.abrir_chat()

    def _rect_actual(self) -> Rect:
        g = self.geometry()
        return Rect(g.x(), g.y(), g.width(), g.height())

    def _redimensionar(self, tamano: tuple[int, int], *, volver_a: Rect | None = None,
                       destino: Rect | None = None) -> None:
        nuevo = destino or geometria_ventana(volver_a or self._rect_actual(), self._area(), tamano)
        self.setGeometry(nuevo.x, nuevo.y, nuevo.ancho, nuevo.alto)
        self._pos_puesta = self.pos()
        if self._paseo is not None:
            self._paseo.cambiar_area(self._area(), tamano)
            self._paseo.reubicar(nuevo.x, nuevo.y)

    # ── arrastre y paseo ─────────────────────────────────────────────────
    def arrastrar(self) -> None:
        """La escena detectó que el usuario arrastra al robot: lo mueve el gestor de ventanas."""
        manija = self.windowHandle()
        if manija is None or not manija.startSystemMove():
            log.info("El gestor de ventanas no permite mover el robot arrastrándolo")

    def _pasear_paso(self) -> None:
        if self._paseo is None:
            return
        dt = self._reloj_paseo.restart() / 1000
        # El usuario lo movió (arrastre): se respeta el sitio nuevo.
        if self._pos_puesta is not None and self.pos() != self._pos_puesta:
            self._paseo.reubicar(self.x(), self.y())
            self._pos_puesta = self.pos()
        bloqueado = (self.chat_abierto or self._cerrando or not self.bridge.escena_lista
                     or self.bridge.estado_actual != "idle" or self.bridge.dormido_actual
                     or QGuiApplication.mouseButtons() != Qt.MouseButton.NoButton)
        paso = self._paseo.paso(dt, bloqueado=bloqueado)
        if (paso.x, paso.y) != (self.x(), self.y()):
            self.move(paso.x, paso.y)
            self._pos_puesta = self.pos()
        self.bridge.poner_vuelo(paso.vx, paso.vy)

    def _colocar_en_esquina(self) -> None:
        pantalla = QGuiApplication.primaryScreen()
        if pantalla is None:
            return
        g = pantalla.availableGeometry()
        self.move(g.right() - self.width() - MARGEN_PANTALLA, g.bottom() - self.height() - MARGEN_PANTALLA)

    def _actualizar_mirada_escritorio(self) -> None:
        """Hacia dónde está el escritorio desde donde está la ventana (centro de la zona útil de
        SU pantalla): la escena lo usa al observar la pantalla. El puente no repite lo igual."""
        pantalla = self.screen() or QGuiApplication.primaryScreen()
        if pantalla is None:
            return
        g = pantalla.availableGeometry()
        centro = self.frameGeometry().center()
        x, y = direccion_al_escritorio((centro.x(), centro.y()), (g.x(), g.y(), g.width(), g.height()))
        self.bridge.poner_mirada_escritorio(x, y)

    def _seguir_cursor(self) -> None:
        if not self.bridge.escena_lista:
            return
        self._actualizar_mirada_escritorio()
        pos = QCursor.pos()
        if pos == self._ultimo_cursor:
            return  # quieto: la mirada vuelve sola a su reposo
        self._ultimo_cursor = pos
        pantalla = QGuiApplication.screenAt(pos) or QGuiApplication.primaryScreen()
        if pantalla is None:
            return
        g = pantalla.geometry()
        centro = self.frameGeometry().center()
        x, y = normalizar_cursor((pos.x(), pos.y()), (centro.x(), centro.y()),
                                 (g.x(), g.y(), g.width(), g.height()))
        self.bridge.poner_cursor(x, y)

    def _parar_temporizadores(self) -> None:
        for t in (self._temporizador, self._temporizador_paseo, self._temporizador_cierre):
            t.stop()

    def cerrar(self) -> None:
        """Libera la página antes que su perfil (si no, Qt avisa "Release of profile
        requested but WebEnginePage still not deleted")."""
        self._parar_temporizadores()
        pagina = self.page()
        self.setPage(QWebEnginePage(self))  # página temporal del perfil por defecto
        pagina.deleteLater()
        self._perfil.deleteLater()

    def closeEvent(self, evento) -> None:  # noqa: N802 (API Qt)
        self._parar_temporizadores()
        super().closeEvent(evento)
