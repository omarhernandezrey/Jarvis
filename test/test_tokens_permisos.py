"""Permisos y atomicidad de los tokens en disco (revisión)."""
from __future__ import annotations

import os
import threading

import pytest

from jarvis_local.avisos import obtener_token
from jarvis_local.tools import gauth

pytestmark = pytest.mark.skipif(os.name != "posix", reason="modos POSIX")


def test_gauth_token_nace_0600_y_corrige_uno_abierto(tmp_path):
    f = tmp_path / "token.json"
    gauth._guardar_token(f, "{}")  # noqa: SLF001
    assert (f.stat().st_mode & 0o777) == 0o600
    f.chmod(0o644)
    gauth._guardar_token(f, '{"a": 1}')  # noqa: SLF001
    assert (f.stat().st_mode & 0o777) == 0o600 and f.read_text() == '{"a": 1}'


def test_gauth_no_tiene_ventana_0644(tmp_path, monkeypatch):
    modos: list[int] = []
    real = os.open

    def _espia(path, flags, mode=0o777, *a, **k):
        modos.append(mode)
        return real(path, flags, mode, *a, **k)
    monkeypatch.setattr(gauth.os, "open", _espia)
    gauth._guardar_token(tmp_path / "t.json", "x")  # noqa: SLF001
    assert modos == [0o600]


def test_avisos_corrige_token_y_directorio_abiertos(tmp_path):
    d = tmp_path / "jarvis"
    d.mkdir(mode=0o755)
    d.chmod(0o755)
    ruta = d / "avisa.token"
    ruta.write_text("tok-existente\n")
    ruta.chmod(0o644)
    assert obtener_token(ruta) == "tok-existente"
    assert (ruta.stat().st_mode & 0o777) == 0o600
    ruta.unlink()
    obtener_token(ruta)
    assert (d.stat().st_mode & 0o777) == 0o700


def test_avisos_creacion_concurrente_converge_en_un_token(tmp_path):
    ruta = tmp_path / "x" / "avisa.token"
    resultados: list[str] = []
    hilos = [threading.Thread(target=lambda: resultados.append(obtener_token(ruta))) for _ in range(8)]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join()
    assert len(set(resultados)) == 1
    assert not list(ruta.parent.glob("*.tmp"))
    assert (ruta.stat().st_mode & 0o777) == 0o600


def test_avisos_token_vacio_se_regenera(tmp_path):
    ruta = tmp_path / "avisa.token"
    ruta.write_text("")
    t = obtener_token(ruta)
    assert t and ruta.read_text().strip() == t
