"""Fase 9: `jarvis-avisa` — servidor local con token, límites estrictos y llegada a la voz."""
from __future__ import annotations

import contextlib
import json
import shutil
import socket
import tempfile
import time
from pathlib import Path

import pytest

from jarvis_local import avisos
from jarvis_local.avisos import AvisoInvalido, ServidorAvisos, enviar_aviso, obtener_token


@pytest.fixture
def entorno():
    # Ruta corta: el límite de sun_path es ~108 bytes y tmp_path puede pasarlo.
    base = Path(tempfile.mkdtemp(prefix="jv"))
    recibidos: list = []
    srv = ServidorAvisos(lambda t, e: recibidos.append((t, e)), ruta=base / "j.sock",
                         token="tok-ok")
    srv.iniciar()
    yield srv, recibidos, base
    srv.detener()
    shutil.rmtree(base, ignore_errors=True)


def _crudo(srv, **campos) -> dict:
    return srv.procesar(json.dumps(campos).encode())


def test_aviso_valido_llega_al_callback_saneado(entorno):
    srv, recibidos, _base = entorno
    resp = enviar_aviso("  Terminé\x00 los   tests\n", "felicidad", ruta=srv.ruta,
                        token="tok-ok")
    assert resp == {"ok": True}
    assert recibidos == [("Terminé los tests", "felicidad")]
    assert (srv.ruta.stat().st_mode & 0o777) == 0o600


def test_sin_token_o_token_malo_rechaza(entorno):
    srv, recibidos, _ = entorno
    assert _crudo(srv, texto="hola")["ok"] is False
    assert _crudo(srv, token="otro", texto="hola") == {"ok": False, "error": "token inválido"}
    assert _crudo(srv, token=123, texto="hola")["ok"] is False
    assert recibidos == []


def test_cliente_con_token_malo_recibe_rechazo(entorno):
    srv, recibidos, _ = entorno
    resp = enviar_aviso("hola", ruta=srv.ruta, token="malo")
    assert resp["ok"] is False and "token" in str(resp["error"])
    assert recibidos == []


def test_texto_enorme_se_rechaza_sin_recortar(entorno):
    srv, recibidos, _ = entorno
    resp = _crudo(srv, token="tok-ok", texto="a" * (avisos.MAX_TEXTO + 1))
    assert resp["ok"] is False and "largo" in str(resp["error"])
    assert _crudo(srv, token="tok-ok", texto="a" * avisos.MAX_TEXTO)["ok"] is True
    with pytest.raises(AvisoInvalido):
        enviar_aviso("a" * 5000, ruta=srv.ruta, token="tok-ok")
    assert len(recibidos) == 1


def test_peticion_gigante_por_el_socket_se_corta(entorno):
    srv, recibidos, _ = entorno
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(3)
        s.connect(str(srv.ruta))
        with contextlib.suppress(OSError):  # el servidor cierra antes de leerlo todo
            s.sendall(b"x" * 200_000)
        try:
            datos = s.recv(1024)
        except OSError:
            datos = b""
    assert b'"ok": true' not in datos
    assert recibidos == []


def test_basura_texto_vacio_y_emocion_desconocida(entorno):
    srv, recibidos, _ = entorno
    assert srv.procesar(b"no es json")["ok"] is False
    assert srv.procesar(b"[1,2]")["ok"] is False
    assert _crudo(srv, token="tok-ok", texto="   \x01 ")["ok"] is False
    assert _crudo(srv, token="tok-ok", texto=5)["ok"] is False
    assert _crudo(srv, token="tok-ok", texto="hola", emocion="furia")["ok"] is False
    assert recibidos == []


def test_emociones_salen_del_contrato():
    assert "felicidad" in avisos.emociones_validas()
    assert set(avisos.emociones_validas()) == set(avisos.EMOCIONES_DEFECTO)


def test_token_se_genera_con_permisos_0600(tmp_path):
    ruta = tmp_path / "sub" / "avisa.token"
    t = obtener_token(ruta)
    assert len(t) >= 32 and obtener_token(ruta) == t
    assert (ruta.stat().st_mode & 0o777) == 0o600
    assert (ruta.parent.stat().st_mode & 0o777) == 0o700
    with pytest.raises(AvisoInvalido):
        obtener_token(tmp_path / "no" / "hay", crear=False)


def test_cli_sin_servidor_falla_con_error_accionable(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(avisos, "obtener_token", lambda *a, **k: "t")
    monkeypatch.setattr(avisos, "ruta_socket", lambda: tmp_path / "nada.sock")
    assert avisos.main(["hola"]) == 1
    assert "no está escuchando" in capsys.readouterr().err


def test_aviso_llega_a_la_voz_con_dobles(entorno, qapp):
    from jarvis_local.ui.robot.puente import RobotBridge
    from jarvis_local.ui.robot.runtime import RobotRuntime
    from test.test_robot_runtime import _Chat, _Vm, _Voz

    _srv, _, base = entorno
    b, voz = RobotBridge(), _Voz()
    rt = RobotRuntime(b, _Vm(), _Chat(), voz, alternar_chat=lambda: None,
                      cerrar_chat=lambda: None, voz_activada=lambda: False)
    rt.iniciar_avisos(ServidorAvisos(
        lambda t, e: rt._aviso.emit(t, e or ""),  # noqa: SLF001
        ruta=base / "rt.sock", token="tok-ok"))
    mensajes, gestos = [], []
    b.mensaje.connect(lambda *a: mensajes.append(a))
    rt.avisoEmocion.connect(gestos.append)
    try:
        assert enviar_aviso("Terminé, tests en verde", "felicidad",
                            ruta=base / "rt.sock", token="tok-ok") == {"ok": True}
        fin = time.time() + 3
        while ("hablar", "Terminé, tests en verde") not in voz.llamadas and time.time() < fin:
            qapp.processEvents()
            time.sleep(0.01)
    finally:
        rt.cerrar()
    assert ("hablar", "Terminé, tests en verde") in voz.llamadas
    assert mensajes == [("aviso", "Terminé, tests en verde")]
    assert gestos == ["felicidad"]
    assert not (base / "rt.sock").exists()
