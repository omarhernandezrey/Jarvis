"""Avisos locales a Jarvis (`jarvis-avisa`): servidor en socket UNIX y cliente.

Un proceso externo (p. ej. un hook de Claude Code) le pide a Jarvis que diga algo en voz
alta. Seguridad:
- socket UNIX en `$XDG_RUNTIME_DIR/jarvis.sock` (directorio 0700 del usuario), permisos 0600;
- token aleatorio generado en el primer arranque y guardado con 0600 FUERA del repo
  (`$XDG_CONFIG_HOME/jarvis/avisa.token`); sin token válido se rechaza;
- petición y texto con límite estricto (se rechazan, no se recortan) y texto saneado.
El servidor no depende de Qt: entrega `(texto, emocion)` a un callback.
"""
from __future__ import annotations

import contextlib
import hmac
import json
import logging
import os
import re
import secrets
import socket
import sys
import threading
from collections.abc import Callable
from pathlib import Path

log = logging.getLogger(__name__)

MAX_TEXTO = 400            # caracteres del aviso
MAX_PETICION = 4096        # bytes de la petición completa
TIMEOUT_CONEXION = 2.0     # segundos para recibir la petición
EMOCIONES_DEFECTO = (
    "felicidad", "sorpresa", "tristeza", "curiosidad", "coqueteria", "guino",
    "sueno", "risa", "confusion", "pensamiento", "entusiasmo",
)
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]+")


class AvisoInvalido(ValueError):
    """Petición rechazada (token, tamaño, emoción...)."""


def emociones_validas() -> tuple[str, ...]:
    """Lista de emociones del contrato del robot (`contrato.json`); respaldo fijo si falta."""
    ruta = (Path(__file__).resolve().parents[1] / "robot_web" / "src" / "lib" / "robot"
            / "contrato.json")
    try:
        datos = json.loads(ruta.read_text(encoding="utf-8"))
        nombres = tuple(str(k) for k in datos["emociones"])
        if nombres:
            return nombres
    except (OSError, ValueError, KeyError, TypeError):
        log.debug("contrato.json no disponible; uso la lista de respaldo")
    return EMOCIONES_DEFECTO


def sanear_texto(texto: object) -> str:
    """Quita caracteres de control, colapsa espacios y valida el límite (sin recortar)."""
    if not isinstance(texto, str):
        raise AvisoInvalido("el texto debe ser una cadena")
    limpio = " ".join(_CONTROL.sub(" ", texto).split())
    if not limpio:
        raise AvisoInvalido("texto vacío")
    if len(limpio) > MAX_TEXTO:
        raise AvisoInvalido(f"texto demasiado largo (máx. {MAX_TEXTO} caracteres)")
    return limpio


def validar_emocion(emocion: object, validas: tuple[str, ...] | None = None) -> str | None:
    if emocion is None or emocion == "":
        return None
    if not isinstance(emocion, str) or emocion not in (validas or emociones_validas()):
        raise AvisoInvalido("emoción desconocida")
    return emocion


# ── rutas y token ───────────────────────────────────────────────────────
def ruta_socket() -> Path:
    base = os.environ.get("XDG_RUNTIME_DIR")
    if base:
        return Path(base) / "jarvis.sock"
    return Path.home() / ".local" / "state" / "jarvis" / "jarvis.sock"


def ruta_token() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "jarvis" / "avisa.token"


def obtener_token(ruta: Path | None = None, crear: bool = True) -> str:
    """Lee el token; si no existe y `crear`, lo genera con permisos 0600 (directorio 0700)."""
    ruta = ruta or ruta_token()
    try:
        token = ruta.read_text(encoding="utf-8").strip()
        if token:
            with contextlib.suppress(OSError):          # un token ajeno-legible se cierra
                if ruta.stat().st_mode & 0o077:
                    os.chmod(ruta, 0o600)
            return token
    except FileNotFoundError:
        pass
    if not crear:
        raise AvisoInvalido(f"no hay token en {ruta}: arranca el robot de Jarvis primero")
    ruta.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with contextlib.suppress(OSError):                  # mkdir no toca un directorio previo
        if ruta.parent.stat().st_mode & 0o077:
            os.chmod(ruta.parent, 0o700)
    token = secrets.token_urlsafe(32)
    # Creación atómica: se escribe un temporal 0600 (O_EXCL) y se publica con
    # os.link, que falla si otro proceso ya creó el token (entonces se usa el suyo).
    tmp = ruta.with_name(f"{ruta.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(token + "\n")
        try:
            os.link(tmp, ruta)
        except FileExistsError:
            existente = ruta.read_text(encoding="utf-8").strip()
            if existente:
                return existente
            os.replace(tmp, ruta)                       # archivo vacío/truncado: se sustituye
        except OSError:                                 # sistema de archivos sin hardlinks
            os.replace(tmp, ruta)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink()
    os.chmod(ruta, 0o600)
    return token


# ── servidor ────────────────────────────────────────────────────────────
class ServidorAvisos:
    def __init__(self, al_avisar: Callable[[str, str | None], None], *,
                 ruta: Path | None = None, token: str | None = None) -> None:
        self._al_avisar = al_avisar
        self.ruta = ruta or ruta_socket()
        self._token = token or obtener_token()
        self._sock: socket.socket | None = None
        self._hilo: threading.Thread | None = None
        self._emociones = emociones_validas()

    def iniciar(self) -> None:
        self.ruta.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self.ruta.exists() or self.ruta.is_symlink():
            self.ruta.unlink()
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old = os.umask(0o177)
        try:
            s.bind(str(self.ruta))
        finally:
            os.umask(old)
        os.chmod(self.ruta, 0o600)
        s.listen(8)
        self._sock = s
        self._hilo = threading.Thread(target=self._bucle, name="jarvis-avisos", daemon=True)
        self._hilo.start()
        log.info("Avisos escuchando en %s", self.ruta)

    def detener(self) -> None:
        s, self._sock = self._sock, None
        if s is not None:
            try:
                s.close()
            finally:
                self.ruta.unlink(missing_ok=True)

    def _bucle(self) -> None:
        while (s := self._sock) is not None:
            try:
                conn, _ = s.accept()
            except OSError:
                return
            threading.Thread(target=self._atender, args=(conn,), daemon=True).start()

    def _atender(self, conn: socket.socket) -> None:
        with conn:
            try:
                conn.settimeout(TIMEOUT_CONEXION)
                respuesta = self.procesar(self._leer(conn))
            except (OSError, AvisoInvalido) as e:
                respuesta = {"ok": False, "error": str(e) or "error de lectura"}
            except Exception:  # nunca tumbar el hilo por una petición mala
                log.exception("Fallo atendiendo un aviso")
                respuesta = {"ok": False, "error": "error interno"}
            with contextlib.suppress(OSError):
                conn.sendall((json.dumps(respuesta) + "\n").encode())

    @staticmethod
    def _leer(conn: socket.socket) -> bytes:
        datos = b""
        while b"\n" not in datos:
            trozo = conn.recv(1024)
            if not trozo:
                break
            datos += trozo
            if len(datos) > MAX_PETICION:
                raise AvisoInvalido("petición demasiado grande")
        return datos

    def procesar(self, crudo: bytes) -> dict[str, object]:
        """Valida una petición (token primero) y la entrega al callback."""
        try:
            if len(crudo) > MAX_PETICION:
                raise AvisoInvalido("petición demasiado grande")
            try:
                msg = json.loads(crudo.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                raise AvisoInvalido("petición no es JSON válido") from None
            if not isinstance(msg, dict):
                raise AvisoInvalido("petición no es un objeto JSON")
            token = msg.get("token")
            if not isinstance(token, str) or not hmac.compare_digest(
                    token.encode(), self._token.encode()):
                raise AvisoInvalido("token inválido")
            texto = sanear_texto(msg.get("texto"))
            emocion = validar_emocion(msg.get("emocion"), self._emociones)
        except AvisoInvalido as e:
            return {"ok": False, "error": str(e)}
        self._al_avisar(texto, emocion)
        return {"ok": True}


# ── cliente (`jarvis-avisa`) ────────────────────────────────────────────
def enviar_aviso(texto: str, emocion: str | None = None, *, ruta: Path | None = None,
                 token: str | None = None, timeout: float = 5.0) -> dict[str, object]:
    texto = sanear_texto(texto)
    emocion = validar_emocion(emocion)
    token = token or obtener_token(crear=False)
    ruta = ruta or ruta_socket()
    peticion = json.dumps({"token": token, "texto": texto, "emocion": emocion}) + "\n"
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        try:
            s.connect(str(ruta))
        except OSError as e:
            raise AvisoInvalido(f"Jarvis no está escuchando en {ruta} ({e.strerror})") from e
        s.sendall(peticion.encode())
        datos = b""
        while b"\n" not in datos:
            trozo = s.recv(1024)
            if not trozo:
                break
            datos += trozo
    try:
        resp = json.loads(datos.decode("utf-8"))
    except ValueError:
        raise AvisoInvalido("respuesta ilegible de Jarvis") from None
    return resp if isinstance(resp, dict) else {"ok": False, "error": "respuesta ilegible"}


def main(argv: list[str] | None = None) -> int:
    import argparse
    p = argparse.ArgumentParser(prog="jarvis-avisa",
                                description="Pide a Jarvis que diga un aviso en voz alta.")
    p.add_argument("texto", help=f"mensaje (máx. {MAX_TEXTO} caracteres)")
    p.add_argument("--emocion", default=None,
                   help="emoción del gesto: " + ", ".join(emociones_validas()))
    args = p.parse_args(argv)
    try:
        resp = enviar_aviso(args.texto, args.emocion)
    except AvisoInvalido as e:
        print(f"jarvis-avisa: {e}", file=sys.stderr)
        return 1
    if not resp.get("ok"):
        print(f"jarvis-avisa: rechazado: {resp.get('error')}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
