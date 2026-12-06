"""
JARVIS Local - Autorizacion de Google para Gmail (solo lectura)

Flujo OAuth LOCAL para que `correos_recientes` pueda leer la bandeja:

    python -m jarvis_local.tools.gauth

Reutiliza el cliente OAuth de Google Calendar (`jarvis_local/credentials.json`,
ver `tools/gcalendar.py`) pero guarda el permiso en un token APARTE
(`token_gmail.json`, en .gitignore) con el scope `gmail.readonly`. El token de
Calendar no se toca: pedirle un scope que no tiene lo invalidaria y dejaria
sin agenda a JARVIS.

Limite: la primera vez el usuario tiene que aprobar el acceso en el navegador.
Nada de este modulo abre el navegador salvo `autorizar_gmail()` / `main()`.
"""
from __future__ import annotations

import contextlib
import os
import sys
from pathlib import Path

from jarvis_local.config import BASE_DIR
from jarvis_local.tools import gcalendar
from jarvis_local.tools.gcalendar import ReauthRequired

GMAIL_SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]
GMAIL_TOKEN_FILE = BASE_DIR / "token_gmail.json"

COMANDO = "python -m jarvis_local.tools.gauth"
MSG_AUTORIZA_GMAIL = f"Autoriza Gmail con: {COMANDO}"

MSG_FALTAN_LIBRERIAS = (
    "Faltan las librerías de Google. Instálalas con:\n"
    "  pip install google-api-python-client google-auth-oauthlib")
MSG_FALTA_CLIENTE = (
    "Falta el cliente OAuth de Google. Pasos:\n"
    "  1. Cree credenciales OAuth (app de escritorio) en "
    "console.cloud.google.com/apis/credentials\n"
    "  2. Active la API de Gmail en ese proyecto\n"
    "  3. Guarde el JSON descargado como jarvis_local/credentials.json\n"
    f"  4. Ejecute: {COMANDO}")


def _guardar_token(token_file: Path, contenido: str) -> None:
    # Se crea ya con 0600 (sin ventana 0644); si existía con otro modo, se corrige.
    fd = os.open(token_file, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(contenido)
    with contextlib.suppress(OSError):   # en Windows chmod no restringe
        os.chmod(token_file, 0o600)


def cargar_credenciales(token_file: Path, scopes: list[str]):
    """Credenciales de Google SIN interaccion, refrescando el token si caduco.

    Lanza `ReauthRequired` si no hay token o no se puede refrescar: nunca abre
    el navegador por su cuenta (eso es trabajo de `autorizar`)."""
    from google.auth.exceptions import RefreshError
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    if not token_file.exists():
        raise ReauthRequired("sin token")
    try:
        creds = Credentials.from_authorized_user_file(str(token_file), scopes)
    except ValueError as e:              # archivo corrupto o incompleto
        raise ReauthRequired(f"token ilegible: {e}") from e
    if creds.valid:
        return creds
    if not (creds.expired and creds.refresh_token):
        raise ReauthRequired("sin token valido")
    try:
        creds.refresh(Request())
    except RefreshError as e:
        token_file.unlink(missing_ok=True)   # revocado: el archivo ya no sirve
        raise ReauthRequired(str(e)) from e
    _guardar_token(token_file, creds.to_json())
    return creds


def autorizar(token_file: Path, scopes: list[str]) -> None:
    """Corre el flujo OAuth en el navegador y guarda el token. Interactivo."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    flow = InstalledAppFlow.from_client_secrets_file(
        str(gcalendar.CREDENTIALS_FILE), scopes)
    creds = flow.run_local_server(port=0)
    _guardar_token(token_file, creds.to_json())


def autorizar_gmail() -> tuple[bool, str]:
    """Autoriza la lectura de Gmail. Devuelve (ok, mensaje para el usuario)."""
    try:
        import google_auth_oauthlib  # noqa: F401
        import googleapiclient  # noqa: F401
    except ImportError:
        return False, MSG_FALTAN_LIBRERIAS
    if not gcalendar.CREDENTIALS_FILE.exists():
        return False, MSG_FALTA_CLIENTE
    try:
        autorizar(GMAIL_TOKEN_FILE, GMAIL_SCOPES)
    except Exception as e:
        return False, f"No se pudo autorizar Gmail: {e}\nReintente con: {COMANDO}"
    return True, ("Gmail autorizado (solo lectura), señor. "
                  "Ya puedo consultar sus correos recientes.")


def main() -> int:
    ok, mensaje = autorizar_gmail()
    print(mensaje)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
