"""
JARVIS Local - Memoria explicita del usuario (Fase 5)
Persiste notas del usuario en JSON atomico.
"""
import contextlib
import json
import os
import shutil
import tempfile
import uuid
from datetime import UTC, datetime
from pathlib import Path

from filelock import FileLock
from filelock import Timeout as FileLockTimeout

from jarvis_local.logging_config import get_logger

logger = get_logger("storage.memory")

MAX_MEMORIES = 100
MAX_MEMORY_LENGTH = 500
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


def clave_memoria(text: str) -> str:
    """Forma comparable de un recuerdo: sin mayúsculas, espacios repetidos ni
    puntuación final. Conserva las tildes («papá» ≠ «papa»)."""
    return " ".join(str(text).casefold().split()).rstrip(".!?¡¿,; ")


class MemoryStore:
    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._path = self.data_dir / "memory.json"
        self._lock_path = self.data_dir / "memory.lock"
        self._items: list[dict] = []
        self._load()

    def _load(self):
        if not self._path.exists():
            self._items = []
            return
        try:
            with FileLock(str(self._lock_path), timeout=5), \
                 open(self._path, encoding="utf-8") as f:
                data = json.load(f)
            data = _migrate(data, "memory")
            self._items = data.get("items", [])
        except FileLockTimeout:
            # Lock contendido (CLI y HUD apuntando al mismo data/ a la vez):
            # degradar a "sin memorias de disco esta vez", NO tratarlo como
            # corrupción -- el archivo está sano, solo no se pudo leer ahora.
            logger.warning("No se pudo adquirir el lock de memory.json (contención); "
                           "arrancando sin memorias esta vez.")
            self._items = []
        except (json.JSONDecodeError, KeyError, ValueError):
            corrupted = self.data_dir / f"memory.corrupt-{datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
            with FileLock(str(self._lock_path), timeout=5):
                shutil.move(str(self._path), str(corrupted))
            logger.warning(f"Memoria corrupta. Movida a {corrupted.name}. Iniciando vacia.")
            self._items = []
            _cleanup_corrupt_files(self.data_dir, "memory.corrupt-*.json")

    def _save(self):
        data = {
            "version": 1,
            "updated_at": datetime.now(UTC).isoformat(),
            "items": self._items,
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
            # El item YA está en self._items: la sesión en curso no pierde
            # nada, solo no quedó en disco esta vez -- el próximo _save()
            # que sí consiga el lock vuelve a escribir el estado completo.
            logger.warning("No se pudo adquirir el lock de memory.json (contención); "
                           "este cambio no se persistió a disco.")

    def add(self, text: str) -> dict | None:
        """Guarda un dato. Si ya existe uno igual (mayúsculas, espacios y
        puntuación final aparte) devuelve el existente: repetir «recuerda que
        X» no ocupa otro hueco de los MAX_MEMORIES ni duplica el contexto."""
        clean = str(text)[:MAX_MEMORY_LENGTH].strip()
        if not clean:
            return None
        for existente in self._items:
            if clave_memoria(existente.get("text", "")) == clave_memoria(clean):
                return existente
        if len(self._items) >= MAX_MEMORIES:
            return None
        item = {
            "id": str(uuid.uuid4()),
            "text": clean,
            "created_at": datetime.now(UTC).isoformat(),
        }
        self._items.append(item)
        self._save()
        return item

    def list(self) -> list[dict]:
        return list(self._items)

    def delete(self, memory_id: str) -> bool:
        for i, item in enumerate(self._items):
            if item["id"] == memory_id:
                self._items.pop(i)
                self._save()
                return True
        return False

    def clear(self):
        self._items = []
        if self._path.exists():
            self._path.unlink()
