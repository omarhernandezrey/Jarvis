"""P7: el agente no reintenta inútilmente un fallo determinista.

Desde 65d13a0 «app inexistente» y «ruta inexistente» devuelven status ERROR (ya
no BLOCKED). Medido con Claude real (2026-12-08): «abre Zorblax Studio» y
«lista Documentos/NoExisteZorblax» ejecutan la herramienta UNA vez. Lo blinda la
guarda estructural del bucle: una llamada con el mismo (herramienta, argumentos)
que otra ya ejecutada en el turno no se vuelve a ejecutar, sea cual sea el texto
del resultado o su status.
"""
from unittest.mock import MagicMock, patch

import pytest

from jarvis_local.agent import decision_log, loop
from jarvis_local.agent.registry import get_tool


def _llamada(nombre, args):
    return {"role": "assistant", "content": "",
            "tool_calls": [{"function": {"name": nombre, "arguments": args}}]}


@pytest.fixture
def cliente(tmp_path, monkeypatch):
    monkeypatch.setattr(decision_log, "LOG_PATH", tmp_path / "decisions.jsonl")
    monkeypatch.setattr(loop, "select_tools",
                        lambda *a, **k: [get_tool("abrir_aplicacion").schema()])
    monkeypatch.setattr(loop, "_encadenar_con_claude", lambda: True)  # el caso que reintenta
    c = MagicMock()
    c.ultimo_proveedor = "claude"
    return c


def test_app_inexistente_con_mismos_argumentos_no_se_reejecuta(cliente):
    cliente.chat_with_tools.side_effect = [
        _llamada("abrir_aplicacion", {"app": "Zorblax Studio"}),
        _llamada("abrir_aplicacion", {"app": "Zorblax Studio"}),   # reintento inútil
        _llamada("abrir_aplicacion", {"app": "Zorblax Studio"}),
    ]
    reales = []
    original = loop.execute

    def espia(name, args):
        reales.append((name, dict(args)))
        return original(name, args)

    with patch.object(loop, "execute", side_effect=espia):
        r = loop.run_agent(cliente, "abre Zorblax Studio")
    assert reales == [("abrir_aplicacion", {"app": "Zorblax Studio"})]
    assert r.tools_used == ["abrir_aplicacion"]
    assert "Zorblax Studio" in r.text and "Bloqueado por seguridad" not in r.text


def test_un_fallo_error_no_dispara_un_segundo_intento_igual(cliente):
    """Con status ERROR (no de seguridad) la repetición idéntica tampoco corre."""
    cliente.chat_with_tools.side_effect = [
        _llamada("abrir_aplicacion", {"app": "x"}),
        _llamada("abrir_aplicacion", {"app": "x"}),
    ]
    with patch.object(loop, "execute",
                      return_value=("La ruta no existe: x", False)) as ej:
        r = loop.run_agent(cliente, "abre x")
    assert ej.call_count == 1
    assert r.tools_used == ["abrir_aplicacion"]
