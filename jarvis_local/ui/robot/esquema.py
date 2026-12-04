"""Esquema `jarvis://robot/...`: sirve la escena del robot desde `robot_web/app/`.

Chromium no deja hacer `fetch()` sobre file://, y three.js carga el GLB y el
decodificador Draco con fetch: por eso la escena va por un esquema propio, seguro
y local. Solo se sirven archivos que estén DENTRO de la carpeta raíz.
"""
from __future__ import annotations

import logging
from pathlib import Path, PurePosixPath
from urllib.parse import unquote

log = logging.getLogger(__name__)

ESQUEMA = b"jarvis"
HOST = "robot"
RAIZ_APP = Path(__file__).resolve().parents[3] / "robot_web" / "app"
# Lo sirve Qt desde sus recursos (módulo QtWebChannel), no está en app/.
QWEBCHANNEL_JS = "qwebchannel.js"
QRC_QWEBCHANNEL = ":/qtwebchannel/qwebchannel.js"

TIPOS: dict[str, bytes] = {
    ".html": b"text/html",
    ".js": b"text/javascript",
    ".wasm": b"application/wasm",
    ".glb": b"model/gltf-binary",
    ".json": b"application/json",
    ".png": b"image/png",
}


def tipo_mime(nombre: str) -> bytes | None:
    """Tipo MIME por extensión; None si la extensión no está permitida."""
    return TIPOS.get(PurePosixPath(nombre).suffix.lower())


def resolver_ruta(raiz: Path, ruta_url: str) -> Path | None:
    """Ruta de la URL -> archivo dentro de `raiz`, o None si sale de ella o no existe.

    Rechaza `..`, rutas absolutas disfrazadas y extensiones no permitidas.
    """
    relativa = unquote(ruta_url or "").lstrip("/") or "index.html"
    if "\x00" in relativa or "\\" in relativa:
        return None
    partes = PurePosixPath(relativa).parts
    if any(p in ("..", ".") for p in partes) or tipo_mime(relativa) is None:
        return None
    raiz = raiz.resolve()
    destino = raiz.joinpath(*partes).resolve()
    if not destino.is_relative_to(raiz) or not destino.is_file():
        return None
    return destino


def registrar_esquema() -> None:
    """Debe llamarse ANTES de crear la QApplication (lo exige Qt)."""
    from PySide6.QtWebEngineCore import QWebEngineUrlScheme

    if QWebEngineUrlScheme.schemeByName(ESQUEMA).name() == ESQUEMA:
        return
    esquema = QWebEngineUrlScheme(ESQUEMA)
    esquema.setSyntax(QWebEngineUrlScheme.Syntax.Host)
    f = QWebEngineUrlScheme.Flag
    esquema.setFlags(f.SecureScheme | f.LocalScheme | f.CorsEnabled | f.FetchApiAllowed)
    QWebEngineUrlScheme.registerScheme(esquema)


def crear_manejador(raiz: Path = RAIZ_APP):
    """QWebEngineUrlSchemeHandler que sirve `raiz` (import diferido de QtWebEngine)."""
    from PySide6.QtCore import QBuffer, QByteArray, QFile, QIODevice
    from PySide6.QtWebEngineCore import QWebEngineUrlRequestJob, QWebEngineUrlSchemeHandler

    class Manejador(QWebEngineUrlSchemeHandler):
        def requestStarted(self, job: QWebEngineUrlRequestJob) -> None:  # noqa: N802 (API Qt)
            url = job.requestUrl()
            ruta = url.path()
            if url.host() != HOST:
                job.fail(QWebEngineUrlRequestJob.Error.UrlNotFound)
                return
            if ruta.lstrip("/") == QWEBCHANNEL_JS:
                f = QFile(QRC_QWEBCHANNEL)
                if not f.open(QIODevice.OpenModeFlag.ReadOnly):
                    job.fail(QWebEngineUrlRequestJob.Error.UrlNotFound)
                    return
                datos = bytes(f.readAll().data())
                f.close()
                mime = TIPOS[".js"]
            else:
                archivo = resolver_ruta(raiz, ruta)
                if archivo is None:
                    log.warning("robot: ruta rechazada o inexistente: %s", ruta)
                    job.fail(QWebEngineUrlRequestJob.Error.UrlNotFound)
                    return
                try:
                    datos = archivo.read_bytes()
                except OSError as e:
                    log.warning("robot: no se pudo leer %s: %s", archivo, e)
                    job.fail(QWebEngineUrlRequestJob.Error.RequestFailed)
                    return
                mime = tipo_mime(archivo.name) or b"application/octet-stream"
            buf = QBuffer(job)
            buf.setData(QByteArray(datos))
            buf.open(QIODevice.OpenModeFlag.ReadOnly)
            job.reply(mime, buf)

    return Manejador()
