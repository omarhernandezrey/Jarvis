"""`python -m jarvis_local.ui.robot`: abre a Jarvis como robot flotante.

Clic en el robot: saca la tablet con el chat (texto y micrófono). Arrastrarlo lo mueve.
`--demo` recorre los estados (escuchar, pensar, hablar) sin conectar con Jarvis.
`--quieto` lo deja fijo (no pasea por la pantalla).
"""
from __future__ import annotations

import argparse
import logging
import math
import sys


def main(argv: list[str] | None = None) -> int:
    args = argparse.ArgumentParser(prog="jarvis-robot")
    args.add_argument("--demo", action="store_true", help="recorre los estados de Jarvis")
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
        ventana = RobotWindow(pasear=not opts.quieto)
    except FileNotFoundError as e:
        print(e, file=sys.stderr)
        return 1
    if not opts.demo:
        from jarvis_local.ui.robot.runtime import crear_runtime
        runtime = crear_runtime(ventana)
        app.aboutToQuit.connect(runtime.cerrar)
    else:
        ventana.bridge.clicPedido.connect(ventana.alternar_chat)
        ventana.bridge.cierrePedido.connect(ventana.cerrar_chat)
    ventana.arrancar()
    app.aboutToQuit.connect(ventana.cerrar)

    if opts.demo:
        ciclo = ["idle", "listening", "thinking", "speaking"]
        reloj = QElapsedTimer()
        reloj.start()

        def paso() -> None:
            t = reloj.elapsed() / 1000
            estado = ciclo[int(t // 5) % len(ciclo)]
            ventana.bridge.poner_estado(estado)
            if estado in ("listening", "speaking"):
                ventana.bridge.poner_nivel(abs(math.sin(t * 9)) * (0.5 + 0.5 * math.sin(t * 2.3)))
            else:
                ventana.bridge.poner_nivel(0.0)

        demo = QTimer(ventana)
        demo.timeout.connect(paso)
        demo.start(50)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
