"""Redacción de secretos: español con contexto y falsos positivos (revisión)."""
import pytest

from jarvis_local.safety.secrets import redact_secrets


@pytest.mark.parametrize("texto,secreto", [
    ("mi contraseña es hunter2abc9", "hunter2abc9"),
    ("clave: Abc12345xyz", "Abc12345xyz"),
    ("pin 482913", "482913"),
    ("el código de verificación es 123456", "123456"),
    ("gmail app password: abcd efgh ijkl mnop", "abcd efgh ijkl mnop"),
])
def test_redacta_secretos_en_espanol_y_gmail_con_contexto(texto, secreto):
    redactado, n = redact_secrets(texto)
    assert n >= 1 and secreto not in redactado


@pytest.mark.parametrize("texto", [
    "esto sera algo para todo",
    "databases-are-fine",
    "la clave es importante",
    "el pin es 12",
    "xACabcdefabcdefabcdefabcdefabcdefabcdef0",
])
def test_no_redacta_falsos_positivos(texto):
    assert redact_secrets(texto) == (texto, 0)


def test_twilio_y_ses_reales_siguen_redactados():
    assert redact_secrets("sid AC" + "a1" * 16)[1] == 1
    assert redact_secrets("smtp ses-us-east1")[1] == 1
