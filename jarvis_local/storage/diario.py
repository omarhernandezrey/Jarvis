"""
JARVIS Local - Diario de conversaciones (memoria persistente, Fase 2)

`data/diario/AAAA-MM-DD.jsonl`: una línea JSON por turno y, al cerrar cada
sesión, una línea de resumen con sus temas abiertos. Es lo que permite
arrancar al día siguiente con "¿seguimos con el portafolio donde lo dejamos?".

- Cada línea se añade con UNA sola escritura en modo O_APPEND + fsync: o entra
  entera o no entra. Las reescrituras (olvidar) van a un temporal y se
  sustituyen con `os.replace`.
- Todo texto pasa por `redact_secrets` antes de tocar el disco.
- El reloj es inyectable (tests sin depender de la fecha real).

Todo es local: el diario nunca sale de la máquina.
"""
import contextlib
import json
import os
import tempfile
import uuid
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from filelock import FileLock
from filelock import Timeout as FileLockTimeout

from jarvis_local.logging_config import get_logger
from jarvis_local.safety.secrets import redact_secrets

logger = get_logger("storage.diario")

MAX_TURNO_CHARS = 2000
MAX_RESUMEN_CHARS = 600
MAX_TEMAS = 5
MAX_TEMA_CHARS = 120
# Cuántos días (archivos) hacia atrás se miran al buscar la última sesión.
MAX_ARCHIVOS_LECTURA = 14


def _redactar(texto, maximo: int) -> str:
    if not isinstance(texto, str):
        return ""
    limpio, _ = redact_secrets(texto.strip())
    return limpio[:maximo]


def pid_vivo(pid) -> bool:
    """¿Sigue corriendo el proceso que escribió la sesión?"""
    if not isinstance(pid, int) or pid <= 0:
        return False
    if pid == os.getpid():
        # Una sesión AJENA con mi mismo PID es de un proceso que ya murió.
        return False
    try:
        import psutil
        return bool(psutil.pid_exists(pid))
    except Exception:  # noqa: BLE001
        return False


class Diario:
    def __init__(self, data_dir: Path, reloj: Callable[[], datetime] = datetime.now,
                 sesion: str | None = None):
        self.dir = Path(data_dir) / "diario"
        self._lock_path = Path(data_dir) / "diario.lock"
        self.reloj = reloj
        self.sesion = sesion or uuid.uuid4().hex[:12]

    # ── escritura ───────────────────────────────────────────────────────

    def _ruta_de_hoy(self) -> Path:
        return self.dir / f"{self.reloj().strftime('%Y-%m-%d')}.jsonl"

    def _anexar(self, entrada: dict) -> bool:
        linea = (json.dumps(entrada, ensure_ascii=False) + "\n").encode("utf-8")
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            with FileLock(str(self._lock_path), timeout=5):
                fd = os.open(self._ruta_de_hoy(),
                             os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
                try:
                    os.write(fd, linea)
                    os.fsync(fd)
                finally:
                    os.close(fd)
            return True
        except (OSError, FileLockTimeout) as e:
            logger.warning(f"No se pudo escribir en el diario: {e}")
            return False

    def registrar_turno(self, rol: str, texto: str) -> bool:
        limpio = _redactar(texto, MAX_TURNO_CHARS)
        if rol not in ("user", "assistant") or not limpio:
            return False
        return self._anexar({"tipo": "turno", "ts": self.reloj().isoformat(),
                             "sesion": self.sesion, "pid": os.getpid(),
                             "rol": rol, "texto": limpio})

    def guardar_resumen(self, sesion: str, resumen: str,
                        temas_abiertos: list[str] | None = None,
                        origen: str = "llm") -> bool:
        limpio = _redactar(" ".join(str(resumen).split()), MAX_RESUMEN_CHARS)
        if not limpio:
            return False
        temas: list[str] = []
        for tema in temas_abiertos or []:
            t = _redactar(" ".join(str(tema).split()), MAX_TEMA_CHARS)
            if t and t not in temas:
                temas.append(t)
        return self._anexar({"tipo": "resumen", "ts": self.reloj().isoformat(),
                             "sesion": sesion, "resumen": limpio,
                             "temas_abiertos": temas[:MAX_TEMAS], "origen": origen})

    def marcar_omitida(self, sesion: str) -> bool:
        """Sesión que no merece resumen (trivial o demasiado vieja): se anota
        para no volver a considerarla pendiente en cada arranque."""
        return self._anexar({"tipo": "resumen", "ts": self.reloj().isoformat(),
                             "sesion": sesion, "omitida": True})

    # ── lectura ─────────────────────────────────────────────────────────

    def _archivos(self) -> list[Path]:
        """Archivos del diario, del más antiguo al más reciente."""
        if not self.dir.is_dir():
            return []
        return sorted(p for p in self.dir.glob("*.jsonl") if p.is_file())

    @staticmethod
    def _leer_archivo(ruta: Path) -> list[dict]:
        entradas: list[dict] = []
        try:
            texto = ruta.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return entradas
        for linea in texto.splitlines():
            if not linea.strip():
                continue
            try:
                e = json.loads(linea)
            except json.JSONDecodeError:
                continue      # línea truncada o corrupta: se ignora, no tumba nada
            if isinstance(e, dict):
                entradas.append(e)
        return entradas

    def entradas(self, max_archivos: int = MAX_ARCHIVOS_LECTURA) -> list[dict]:
        """Entradas recientes en orden cronológico."""
        out: list[dict] = []
        for ruta in self._archivos()[-max_archivos:]:
            out.extend(self._leer_archivo(ruta))
        return out

    def turnos(self, sesion: str) -> list[dict]:
        return [e for e in self.entradas()
                if e.get("tipo") == "turno" and e.get("sesion") == sesion]

    def sesiones_pendientes(self, vivo: Callable[[int], bool] = pid_vivo) -> list[str]:
        """Sesiones con turnos y sin resumen, de la más antigua a la más
        reciente. Se excluyen la sesión en curso y las de un proceso que sigue
        vivo (otra ventana de Jarvis abierta a la vez)."""
        orden: list[str] = []
        pids: dict[str, int] = {}
        cerradas: set[str] = set()
        for e in self.entradas():
            sesion = e.get("sesion")
            if not isinstance(sesion, str) or not sesion:
                continue
            if e.get("tipo") == "resumen":
                cerradas.add(sesion)
            elif e.get("tipo") == "turno":
                if sesion not in pids:
                    orden.append(sesion)
                pids[sesion] = e.get("pid", 0)
        return [s for s in orden
                if s != self.sesion and s not in cerradas and not vivo(pids[s])]

    def ultimo_resumen(self) -> dict | None:
        """El resumen más reciente de una sesión ANTERIOR a la actual."""
        for e in reversed(self.entradas()):
            if (e.get("tipo") == "resumen" and not e.get("omitida")
                    and e.get("sesion") != self.sesion
                    and isinstance(e.get("resumen"), str) and e["resumen"].strip()):
                temas = e.get("temas_abiertos")
                return {"ts": str(e.get("ts", "")), "sesion": e.get("sesion"),
                        "resumen": e["resumen"],
                        "temas_abiertos": [t for t in temas if isinstance(t, str)]
                        if isinstance(temas, list) else []}
        return None

    # ── olvido ──────────────────────────────────────────────────────────

    @staticmethod
    def _textos(entrada: dict) -> list[str]:
        textos = [entrada.get("texto"), entrada.get("resumen"),
                  *(entrada.get("temas_abiertos") or [])]
        return [t for t in textos if isinstance(t, str)]

    def contar(self, coincide: Callable[[str], bool]) -> int:
        """Cuántas entradas (de TODO el diario) mencionan el dato."""
        return sum(1 for ruta in self._archivos() for e in self._leer_archivo(ruta)
                   if any(coincide(t) for t in self._textos(e)))

    def quitar(self, coincide: Callable[[str], bool]) -> int:
        """Borra de todo el diario las entradas que mencionan el dato.
        Reescritura atómica por archivo. Devuelve cuántas entradas borró."""
        borradas = 0
        try:
            with FileLock(str(self._lock_path), timeout=5):
                for ruta in self._archivos():
                    entradas = self._leer_archivo(ruta)
                    quedan = [e for e in entradas
                              if not any(coincide(t) for t in self._textos(e))]
                    if len(quedan) == len(entradas):
                        continue
                    borradas += len(entradas) - len(quedan)
                    if not quedan:
                        ruta.unlink()
                        continue
                    fd, tmp = tempfile.mkstemp(dir=str(self.dir), prefix="diario-",
                                               suffix=".tmp")
                    try:
                        with os.fdopen(fd, "w", encoding="utf-8") as f:
                            for e in quedan:
                                f.write(json.dumps(e, ensure_ascii=False) + "\n")
                            f.flush()
                            os.fsync(f.fileno())
                        os.replace(tmp, str(ruta))
                    except BaseException:
                        with contextlib.suppress(OSError):
                            os.remove(tmp)
                        raise
        except (OSError, FileLockTimeout) as e:
            logger.warning(f"No se pudo reescribir el diario: {e}")
        return borradas

    def borrar_todo(self) -> int:
        """Borra el diario entero. Devuelve cuántos archivos quedaron SIN borrar."""
        try:
            with FileLock(str(self._lock_path), timeout=5):
                for ruta in self._archivos():
                    with contextlib.suppress(OSError):
                        ruta.unlink()
        except FileLockTimeout as e:
            logger.warning(f"No se pudo borrar el diario: {e}")
        return len(self._archivos())
