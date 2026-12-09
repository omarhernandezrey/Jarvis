"""
JARVIS Local - Almacenamiento de historial (Fase 5)
Persiste la conversacion en JSON atomico. Sin pickle.
"""
import contextlib
import json
import os
import shutil
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from filelock import FileLock
from filelock import Timeout as FileLockTimeout

from jarvis_local.logging_config import get_logger
from jarvis_local.safety.secrets import redact_secrets

logger = get_logger("storage.history")

MAX_MESSAGES = 50
MAX_CONTENT_LENGTH = 2000
MAX_CORRUPT_FILES = 3
CURRENT_VERSION = 1


def _migrate(data: dict, store_name: str) -> dict:
    """Aplica migraciones secuencialmente al esquema de datos."""
    version = data.get("version", 0)

    # Migración 0 -> 1: añadir campo version
    if version < 1:
        data["version"] = 1
        # Aquí se pueden añadir más migraciones en el futuro

    return data


def _cleanup_corrupt_files(data_dir: Path, pattern: str, keep: int = MAX_CORRUPT_FILES):
    """Elimina archivos corruptos antiguos, manteniendo solo los más recientes."""
    corrupt_files = sorted(data_dir.glob(pattern), key=lambda f: f.stat().st_mtime, reverse=True)
    for f in corrupt_files[keep:]:
        with contextlib.suppress(Exception):
            f.unlink()


class HistoryStore:
    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._path = self.data_dir / "history.json"
        self._lock_path = self.data_dir / "history.lock"
        self._messages: list[dict] = []
        self._load()

    def _load(self):
        if not self._path.exists():
            self._messages = []
            return
        try:
            with FileLock(str(self._lock_path), timeout=5), \
                 open(self._path, encoding="utf-8") as f:
                data = json.load(f)
            data = _migrate(data, "history")
            self._messages = data.get("messages", [])
        except FileLockTimeout:
            # Lock contendido (CLI y HUD apuntando al mismo data/ a la vez):
            # degradar a "sin historial de disco esta vez", NO tratarlo como
            # corrupción -- el archivo está sano, solo no se pudo leer ahora.
            logger.warning("No se pudo adquirir el lock de history.json (contención); "
                           "arrancando con historial vacío esta vez.")
            self._messages = []
        except (json.JSONDecodeError, KeyError, ValueError):
            corrupted = self.data_dir / f"history.corrupt-{datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
            with FileLock(str(self._lock_path), timeout=5):
                shutil.move(str(self._path), str(corrupted))
            logger.warning(f"Historial corrupto. Movido a {corrupted.name}. Iniciando vacio.")
            self._messages = []
            _cleanup_corrupt_files(self.data_dir, "history.corrupt-*.json")

    def _save(self):
        data = {
            "version": 1,
            "updated_at": datetime.now(UTC).isoformat(),
            "messages": self._messages,
        }
        try:
            with FileLock(str(self._lock_path), timeout=5):
                fd, tmp_path = tempfile.mkstemp(dir=str(self.data_dir), suffix=".json")
                try:
                    with os.fdopen(fd, "w", encoding="utf-8") as f:
                        json.dump(data, f, ensure_ascii=False, indent=2)
                    os.replace(tmp_path, str(self._path))
                except Exception:
                    with contextlib.suppress(Exception):
                        os.remove(tmp_path)
                    raise
        except FileLockTimeout:
            # El mensaje YA está en self._messages (append() lo agregó antes
            # de llamar aquí): la conversación en curso no pierde nada, solo
            # el turno no quedó en disco esta vez -- el próximo _save() que
            # sí consiga el lock vuelve a escribir el estado completo. Antes
            # esto propagaba sin capturar y tiraba abajo el turno entero de
            # chat() (CLI y HUD contendiendo el mismo data/ al mismo tiempo).
            logger.warning("No se pudo adquirir el lock de history.json (contención); "
                           "este turno no se persistió a disco.")

    @staticmethod
    def sanitize(role: str, content: str) -> str:
        c = str(content)[:MAX_CONTENT_LENGTH]
        # redact_secrets() detecta secretos por FORMA (sk-..., AIza...,
        # contrasenas de app de Gmail, etc.), no por palabras clave cercanas,
        # asi que cubre casos que el filtro de keywords de abajo se perdia
        # (una API key pegada sin la palabra "token" al lado). El filtro de
        # keywords se conserva como red de respaldo mas agresiva (omite el
        # mensaje completo) para valores que no tienen una forma reconocida.
        c, _ = redact_secrets(c)
        if role == "user" and any(kw in c.lower() for kw in [
            "ejecuta ", "ejecutar ", "run ", "shutdown", "del ", "rm ", "format",
            "password", "contraseña", "token", "api_key"
        ]):
            return "[comando de terminal omitido]"
        if role == "assistant" and any(kw in c.lower() for kw in [
            "password", "contraseña", "token", "api_key", "Bearer "
        ]):
            return "[respuesta con posible secreto omitida]"
        return c

    def load(self) -> list[dict]:
        return list(self._messages)

    def append(self, role: str, content: str, herramienta: str | None = None):
        """`herramienta`: marca de un turno respaldado por herramientas (ver
        `ConversationHistory.add_assistant`); se persiste para que, al
        reabrir, el turno siga sin parecer inventado. Los archivos viejos no
        la traen y se leen igual."""
        clean = self.sanitize(role, content)
        msg = {
            "role": role,
            "content": clean,
            "timestamp": datetime.now(UTC).isoformat(),
        }
        if herramienta and role == "assistant":
            msg["herramienta"] = str(herramienta)[:200]
        self._messages.append(msg)
        if len(self._messages) > MAX_MESSAGES:
            self._messages = self._messages[-MAX_MESSAGES:]
        self._save()

    def clear(self):
        self._messages = []
        if self._path.exists():
            self._path.unlink()

    def to_list(self, limit: int = 10) -> list[dict]:
        return list(self._messages[-limit:])
