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
from jarvis_local.ui.robot.puente import RobotBridge, normalizar_cursor

log = logging.getLogger(__name__)

TAMANO = (240, 320)
TAMANO_CHAT = (440, 520)     # con la tablet abierta: la cámara se acerca a su pantalla (el chat va en ella)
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


def geometria_al_cerrar(previa: Rect | None, abierta: Rect | None, actual: Rect) -> Rect | None:
    """Al cerrar la tablet el robot vuelve a donde estaba antes de abrirla, salvo que el
    usuario la haya movido mientras tanto (entonces se encoge donde la dejó: devuelve None)."""
    if previa is None or abierta is None or (actual.x, actual.y) != (abierta.x, abierta.y):
        return None
    return previa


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
        self._antes_del_chat: tuple[Rect, Rect] | None = None
        self._pasear = pasear
        self._paseo: Paseo | None = None
        self._pos_puesta: QPoint | None = None
        self._reloj_paseo = QElapsedTimer()
        self._temporizador_paseo = QTimer(self)
        self._temporizador_paseo.setInterval(INTERVALO_PASEO_MS)
        self._temporizador_paseo.timeout.connect(self._pasear_paso)
        self.bridge.arrastrePedido.connect(self.arrastrar)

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

    # ── tablet / chat ────────────────────────────────────────────────────
    def abrir_chat(self) -> None:
        if self.chat_abierto:
            return
        self.chat_abierto = True
        previa = self._rect_actual()
        self._redimensionar(TAMANO_CHAT)
        self.setMask(region_robot(*TAMANO_CHAT))
        self._antes_del_chat = (previa, self._rect_actual())
        self.bridge.chat.emit(True)
        # Para escribir hace falta el foco del teclado (la ventana nace sin activarse).
        self.raise_()
        self.activateWindow()
        self.setFocus()

    def cerrar_chat(self) -> None:
        if not self.chat_abierto:
            return
        self.chat_abierto = False
        self.bridge.chat.emit(False)
        previa, abierta = self._antes_del_chat or (None, None)
        self._antes_del_chat = None
        self._redimensionar(TAMANO, volver_a=geometria_al_cerrar(previa, abierta, self._rect_actual()))
        self.setMask(region_robot(*TAMANO))

    def alternar_chat(self) -> None:
        if self.chat_abierto:
            self.cerrar_chat()
        else:
            self.abrir_chat()

    def _rect_actual(self) -> Rect:
        g = self.geometry()
        return Rect(g.x(), g.y(), g.width(), g.height())

    def _redimensionar(self, tamano: tuple[int, int], *, volver_a: Rect | None = None) -> None:
        nuevo = geometria_ventana(volver_a or self._rect_actual(), self._area(), tamano)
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
        bloqueado = (self.chat_abierto or not self.bridge.escena_lista
                     or self.bridge.estado_actual != "idle"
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
        self._temporizador_paseo.stop()
        pagina = self.page()
        self.setPage(QWebEnginePage(self))  # página temporal del perfil por defecto
        pagina.deleteLater()
        self._perfil.deleteLater()

    def closeEvent(self, evento) -> None:  # noqa: N802 (API Qt)
        self._temporizador.stop()
        self._temporizador_paseo.stop()
        super().closeEvent(evento)
