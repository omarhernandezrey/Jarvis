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

from PySide6.QtCore import QPoint, Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QCursor, QGuiApplication
from PySide6.QtWebChannel import QWebChannel
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile
from PySide6.QtWebEngineWidgets import QWebEngineView

from jarvis_local.ui.robot.esquema import ESQUEMA, HOST, RAIZ_APP, crear_manejador
from jarvis_local.ui.robot.puente import RobotBridge, normalizar_cursor

log = logging.getLogger(__name__)

TAMANO = (240, 320)
MARGEN_PANTALLA = 24
INTERVALO_CURSOR_MS = 50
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


class _Pagina(QWebEnginePage):
    """Lleva los mensajes de consola de la escena al log de Python."""

    def javaScriptConsoleMessage(self, nivel, mensaje, linea, origen):  # noqa: N802 (API Qt)
        if nivel == QWebEnginePage.JavaScriptConsoleMessageLevel.ErrorMessageLevel:
            log.error("escena: %s (%s:%s)", mensaje, origen, linea)
        else:
            log.info("escena: %s", mensaje)


class RobotWindow(QWebEngineView):
    def __init__(self, bridge: RobotBridge | None = None) -> None:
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

    def arrancar(self) -> None:
        self._colocar_en_esquina()
        self.load(QUrl(URL_ESCENA))
        self.show()
        self._temporizador.start()

    def _colocar_en_esquina(self) -> None:
        pantalla = QGuiApplication.primaryScreen()
        if pantalla is None:
            return
        g = pantalla.availableGeometry()
        self.move(g.right() - self.width() - MARGEN_PANTALLA, g.bottom() - self.height() - MARGEN_PANTALLA)

    def _seguir_cursor(self) -> None:
        if not self.bridge.escena_lista:
            return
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
        self.bridge.cursor.emit(x, y)

    def cerrar(self) -> None:
        """Libera la página antes que su perfil (si no, Qt avisa "Release of profile
        requested but WebEnginePage still not deleted")."""
        self._temporizador.stop()
        pagina = self.page()
        self.setPage(QWebEnginePage(self))  # página temporal del perfil por defecto
        pagina.deleteLater()
        self._perfil.deleteLater()

    def closeEvent(self, evento) -> None:  # noqa: N802 (API Qt)
        self._temporizador.stop()
        super().closeEvent(evento)
