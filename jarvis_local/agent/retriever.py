"""
JARVIS Local - Selección de herramientas candidatas para el agente.

Delgado envoltorio sobre el selector léxico (`agent/selector.py`): acota el
catálogo de herramientas que se le ofrecen a Claude según las palabras del
mensaje. Sin embeddings ni modelos locales. Claude decide qué herramienta usar;
esto solo evita enviarle el catálogo entero en cada turno.

Lista vacía = ninguna herramienta es plausible: la frase es conversación y no
se gasta una llamada con herramientas.
"""
from jarvis_local.agent import selector

# Cuántas herramientas ofrecer por defecto (el cerebro puede pedir más con
# `claude.agent_top_k`).
TOP_K = selector.MAX_TOOLS


def select_tools(message: str, top_k: int = TOP_K) -> list[dict]:
    """Esquemas de las herramientas plausibles para este mensaje."""
    return selector.select_tools(message, max_tools=top_k)


def selected_names(message: str, top_k: int = TOP_K) -> list[str]:
    """Nombres de las herramientas plausibles para este mensaje."""
    return selector.selected_names(message, max_tools=top_k)


def confidence(message: str) -> float:
    """Señal de confianza del enrutamiento: 1.0 si hay candidatas, 0.0 si no."""
    return 1.0 if selector.selected_names(message) else 0.0
