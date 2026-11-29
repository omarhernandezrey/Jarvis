"""Precalentado de los embeddings (bge-m3) al arrancar, en segundo plano.

El primer turno tardaba ~40 s en CPU: ~5 s cargando bge-m3 y ~36 s
vectorizando las descripciones de las herramientas. Ahora ese trabajo se hace
en un hilo al arrancar (y los vectores quedan cacheados en disco).

Con Claude disponible, un turno que llega mientras el hilo sigue trabajando NO
espera: `pendiente()` es True y el que llama usa su respaldo léxico (selector
de herramientas y recuerdo por palabras). Sin Claude se espera como siempre:
el modelo local de 3B elige mal las herramientas sin la selección semántica.
"""
from __future__ import annotations

import os
import threading

from jarvis_local.logging_config import get_logger

logger = get_logger("warmup")

_pendiente = threading.Event()
_lock = threading.Lock()
_hilo: threading.Thread | None = None


def pendiente() -> bool:
    """True mientras no conviene tocar los embeddings (usar respaldo léxico)."""
    return _pendiente.is_set()


def iniciar(no_bloquear: bool | None = None) -> threading.Thread | None:
    """Lanza el precalentado una sola vez por proceso.

    Args:
        no_bloquear: si True, los turnos no esperan al precalentado. None =
            decidirlo según haya Claude configurado.

    `JARVIS_NO_WARMUP=1` lo desactiva (tests, depuración).
    """
    global _hilo
    if os.environ.get("JARVIS_NO_WARMUP", "").strip() not in ("", "0"):
        return None
    with _lock:
        if _hilo is not None:
            return _hilo
        if no_bloquear is None:
            from jarvis_local.ollama_client.claude import ClaudeClient
            no_bloquear = ClaudeClient.desde_config() is not None
        if no_bloquear:
            _pendiente.set()
        _hilo = threading.Thread(target=_calentar, name="jarvis-warmup",
                                 daemon=True)
        _hilo.start()
        return _hilo


def _calentar() -> None:
    try:
        from jarvis_local.agent import retriever
        from jarvis_local.storage.semantic import embed

        # Primero una llamada mínima: carga bge-m3 en RAM. Si Ollama no
        # responde, no se toca el índice (se reintentará en el primer turno).
        if embed(["hola"]) is None:
            return
        retriever.construir_indice()
    except Exception as e:  # el precalentado nunca debe tumbar a JARVIS
        logger.warning(f"Precalentado de embeddings falló: {e}")
    finally:
        _pendiente.clear()
