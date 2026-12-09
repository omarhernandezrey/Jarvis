"""Abre a Jarvis como robot flotante (`python -m jarvis_local.ui.robot` o `.ui.hud`).

Clic en el robot: saca la tablet con el chat (texto y micrófono). Arrastrarlo lo mueve.
`--demo` reproduce un guion de ~30 s con datos ficticios y sin red (ver `demo.py`), pensado
para grabarlo con `scripts/grabar_demo.sh`. `--estados` solo recorre los estados (escuchar,
pensar, hablar) sin conectar con Jarvis.
`--quieto` lo deja fijo (no pasea por la pantalla).
"""
from __future__ import annotations

import argparse
import logging
import math
import sys


def main(argv: list[str] | None = None) -> int:
    args = argparse.ArgumentParser(prog="jarvis-robot")
    args.add_argument("--demo", action="store_true", help="guion de ~30 s para grabar el clip")
    args.add_argument("--estados", action="store_true", help="recorre los estados de Jarvis")
    args.add_argument("--quieto", action="store_true", help="no pasea por la pantalla")
    opts = args.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    from jarvis_local.ui.robot.ventana import preparar_plataforma
    preparar_plataforma()
    from jarvis_local.ui.robot.esquema import registrar_esquema
    registrar_esquema()

    from PySide6.QtCore import QElapsedTimer, QTimer
    from PySide6.QtWidgets import QApplication

    from jarvis_local.ui.robot.ventana import RobotWindow

    app = QApplication(sys.argv[:1])
    app.setApplicationName("Jarvis")
    app.setDesktopFileName("jarvis")
    try:
        ventana = RobotWindow(pasear=not (opts.quieto or opts.demo))
    except FileNotFoundError as e:
        print(e, file=sys.stderr)
        return 1
    sin_jarvis = opts.demo or opts.estados
    if not sin_jarvis:
        from jarvis_local.ui.robot.runtime import crear_runtime
        runtime = crear_runtime(ventana)
        app.aboutToQuit.connect(runtime.cerrar)
        _registrar_salida(app)
        runtime.iniciar_avisos()
        _iniciar_ritual(runtime, ventana)
    else:
        ventana.bridge.clicPedido.connect(ventana.alternar_chat)
        ventana.bridge.cierrePedido.connect(ventana.cerrar_chat)
    _aplicar_descanso(ventana)
    ventana.arrancar()
    app.aboutToQuit.connect(ventana.cerrar)

    if opts.demo:
        _iniciar_demo(app, ventana)
    if sin_jarvis:
        # Reactor y voz laten con un nivel sintético mientras el robot "escucha" o "habla".
        reloj = QElapsedTimer()
        reloj.start()

        def paso() -> None:
            t = reloj.elapsed() / 1000
            estado = ventana.bridge.estado_actual
            if opts.estados:
                estado = ["idle", "listening", "thinking", "speaking"][int(t // 5) % 4]
                ventana.bridge.poner_estado(estado)
            if estado in ("listening", "speaking"):
                ventana.bridge.poner_nivel(abs(math.sin(t * 9)) * (0.5 + 0.5 * math.sin(t * 2.3)))
            else:
                ventana.bridge.poner_nivel(0.0)

        demo = QTimer(ventana)
        demo.timeout.connect(paso)
        demo.start(50)
    return app.exec()


def _aplicar_descanso(ventana) -> None:
    """`robot.descanso_min` de config.yaml (minutos con decimales; 0 = nunca; inválido = 5) a la escena."""
    try:
        from jarvis_local.config import get_config
        robot = get_config().get("robot")
        valor = robot.get("descanso_min") if isinstance(robot, dict) else None
    except Exception:  # sin config legible: valor por defecto
        logging.getLogger(__name__).exception("No se pudo leer robot.descanso_min")
        valor = None
    ventana.bridge.poner_descanso(valor)


def _iniciar_ritual(runtime, ventana) -> None:
    """Animación de encendido + saludo con lo pendiente (`arranque.ritual` en config.yaml)."""
    try:
        from jarvis_local.config import get_config
        from jarvis_local.ui.robot.ritual import iniciar_ritual
        iniciar_ritual(runtime, ventana.abrir_chat, config=get_config().get("arranque"))
    except Exception:  # el ritual es un extra: nunca tumba el robot
        logging.getLogger(__name__).exception("No se pudo preparar el ritual de arranque")


def _iniciar_demo(app, ventana) -> None:
    """Guion de la demo; habla con la voz local solo si `voice.tts_enabled` lo permite."""
    from PySide6.QtCore import Qt, QTimer

    from jarvis_local.ui.robot.demo import GuionDemo

    hablar = callar = None
    try:
        from jarvis_local.config import get_config
        if bool(get_config().get("voice", {}).get("tts_enabled", False)):
            from jarvis_local.ui.hud.viewmodel import ViewModel
            from jarvis_local.ui.hud.voice_service import VoiceService
            voz = VoiceService(ViewModel(ventana), parent=ventana)
            hablar, callar = voz.speak, voz.stop_speech
            app.aboutToQuit.connect(voz.shutdown)
    except Exception:  # sin voz la demo sigue, muda
        logging.getLogger(__name__).exception("La demo se reproducirá sin voz")
    guion = GuionDemo(
        ventana.bridge, abrir_chat=ventana.abrir_chat, cerrar_chat=ventana.cerrar_chat,
        programar=lambda s, fn: QTimer.singleShot(int(s * 1000), lambda: fn()),
        hablar=hablar, callar=callar)
    # Arranca cuando la escena ya está lista (el guion cuenta desde ese momento).
    if ventana.bridge.escena_lista:
        guion.reproducir()
    else:
        ventana.bridge.conectado.connect(guion.reproducir, Qt.ConnectionType.SingleShotConnection)


def _registrar_salida(app) -> None:
    """«Cierra Jarvis»: sale tras unos segundos para que alcance a despedirse."""
    import threading

    from PySide6.QtCore import QMetaObject, Qt

    from jarvis_local.tools import apps

    def salir() -> None:
        def _quit() -> None:
            QMetaObject.invokeMethod(app, "quit", Qt.ConnectionType.QueuedConnection)
        threading.Timer(3.0, _quit).start()

    apps.registrar_salida(salir)
