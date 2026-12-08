"""Arranque del robot Jarvis para el lanzador de escritorio (.desktop), sin terminal.

Antes de abrir la ventana Qt comprueba las precondiciones: que la máquina no
esté ya en el modo de fallo por memoria que documenta
`docs/OPERACION_MEMORIA.md`. NO exige Claude: sin API key o sin red el robot
abre igual y el chat explica por qué no hay Claude. Si algo falla,
se avisa por notificación de escritorio y se sale SIN abrir una ventana rota
-- nunca finge que arrancó.

Uso:  .venv/bin/python -m jarvis_local.ui.hud.launch_check
(el .desktop instalado por scripts/install_desktop_entry.sh apunta aquí a
través de scripts/jarvis_launch.sh)
"""
from __future__ import annotations

import sys


def check_preconditions() -> str | None:
    """None si se puede arrancar. Si no, el mensaje de error a mostrar."""
    from jarvis_local.agent import memory_guard

    snap = memory_guard.snapshot()
    if snap.get("disponible") and snap.get("ajustado"):
        libre_mb = snap["mem_available_kb"] // 1024
        extra = (" y el sistema ya está en swap" if snap.get("en_swap") else "")
        return (f"RAM al límite ({libre_mb} MB disponibles{extra}): no hay "
                "sitio para trabajar sin empezar a paginar. Cierre "
                "alguna aplicación antes de abrir JARVIS -- ver "
                "docs/OPERACION_MEMORIA.md.")

    return None


def main() -> int:
    error = check_preconditions()
    if error:
        from jarvis_local.tools.notify import send_notification
        send_notification(error, titulo="JARVIS no pudo arrancar", urgencia="critical")
        print(f"[jarvis-launch] {error}", file=sys.stderr)
        return 1

    from jarvis_local.ui.robot.app import main as abrir_robot
    return abrir_robot([])


if __name__ == "__main__":
    raise SystemExit(main())
