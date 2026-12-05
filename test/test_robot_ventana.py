"""Robot flotante (jarvis_local/ui/robot): esquema jarvis://, puente y plataforma.

La ventana con QtWebEngine no se abre aquí (necesita GPU/compositor): se ejercita en vivo
con `python -m jarvis_local.ui.robot --demo`. Lo que sí se blinda es todo lo que decide.
"""
from __future__ import annotations

import math

import pytest

from jarvis_local.ui.robot.esquema import RAIZ_APP, resolver_ruta, tipo_mime
from jarvis_local.ui.robot.puente import RobotBridge, normalizar_cursor


@pytest.fixture
def raiz(tmp_path):
    (tmp_path / "draco").mkdir()
    (tmp_path / "index.html").write_text("<html>")
    (tmp_path / "draco" / "draco_decoder.wasm").write_bytes(b"\0asm")
    (tmp_path / "notas.txt").write_text("no se sirve")
    (tmp_path.parent / "secreto.js").write_text("fuera de la raíz")
    return tmp_path


def test_resolver_sirve_lo_de_dentro(raiz):
    assert resolver_ruta(raiz, "/index.html") == (raiz / "index.html").resolve()
    assert resolver_ruta(raiz, "/") == (raiz / "index.html").resolve()
    assert resolver_ruta(raiz, "/draco/draco_decoder.wasm") == (raiz / "draco/draco_decoder.wasm").resolve()


@pytest.mark.parametrize("ruta", [
    "/../secreto.js", "/draco/../../secreto.js", "/%2e%2e/secreto.js", "/notas.txt",
    "/no_existe.js", "/draco\\..\\..\\secreto.js", "/index.html\x00.js", "//etc/passwd.js",
])
def test_resolver_rechaza_salidas_y_extensiones(raiz, ruta):
    assert resolver_ruta(raiz, ruta) is None


def test_resolver_rechaza_enlace_que_sale_de_la_raiz(raiz):
    (raiz / "enlace.js").symlink_to(raiz.parent / "secreto.js")
    assert resolver_ruta(raiz, "/enlace.js") is None


def test_tipos_mime():
    assert tipo_mime("robot.js") == b"text/javascript"
    assert tipo_mime("x/draco_decoder.wasm") == b"application/wasm"
    assert tipo_mime("modelo/robot.GLB") == b"model/gltf-binary"
    assert tipo_mime("script.py") is None


def test_escena_compilada_esta_en_el_repo():
    """La ventana sirve robot_web/app/: debe venir compilada (sin Node en runtime)."""
    for f in ("index.html", "robot.js", "draco/draco_decoder.wasm", "draco/draco_wasm_wrapper.js",
              "modelo/robotcito_jarvis_v01.glb"):
        assert (RAIZ_APP / f).is_file(), f"falta robot_web/app/{f}: cd robot_web && npm run build"
    html = (RAIZ_APP / "index.html").read_text(encoding="utf-8")
    assert 'src="qwebchannel.js"' in html and 'type="module" src="robot.js"' in html
    assert "http://" not in html and "https://" not in html, "la escena no debe cargar nada de la red"


def test_normalizar_cursor():
    pantalla = (0, 0, 1000, 800)
    centro = (900, 700)  # robot en la esquina inferior derecha
    assert normalizar_cursor(centro, centro, pantalla) == (0.0, 0.0)
    x, y = normalizar_cursor((0, 0), centro, pantalla)
    assert x == pytest.approx(-1.0) and y == pytest.approx(-1.0)
    assert normalizar_cursor((5000, -5000), centro, pantalla) == (1.0, -1.0)
    # Segunda pantalla desplazada: se mide respecto a su propio origen.
    assert normalizar_cursor((1500, 400), (1500, 400), (1000, 0, 1000, 800)) == (0.0, 0.0)


def _capturar(senal):
    vistos: list = []
    senal.connect(lambda *a: vistos.append(a))
    return vistos


def test_puente_estados():
    b = RobotBridge()
    vistos = _capturar(b.estado)
    b.poner_estado("listening")
    b.poner_estado("listening")  # repetido: no se reemite
    b.poner_estado("bailando")  # desconocido: se ignora
    b.poner_estado("idle")
    assert vistos == [("listening",), ("idle",)]
    assert b.estado_actual == "idle"


def test_puente_nivel_se_acota():
    b = RobotBridge()
    vistos = _capturar(b.nivel)
    for n in (0.5, 7, -1, math.nan, math.inf, "x", None):
        b.poner_nivel(n)
    assert vistos == [(0.5,), (1.0,), (0.0,)]


def test_listo_reenvia_el_estado_vigente():
    b = RobotBridge()
    b.poner_estado("thinking")
    vistos = _capturar(b.estado)
    conectado = _capturar(b.conectado)
    assert not b.escena_lista
    b.listo()
    assert b.escena_lista and vistos == [("thinking",)] and conectado == [()]


def test_preparar_plataforma():
    from jarvis_local.ui.robot.ventana import preparar_plataforma

    wayland = {"WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":0"}
    env = dict(wayland)
    assert preparar_plataforma(env, faltan=list) == "xcb" and env["QT_QPA_PLATFORM"] == "xcb"
    env = dict(wayland)
    assert preparar_plataforma(env, faltan=lambda: ["libxcb-cursor0"]) is None
    assert "QT_QPA_PLATFORM" not in env
    env = {**wayland, "QT_QPA_PLATFORM": "offscreen"}
    assert preparar_plataforma(env, faltan=list) == "offscreen"
    env = {"DISPLAY": ":0"}
    assert preparar_plataforma(env, faltan=list) is None


def test_banderas_ventana():
    from PySide6.QtCore import Qt

    from jarvis_local.ui.robot.ventana import banderas_ventana

    f = banderas_ventana()
    for bandera in (Qt.WindowType.FramelessWindowHint, Qt.WindowType.WindowStaysOnTopHint, Qt.WindowType.Tool):
        assert f & bandera


def test_region_robot_no_recorta_el_dibujo():
    """La máscara es el rectángulo completo: la elipse de antes cortaba manos y tablet."""
    from PySide6.QtCore import QPoint

    from jarvis_local.ui.robot.ventana import TAMANO, TAMANO_CHAT, region_robot

    for ancho, alto in (TAMANO, TAMANO_CHAT):
        region = region_robot(ancho, alto)
        assert region.boundingRect().width() == ancho and region.boundingRect().height() == alto
        # Las cuatro esquinas y los bordes (donde salen las manos) están dentro.
        for p in ((0, 0), (ancho - 1, 0), (0, alto - 1), (ancho - 1, alto - 1), (0, alto // 2), (ancho - 1, alto // 2)):
            assert region.contains(QPoint(*p)), p


def test_tamano_del_chat_deja_ver_la_pantalla_de_la_tablet():
    """Primer plano: la pantalla (60% del ancho) mide >= 330 px y la ventana cabe en 1366x768."""
    from jarvis_local.ui.robot.ventana import MARGEN_PANTALLA, TAMANO, TAMANO_CHAT

    assert TAMANO_CHAT[0] >= TAMANO[0] and TAMANO_CHAT[1] >= TAMANO[1]
    assert TAMANO_CHAT[1] + 2 * MARGEN_PANTALLA <= 768 - 32  # margen para la barra de tareas


def test_ventana_del_chat_deja_holgura_por_los_lados():
    """Medido sin máscara (casco + manos): silueta 708 px en reposo del chat y 748 en la transición.
    El encuadre ya se adapta al aspecto de la ventana (vistaDeCaja), pero el ancho debe seguir
    dejando >= 24 px libres por lado."""
    from jarvis_local.ui.robot.ventana import TAMANO_CHAT

    assert TAMANO_CHAT[0] >= 748 + 2 * 24 + 2 * 15  # transición + holgura + descentrado medido (~15 px)


def test_desplazamiento_centros():
    from jarvis_local.ui.robot.paseo import Rect
    from jarvis_local.ui.robot.ventana import desplazamiento_centros

    peq, grande = Rect(100, 200, 300, 360), Rect(0, 0, 560, 680)
    assert desplazamiento_centros(peq, grande) == (250 - 280, 380 - 340)
    assert desplazamiento_centros(grande, grande) == (0, 0)


def test_puente_alejado_emite_alejado_listo(qapp):
    puente = RobotBridge()
    visto = []
    puente.alejadoListo.connect(lambda: visto.append(1))
    puente.alejado()
    assert visto == [1]


def _ventana(qapp):
    from jarvis_local.ui.robot.ventana import RobotWindow

    v = RobotWindow(pasear=False)
    emitidos = []
    v.bridge.encuadre.connect(lambda *a: emitidos.append(("encuadre", a)))
    v.bridge.chat.connect(lambda a: emitidos.append(("chat", a)))
    return v, emitidos


def test_cierre_no_encoge_hasta_que_la_escena_avisa(qapp):
    from jarvis_local.ui.robot.ventana import TAMANO, TAMANO_CHAT

    v, emitidos = _ventana(qapp)
    try:
        v.abrir_chat()
        assert (v.width(), v.height()) == TAMANO_CHAT
        assert emitidos[0][0] == "encuadre" and emitidos[1] == ("chat", True)
        v.cerrar_chat()
        # La cámara se aleja con la ventana aún grande.
        assert v._cerrando and (v.width(), v.height()) == TAMANO_CHAT
        assert emitidos[-1] == ("chat", False) and emitidos[-2][0] == "encuadre"
        v.bridge.alejado()
        assert not v._cerrando and (v.width(), v.height()) == TAMANO
    finally:
        v.cerrar()


def test_cierre_se_encoge_por_temporizador_si_la_escena_no_avisa(qapp):
    from jarvis_local.ui.robot.ventana import TAMANO

    v, _ = _ventana(qapp)
    try:
        v.abrir_chat()
        v.cerrar_chat()
        assert v._temporizador_cierre.isActive()
        v._temporizador_cierre.timeout.emit()  # respaldo: vence CIERRE_MAX_MS
        assert (v.width(), v.height()) == TAMANO
    finally:
        v.cerrar()


def test_reabrir_durante_el_cierre_lo_cancela_sin_encoger(qapp):
    from jarvis_local.ui.robot.ventana import TAMANO_CHAT

    v, emitidos = _ventana(qapp)
    try:
        v.abrir_chat()
        v.cerrar_chat()
        v.abrir_chat()
        assert not v._cerrando and not v._temporizador_cierre.isActive()
        assert emitidos[-1] == ("chat", True)
        v.bridge.alejado()  # una señal tardía no debe encoger el chat abierto
        assert (v.width(), v.height()) == TAMANO_CHAT
    finally:
        v.cerrar()


def test_apertura_reemite_encuadre_con_la_geometria_real(qapp):
    v, emitidos = _ventana(qapp)
    try:
        original = v.setGeometry

        def movida(x, y, w, h):  # el gestor de ventanas deja la ventana en otro sitio
            original(x + 7, y + 5, w, h)

        v.setGeometry = movida
        v.abrir_chat()
        encuadres = [a for k, a in emitidos if k == "encuadre"]
        assert len(encuadres) == 2 and encuadres[0][:2] == encuadres[1][:2]
        assert encuadres[0][2:] != encuadres[1][2:]
        assert emitidos[-1] == ("chat", True)
    finally:
        v.cerrar()


def test_encoger_usa_el_destino_calculado_al_cerrar(qapp):
    from jarvis_local.ui.robot.ventana import TAMANO

    v, _ = _ventana(qapp)
    try:
        v.abrir_chat()
        v.cerrar_chat()
        fijado = v._volver_a
        v.move(v.x() + 40, v.y() + 30)  # el usuario arrastra mientras la cámara se aleja
        pedidos = []
        original = v._redimensionar
        v._redimensionar = lambda t, *, volver_a=None: (pedidos.append(volver_a), original(t, volver_a=volver_a))
        v.bridge.alejado()
        assert pedidos == [fijado] and v._volver_a is None
        assert (v.width(), v.height()) == TAMANO
    finally:
        v.cerrar()


def test_reabrir_durante_el_cierre_da_foco(qapp):
    v, _ = _ventana(qapp)
    try:
        v.abrir_chat()
        v.cerrar_chat()
        visto = []
        v._dar_foco = lambda: visto.append(1)
        v.abrir_chat()
        assert visto == [1] and v._volver_a is None
    finally:
        v.cerrar()


def test_geometria_centrada_y_mantener_dentro_son_puras():
    from jarvis_local.ui.robot.paseo import Rect
    from jarvis_local.ui.robot.ventana import geometria_centrada, mantener_dentro

    area = Rect(0, 0, 1920, 1050)
    assert geometria_centrada(area, (840, 680)) == Rect(540, 185, 840, 680)
    assert geometria_centrada(Rect(0, 0, 500, 400), (840, 680)) == Rect(0, 0, 840, 680)  # no cabe: no sale por la izquierda/arriba
    assert mantener_dentro(Rect(100, -90, 840, 680), area) == Rect(100, 0, 840, 680)       # cortada arriba
    assert mantener_dentro(Rect(100, 700, 840, 680), area) == Rect(100, 370, 840, 680)     # cortada abajo
    assert mantener_dentro(Rect(-50, 100, 840, 680), area) == Rect(0, 100, 840, 680)       # cortada a la izquierda
    assert mantener_dentro(Rect(1500, 100, 840, 680), area) == Rect(1080, 100, 840, 680)   # cortada a la derecha
    assert mantener_dentro(Rect(300, 200, 840, 680), area) == Rect(300, 200, 840, 680)     # ya entera: no se toca


def test_abrir_chat_centra_la_ventana_en_la_pantalla(qapp):
    from jarvis_local.ui.robot.paseo import Rect
    from jarvis_local.ui.robot.ventana import TAMANO_CHAT, geometria_centrada

    v, _ = _ventana(qapp)
    try:
        v._area_completa = lambda: Rect(0, 0, 1366, 768)
        v.abrir_chat()
        esperado = geometria_centrada(v._area_completa(), TAMANO_CHAT)
        assert v._deslize is not None                      # se desliza, no salta
        v._terminar_deslize()
        assert (v.x(), v.y()) == (esperado.x, esperado.y)
    finally:
        v.cerrar()


def test_chat_grande_arrastrado_fuera_vuelve_a_quedar_entero(qapp):
    from jarvis_local.ui.robot.paseo import Rect

    v, _ = _ventana(qapp)
    try:
        v._area_completa = lambda: Rect(0, 0, 1920, 1050)   # la pantalla offscreen (800x800) es menor que el chat
        v.abrir_chat()
        area = v._area_completa()
        for x, y in ((v.x(), area.y - 200), (v.x(), area.y + area.alto - 100), (area.x - 300, v.y())):
            v.move(x, y)
            v._vigilar_chat()
            assert area.y <= v.y() and v.y() + v.height() <= area.y + area.alto
            assert area.x <= v.x() and v.x() + v.width() <= area.x + area.ancho
    finally:
        v.cerrar()


def test_ventana_pequena_no_se_vigila(qapp):
    v, _ = _ventana(qapp)
    try:
        v.move(-30, -30)
        v._vigilar_chat()
        assert (v.x(), v.y()) == (-30, -30)   # el robot pasea/vuela libre cuando la tablet está cerrada
    finally:
        v.cerrar()


def test_punto_deslizado_va_de_un_extremo_al_otro_suavemente():
    from jarvis_local.ui.robot.paseo import Rect
    from jarvis_local.ui.robot.ventana import punto_deslizado

    a, b = Rect(0, 0, 840, 680), Rect(400, 100, 840, 680)
    assert punto_deslizado(a, b, 0) == (0, 0) and punto_deslizado(a, b, 1) == (400, 100)
    assert punto_deslizado(a, b, 0.5) == (200, 50)
    assert punto_deslizado(a, b, -3) == (0, 0) and punto_deslizado(a, b, 9) == (400, 100)
    xs = [punto_deslizado(a, b, i / 10)[0] for i in range(11)]
    assert xs == sorted(xs)


def test_cerrar_chat_vuelve_a_su_sitio_y_se_encoge_alli(qapp):
    from jarvis_local.ui.robot.paseo import Rect
    from jarvis_local.ui.robot.ventana import TAMANO

    v, _ = _ventana(qapp)
    try:
        v._area_completa = lambda: Rect(0, 0, 1366, 768)
        v._area = lambda: Rect(24, 24, 1318, 720)
        v.move(900, 300)
        previa = v._rect_actual()
        v.abrir_chat()
        v._terminar_deslize()
        v.cerrar_chat()
        assert v._deslize is not None                       # desliza de vuelta mientras la cámara se aleja
        v._terminar_deslize()
        v.bridge.alejado()
        assert (v.width(), v.height()) == TAMANO and (v.x(), v.y()) == (previa.x, previa.y)
    finally:
        v.cerrar()


def test_si_el_usuario_arrastra_mientras_se_desliza_se_respeta_su_sitio(qapp):
    from jarvis_local.ui.robot.paseo import Rect

    v, _ = _ventana(qapp)
    try:
        v._area_completa = lambda: Rect(0, 0, 1366, 768)
        v.abrir_chat()
        v.move(v.x() + 25, v.y() + 25)          # arrastre del usuario
        v._deslizar_paso()
        assert v._deslize is None
    finally:
        v.cerrar()
