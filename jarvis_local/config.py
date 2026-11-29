"""
JARVIS Local - Configuracion
Carga configuraciones desde config.yaml.
"""
import os
import subprocess
import sys
from pathlib import Path

import yaml

# Raiz del PROYECTO (la carpeta que contiene el paquete jarvis_local/): de aqui
# salen config.yaml y secrets.yaml, que son del codigo, no del usuario.
_PROYECTO = Path(__file__).resolve().parent.parent

# BASE_DIR es donde JARVIS ESCRIBE: data/ (historial, memorias, tokens) y logs/
# (auditoria, trazas). Se puede mover con JARVIS_BASE_DIR. La usan los tests
# para apuntar a una carpeta temporal: sin ella, correr la suite escribia en el
# historial REAL del usuario (expulsando conversaciones por el recorte de
# `max_history`), ensuciaba logs/audit.jsonl (que consulta `jarvis doctor`) y
# se llevaba por delante el token de Spotify cacheado.
_BASE_DIR_ENV = os.environ.get("JARVIS_BASE_DIR", "").strip()
BASE_DIR = Path(_BASE_DIR_ENV).resolve() if _BASE_DIR_ENV else _PROYECTO
CONFIG_FILE = _PROYECTO / "config.yaml"

IS_WINDOWS = sys.platform == "win32"

# Nombre de la carpeta en Windows (%USERPROFILE%\<nombre>), clave que le pasa
# xdg-user-dir en Linux, y nombre de respaldo si xdg-user-dir no responde
# (ej. maquina sin entorno grafico). En Linux estas carpetas suelen estar en
# el idioma del sistema (~/Documentos, no ~/Documents), por eso no se puede
# hardcodear un solo nombre para los dos SO.
_USER_DIRS = {
    "documents": ("Documents", "DOCUMENTS", "Documentos"),
    "downloads": ("Downloads", "DOWNLOAD", "Descargas"),
    "desktop": ("Desktop", "DESKTOP", "Escritorio"),
    "music": ("Music", "MUSIC", "Musica"),
    "pictures": ("Pictures", "PICTURES", "Imagenes"),
    "videos": ("Videos", "VIDEOS", "Videos"),
}


def user_dir(kind: str) -> str:
    """Ruta a Documentos/Descargas/Escritorio/Musica/Imagenes/Videos del
    usuario, resuelta para el SO y el idioma real de esta maquina."""
    win_name, xdg_key, fallback = _USER_DIRS[kind]
    if IS_WINDOWS:
        return str(Path(os.environ.get("USERPROFILE", "~")) / win_name)
    try:
        out = subprocess.run(["xdg-user-dir", xdg_key], capture_output=True,
                             text=True, timeout=5)
        resolved = out.stdout.strip()
        if resolved:
            return resolved
    except (OSError, subprocess.SubprocessError):
        pass
    return str(Path.home() / fallback)


# Como nombra la gente (y el modelo) esas carpetas, sin tildes y en minuscula.
_ALIAS_CARPETAS = {
    "documents": ("documentos", "documents", "mis documentos"),
    "downloads": ("descargas", "downloads", "mis descargas"),
    "desktop": ("escritorio", "desktop"),
    "music": ("musica", "music"),
    "pictures": ("imagenes", "pictures", "fotos"),
    "videos": ("videos",),
}


def _sin_tildes(texto: str) -> str:
    import unicodedata
    plano = unicodedata.normalize("NFD", texto.strip().lower())
    return "".join(c for c in plano if unicodedata.category(c) != "Mn")


def _carpeta_por_nombre(nombre: str) -> str | None:
    """Ruta de la carpeta de usuario que se llama `nombre`, o None."""
    clave = _sin_tildes(nombre)
    for kind, alias in _ALIAS_CARPETAS.items():
        ruta = user_dir(kind)
        if clave in alias or clave == _sin_tildes(Path(ruta).name):
            return ruta
    return None


def resolver_ruta_usuario(path_str: str) -> str:
    """Traduce una ruta dicha de palabra a la ruta real en esta maquina.

    «Descargas», «descargas/facturas» o «~/Descargas» apuntan a la carpeta de
    descargas del usuario; «Documentos» es la carpeta de documentos y no
    `Documentos/Documentos`. Lo demas se devuelve igual: una ruta relativa
    cualquiera se sigue anclando a Documentos en `is_within_allowed`, y aqui
    no se concede ningun permiso — la ruta resultante pasa por ese mismo
    filtro de carpetas permitidas.
    """
    texto = (path_str or "").strip()
    if not texto:
        return texto
    if texto == "~" or texto[:2] in ("~/", "~\\"):
        texto = str(Path.home() / texto[2:]) if len(texto) > 2 else str(Path.home())
    ruta = Path(texto)
    if ruta.is_absolute() or not ruta.parts:
        return str(ruta)
    base = _carpeta_por_nombre(ruta.parts[0])
    if base is None:
        return texto
    # Una subcarpeta real de Documentos con ese mismo nombre tiene prioridad.
    if (Path(user_dir("documents")) / ruta).exists():
        return texto
    return str(Path(base).joinpath(*ruta.parts[1:]))

DEFAULT_CONFIG = {
    "ollama": {
        "host": "http://localhost:11434",
        # Modelo unico por defecto (chat + routing): JARVIS debe funcionar solo
        # con llama3.2:3b instalado. qwen2.5:3b es opcional (fallback del router).
        "model": "llama3.2:3b",
        "agent_model": "llama3.2:3b",
        "timeout": 600,
        "num_ctx": 4096,
    },
    "jarvis": {
        "name": "JARVIS",
        "language": "es",
        "max_history": 20,
    },
    "logging": {
        "dir": str(BASE_DIR / "logs"),
        "actions_log": "actions.log",
        "errors_log": "errors.log",
    },
}


class ConfigManager:
    """Gestiona la configuración y secretos de forma segura."""

    _instance = None
    _config_cache = None
    _secrets_cache = None

    @classmethod
    def get_instance(cls):
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def get_config(self) -> dict:
        if ConfigManager._config_cache is None:
            ConfigManager._config_cache = self._load_config()
        return ConfigManager._config_cache

    def reload_config(self) -> dict:
        ConfigManager._config_cache = None
        return self.get_config()

    def get_secrets(self) -> dict:
        """Carga secrets.yaml (API keys, correo). Devuelve {} si no existe."""
        if ConfigManager._secrets_cache is None:
            secrets_file = _PROYECTO / "secrets.yaml"
            if secrets_file.exists():
                with open(secrets_file, encoding="utf-8") as f:
                    ConfigManager._secrets_cache = yaml.safe_load(f) or {}
            else:
                ConfigManager._secrets_cache = {}
        return ConfigManager._secrets_cache

    def reload_secrets(self) -> dict:
        ConfigManager._secrets_cache = None
        return self.get_secrets()

    @staticmethod
    def _load_config() -> dict:
        cfg = DEFAULT_CONFIG.copy()
        if CONFIG_FILE.exists():
            with open(CONFIG_FILE, encoding="utf-8") as f:
                user_cfg = yaml.safe_load(f) or {}
                ConfigManager._deep_merge(cfg, user_cfg)
        ConfigManager._apply_env_overrides(cfg)
        return cfg

    @staticmethod
    def _apply_env_overrides(cfg: dict) -> None:
        """Permite cambiar el modelo del agente o del chat sin editar
        config.yaml. Útil para A/B de modelos y para volver a un modelo
        anterior al instante:

            JARVIS_AGENT_MODEL=qwen2.5:3b python -m jarvis_local.cli
            JARVIS_CHAT_MODEL=qwen2.5:3b  ...

        Mapeo:
            JARVIS_AGENT_MODEL -> ollama.agent_model  (routing / tool calling)
            JARVIS_CHAT_MODEL  -> ollama.model        (conversación)
        """
        env_map = {
            "JARVIS_AGENT_MODEL": "agent_model",
            "JARVIS_CHAT_MODEL": "model",
        }
        overrides = {clave: os.environ[var].strip()
                     for var, clave in env_map.items()
                     if os.environ.get(var, "").strip()}
        if overrides:
            cfg.setdefault("ollama", {}).update(overrides)

    @staticmethod
    def _deep_merge(base: dict, override: dict) -> None:
        for key, value in override.items():
            if key in base and isinstance(base[key], dict) and isinstance(value, dict):
                ConfigManager._deep_merge(base[key], value)
            else:
                base[key] = value


# Funciones de compatibilidad con código existente
def get_config() -> dict:
    return ConfigManager.get_instance().get_config()


def reload_config() -> dict:
    return ConfigManager.get_instance().reload_config()


def get_secrets() -> dict:
    return ConfigManager.get_instance().get_secrets()


def reload_secrets() -> dict:
    return ConfigManager.get_instance().reload_secrets()
