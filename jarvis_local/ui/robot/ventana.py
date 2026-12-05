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

TAMANO = (300, 360)   # encuadre normal: la caja precisa de todas las poses + llama cabe sin tocar el borde
# Con la tablet abierta: primer plano (la pantalla de la tablet ocupa ~70% del ancho: ~390 px).
# Alto 680 + 2 * MARGEN_PANTALLA (24) = 728: cabe en 1366x768 con la barra superior de GNOME (~32 px).
TAMANO_CHAT = (840, 680)
CIERRE_MAX_MS = 1800         # tope de espera a que la escena aleje la cámara antes de encoger
MARGEN_PANTALLA = 24
INTERVALO_CURSOR_MS = 50
INTERVALO_PASEO_MS = 33
INTERVALO_DENTRO_MS = 30
INTERVALO_DESLIZE_MS = 16
DESLIZE_MS = 550      # lo que tarda la ventana en ir al centro (o a volver) con el zoom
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


def geometria_centrada(area: Rect, tamano: tuple[int, int]) -> Rect:
    """Rectángulo de `tamano` centrado en `area` (y recortado a ella si no cabe)."""
    w, h = tamano
    x = area.x + (area.ancho - w) // 2
    y = area.y + (area.alto - h) // 2
    return Rect(min(max(x, area.x), area.x + max(area.ancho - w, 0)),
                min(max(y, area.y), area.y + max(area.alto - h, 0)), w, h)


def mantener_dentro(actual: Rect, area: Rect) -> Rect:
    """`actual` desplazado lo justo para quedar entero dentro de `area` (mismo tamaño)."""
    x = min(max(actual.x, area.x), area.x + max(area.ancho - actual.ancho, 0))
    y = min(max(actual.y, area.y), area.y + max(area.alto - actual.alto, 0))
    return Rect(x, y, actual.ancho, actual.alto)


def punto_deslizado(desde: Rect, hasta: Rect, t: float) -> tuple[int, int]:
    """Posición de la ventana a mitad de camino entre `desde` y `hasta` (t 0..1, suavizado)."""
    t = min(max(t, 0.0), 1.0)
    k = t * t * (3 - 2 * t)
    return (round(desde.x + (hasta.x - desde.x) * k), round(desde.y + (hasta.y - desde.y) * k))


def desplazamiento_centros(pequena: Rect, grande: Rect) -> tuple[int, int]:
    """Centro de la ventana pequeña menos el de la grande, en píxeles de pantalla (y hacia
    abajo). La escena lo usa para dejar al robot quieto al cambiar el tamaño de la ventana."""
    return ((pequena.x + pequena.ancho // 2) - (grande.x + grande.ancho // 2),
            (pequena.y + pequena.alto // 2) - (grande.y + grande.alto // 2))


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
        self._deslize: tuple[Rect, Rect] | None = None   # (desde, hasta) mientras la ventana se desliza
        self._reloj_deslize = QElapsedTimer()
        self._pos_deslize: QPoint | None = None
        self._temporizador_deslize = QTimer(self)
        self._temporizador_deslize.setInterval(INTERVALO_DESLIZE_MS)
        self._temporizador_deslize.timeout.connect(self._deslizar_paso)
        self._temporizador_dentro = QTimer(self)
        self._temporizador_dentro.setInterval(INTERVALO_DENTRO_MS)
        self._temporizador_dentro.timeout.connect(self._vigilar_chat)
        self._temporizador_dentro.start()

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

    def _vigilar_chat(self) -> None:
        """Con la tablet grande abierta (o cerrándose) la ventana no puede quedar cortada
        por arriba, abajo ni los lados, tampoco al arrastrarla."""
        if not (self.chat_abierto or self._cerrando):
            return
        actual = self._rect_actual()
        dentro = mantener_dentro(actual, self._area_completa())
        if dentro != actual:
            self.move(dentro.x, dentro.y)
            self._pos_puesta = self.pos()

    def _deslizar_a(self, destino: Rect) -> None:
        """La ventana (ya con su tamaño final) se desliza hasta `destino`: el robot, que va
        dentro, cruza la pantalla con ella en vez de teletransportarse."""
        self._detener_deslize()
        self._deslize = (self._rect_actual(), destino)
        self._pos_deslize = self.pos()
        self._reloj_deslize.start()
        self._temporizador_deslize.start()

    def _detener_deslize(self) -> None:
        self._temporizador_deslize.stop()
        self._deslize = None
        self._pos_deslize = None

    def _terminar_deslize(self) -> None:
        """Salta al final del deslizamiento (si lo hay)."""
        if self._deslize is None:
            return
        hasta = self._deslize[1]
        self._detener_deslize()
        self.move(hasta.x, hasta.y)
        self._pos_puesta = self.pos()
        self._llegada(hasta)

    def _llegada(self, rect: Rect) -> None:
        """Con la tablet abierta, el sitio al que llegó la ventana es el «abierto» de referencia."""
        if self._antes_del_chat is not None and self.chat_abierto:
            self._antes_del_chat = (self._antes_del_chat[0], rect)

    def _deslizar_paso(self) -> None:
        if self._deslize is None:
            self._temporizador_deslize.stop()
            return
        # El usuario agarró o movió la ventana: se respeta su sitio y se deja de deslizar.
        if self._pos_deslize is not None and self.pos() != self._pos_deslize:
            self._detener_deslize()
            self._llegada(self._rect_actual())
            return
        desde, hasta = self._deslize
        t = self._reloj_deslize.elapsed() / DESLIZE_MS
        if t >= 1:
            self._terminar_deslize()
            return
        x, y = punto_deslizado(desde, hasta, t)
        self.move(x, y)
        self._pos_deslize = self.pos()
        self._pos_puesta = self.pos()

    # ── tablet / chat ────────────────────────────────────────────────────
    def abrir_chat(self) -> None:
        if self.chat_abierto:
            return
        self.chat_abierto = True
        if self._cerrando:
            # Se reabre mientras la cámara se alejaba: la ventana sigue siendo la grande.
            self._cancelar_cierre()
            self._detener_deslize()
            if self._antes_del_chat is not None:
                self._antes_del_chat = (self._antes_del_chat[0], self._rect_actual())
            self._deslizar_a(geometria_centrada(self._area_completa(), TAMANO_CHAT))
            self.bridge.chat.emit(True)
            self._dar_foco()
            return
        previa = self._rect_actual()
        # Crece donde está (el robot no salta) y luego se desliza al centro de la pantalla.
        destino = geometria_ventana(previa, self._area_completa(), TAMANO_CHAT)
        # La escena sabe cómo era la ventana pequeña ANTES del cambio de tamaño (compensa la cámara).
        self.bridge.encuadre.emit(previa.ancho, previa.alto, *desplazamiento_centros(previa, destino))
        self._redimensionar(TAMANO_CHAT, destino=destino)
        real = self._rect_actual()
        if real != destino:
            # El gestor de ventanas dejó la ventana en otro sitio: la escena recibe el desplazamiento real.
            self.bridge.encuadre.emit(previa.ancho, previa.alto, *desplazamiento_centros(previa, real))
        self.setMask(region_robot(*TAMANO_CHAT))
        self._antes_del_chat = (previa, real)
        self._deslizar_a(geometria_centrada(self._area_completa(), TAMANO_CHAT))
        self.bridge.chat.emit(True)
        self._dar_foco()

    def _dar_foco(self) -> None:
        # Para escribir hace falta el foco del teclado (la ventana nace sin activarse).
        self.raise_()
        self.activateWindow()
        self.setFocus()

    def cerrar_chat(self) -> None:
        """Cierra el chat sin cortar al robot: la cámara se aleja con la ventana aún grande y
        SOLO cuando la escena avisa (`alejado`, o tras `CIERRE_MAX_MS`) se encoge la ventana."""
        if not self.chat_abierto:
            return
        self.chat_abierto = False
        self._cerrando = True
        actual = self._rect_actual()
        if self._deslize is not None:
            # Se cierra a mitad de camino hacia el centro: el sitio actual cuenta como el «abierto».
            self._detener_deslize()
            if self._antes_del_chat is not None:
                self._antes_del_chat = (self._antes_del_chat[0], actual)
        volver_a = self._destino_cierre(actual)
        self._volver_a = volver_a
        destino = geometria_ventana(volver_a or actual, self._area(), TAMANO)
        grande = actual
        if volver_a is not None:
            # Con el zoom que se aleja, la ventana grande vuelve a su sitio de origen y ahí se encoge.
            grande = geometria_ventana(volver_a, self._area_completa(), TAMANO_CHAT)
            self._deslizar_a(grande)
        self.bridge.encuadre.emit(destino.ancho, destino.alto, *desplazamiento_centros(destino, grande))
        self.bridge.chat.emit(False)
        self._temporizador_cierre.start(CIERRE_MAX_MS)

    def _destino_cierre(self, actual: Rect) -> Rect | None:
        previa, abierta = self._antes_del_chat or (None, None)
        return geometria_al_cerrar(previa, abierta, actual)

    def _cancelar_cierre(self) -> None:
        self._cerrando = False
        self._volver_a = None
        self._temporizador_cierre.stop()

    def _encoger(self) -> None:
        if not self._cerrando:
            return
        volver_a = self._volver_a
        self._terminar_deslize()
        self._cancelar_cierre()
        self._antes_del_chat = None
        self._redimensionar(TAMANO, volver_a=volver_a)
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
        self.bridge.poner_cursor(x, y)

    def _parar_temporizadores(self) -> None:
        self._detener_deslize()
        for t in (self._temporizador, self._temporizador_paseo, self._temporizador_dentro, self._temporizador_cierre):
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
