"""
JARVIS Local - Perfil del usuario (memoria persistente, Fase 2)

`data/perfil.json`: quién es el usuario para Jarvis — nombre, proyectos,
preferencias y rutinas. Lo rellenan la herramienta `recordar` (clasificando el
dato) y el resumen de cada sesión (memory_context/resumen.py).

Escritura ATÓMICA: se escribe un temporal en el mismo directorio y se
sustituye con `os.replace`, bajo un lock de archivo. Un corte de luz a mitad
de escritura deja el perfil anterior entero, nunca uno a medias. Cada cambio
relee el disco dentro del lock (la CLI y el robot pueden compartir `data/`).

Todo es local. Ningún dato entra sin pasar por `redact_secrets`.
"""
import contextlib
import copy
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

logger = get_logger("storage.perfil")

CATEGORIAS = ("proyectos", "preferencias", "rutinas")
MAX_POR_CATEGORIA = 30
MAX_TEXTO = 200
MAX_NOMBRE = 60
VERSION = 1


def _vacio() -> dict:
    return {"nombre": "", "proyectos": [], "preferencias": [], "rutinas": []}


def limpiar_texto(texto, maximo: int = MAX_TEXTO) -> str:
    """Una línea, sin secretos y acotada. "" si no queda nada útil."""
    if not isinstance(texto, str):
        return ""
    plano = " ".join(texto.split())
    plano, _ = redact_secrets(plano)
    return plano[:maximo].strip()


def _normalizar(datos) -> dict:
    """Deja solo el esquema conocido, con tipos y tamaños válidos."""
    limpio = _vacio()
    if not isinstance(datos, dict):
        return limpio
    limpio["nombre"] = limpiar_texto(datos.get("nombre", ""), MAX_NOMBRE)
    for cat in CATEGORIAS:
        vistos: set[str] = set()
        valores = datos.get(cat, [])
        for valor in valores if isinstance(valores, list) else []:
            texto = limpiar_texto(valor)
            if texto and texto.casefold() not in vistos:
                vistos.add(texto.casefold())
                limpio[cat].append(texto)
        limpio[cat] = limpio[cat][:MAX_POR_CATEGORIA]
    return limpio


class PerfilStore:
    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._path = self.data_dir / "perfil.json"
        self._lock_path = self.data_dir / "perfil.lock"

    # ── lectura ─────────────────────────────────────────────────────────

    def _leer(self) -> dict:
        """Lee el disco SIN lock (lo toma quien llama si va a escribir)."""
        if not self._path.exists():
            return _vacio()
        try:
            crudo = json.loads(self._path.read_text(encoding="utf-8"))
            if not isinstance(crudo, dict):
                raise ValueError("perfil.json no es un objeto")
        except (json.JSONDecodeError, ValueError, UnicodeDecodeError):
            marca = datetime.now().strftime("%Y%m%d-%H%M%S")
            corrupto = self.data_dir / f"perfil.corrupt-{marca}.json"
            with contextlib.suppress(OSError):
                shutil.move(str(self._path), str(corrupto))
            logger.warning(f"Perfil corrupto. Movido a {corrupto.name}. Iniciando vacio.")
            return _vacio()
        except OSError as e:
            logger.warning(f"No se pudo leer perfil.json ({e}); se usa un perfil vacio.")
            return _vacio()
        return _normalizar(crudo)

    def datos(self) -> dict:
        """Copia del perfil actual en disco."""
        return copy.deepcopy(self._leer())

    def vacio(self) -> bool:
        d = self._leer()
        return not d["nombre"] and not any(d[c] for c in CATEGORIAS)

    # ── escritura atómica ───────────────────────────────────────────────

    def _escribir(self, datos: dict) -> None:
        cuerpo = {"version": VERSION,
                  "updated_at": datetime.now(UTC).isoformat(),
                  **_normalizar(datos)}
        fd, tmp_path = tempfile.mkstemp(dir=str(self.data_dir), prefix="perfil-",
                                        suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(cuerpo, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, str(self._path))
        except BaseException:
            with contextlib.suppress(OSError):
                os.remove(tmp_path)
            raise

    def _mutar(self, fn) -> bool:
        """Relee, aplica `fn(datos) -> bool` (¿cambió algo?) y escribe, todo
        dentro del lock. Devuelve True solo si el cambio quedó en disco."""
        try:
            with FileLock(str(self._lock_path), timeout=5):
                datos = self._leer()
                if not fn(datos):
                    return False
                self._escribir(datos)
                return True
        except FileLockTimeout:
            logger.warning("No se pudo adquirir el lock de perfil.json (contención); "
                           "este cambio no se persistió.")
            return False

    def set_nombre(self, nombre: str) -> bool:
        limpio = limpiar_texto(nombre, MAX_NOMBRE)
        if not limpio:
            return False

        def _fn(d: dict) -> bool:
            if d["nombre"] == limpio:
                return False
            d["nombre"] = limpio
            return True
        return self._mutar(_fn)

    def agregar(self, categoria: str, texto: str) -> bool:
        """Añade un dato a una categoría. False si ya estaba, no cabe o es vacío."""
        if categoria not in CATEGORIAS:
            return False
        limpio = limpiar_texto(texto)
        if not limpio:
            return False

        def _fn(d: dict) -> bool:
            lista = d[categoria]
            if categoria == "proyectos":
                # El ÚLTIMO proyecto es el actual: uno nuevo (o uno retomado)
                # pasa al final y, si no cabe, desplaza al más antiguo.
                previo = [v for v in lista if v.casefold() == limpio.casefold()]
                if previo and lista[-1] == previo[0]:
                    return False
                for v in previo:
                    lista.remove(v)
                lista.append(limpio)
                del lista[:-MAX_POR_CATEGORIA]
                return True
            if len(lista) >= MAX_POR_CATEGORIA:
                return False
            if any(v.casefold() == limpio.casefold() for v in lista):
                return False
            lista.append(limpio)
            return True
        return self._mutar(_fn)

    def fusionar(self, parcial: dict, max_por_categoria: int = 3) -> int:
        """Incorpora lo extraído de una sesión. Devuelve cuántos datos entraron.

        `parcial` viene de un LLM: se acota (pocos datos por sesión) y el
        nombre solo se fija si el perfil aún no tiene uno.
        """
        if not isinstance(parcial, dict):
            return 0
        nuevos = 0
        nombre = limpiar_texto(parcial.get("nombre", ""), MAX_NOMBRE)
        if nombre and not self._leer()["nombre"] and self.set_nombre(nombre):
            nuevos += 1
        for cat in CATEGORIAS:
            valores = parcial.get(cat, [])
            if not isinstance(valores, list):
                continue
            for valor in valores[:max_por_categoria]:
                if self.agregar(cat, valor):
                    nuevos += 1
        return nuevos

    def buscar(self, coincide) -> list[str]:
        """Datos del perfil para los que `coincide(texto)` es verdadero."""
        d = self._leer()
        hallados = [d["nombre"]] if d["nombre"] and coincide(d["nombre"]) else []
        for cat in CATEGORIAS:
            hallados += [v for v in d[cat] if coincide(v)]
        return hallados

    def quitar(self, coincide) -> list[str]:
        """Borra los datos para los que `coincide(texto)` es verdadero y
        devuelve los que borró."""
        borrados: list[str] = []

        def _fn(d: dict) -> bool:
            if d["nombre"] and coincide(d["nombre"]):
                borrados.append(d["nombre"])
                d["nombre"] = ""
            for cat in CATEGORIAS:
                fuera = [v for v in d[cat] if coincide(v)]
                if fuera:
                    borrados.extend(fuera)
                    d[cat] = [v for v in d[cat] if not coincide(v)]
            return bool(borrados)
        return borrados if self._mutar(_fn) else []

    def limpiar(self) -> bool:
        """Borra el perfil entero. True si ya no queda archivo."""
        try:
            with FileLock(str(self._lock_path), timeout=5), \
                    contextlib.suppress(FileNotFoundError):
                self._path.unlink()
        except FileLockTimeout:
            logger.warning("No se pudo adquirir el lock de perfil.json (contención); "
                           "el perfil no se borró.")
        return not self._path.exists()
