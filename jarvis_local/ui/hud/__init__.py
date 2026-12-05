"""JARVIS — servicios de la vista (PySide6): ViewModel, conversación, chat y voz.

La cara de Jarvis es el robot flotante (`jarvis_local/ui/robot`); este paquete conserva
los servicios que lo alimentan sin bloquear el núcleo (ver `viewmodel.py`) y el
lanzador de escritorio (`launch_check.py`). `python -m jarvis_local.ui.hud` abre el robot.
"""
from jarvis_local.ui.robot.app import main

__all__ = ["main"]
