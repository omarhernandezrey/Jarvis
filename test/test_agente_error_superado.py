"""Un error de una herramienta que la MISMA herramienta supera después en el
mismo turno no debe quedar en la respuesta final (caso real: «¿cómo está el
dólar hoy?» llevó el «WolframAlpha no entendió» Y el valor correcto)."""
from unittest.mock import MagicMock, patch

import pytest

from jarvis_local.agent import decision_log, loop
from jarvis_local.agent.registry import get_tool
from jarvis_local.safety.policy import ActionPlan, ActionStatus, RiskLevel

ERROR = "WolframAlpha no entendió la pregunta, señor."
VALOR = "Según WolframAlpha: 1 USD = 4000 COP"


def _llamada(pregunta):
    return {"role": "assistant", "content": "",
            "tool_calls": [{"function": {"name": "preguntar_wolframalpha",
                                         "arguments": {"question": pregunta}}}]}


def _plan(texto, status):
    p = ActionPlan(action="wolframalpha", params={}, risk=RiskLevel.READ,
                   reason="test")
    p.status = status
    p.result = texto
    return p


@pytest.fixture
def cliente(tmp_path, monkeypatch):
    monkeypatch.setattr(decision_log, "LOG_PATH", tmp_path / "decisions.jsonl")
    monkeypatch.setattr(loop, "select_tools", lambda *a, **k: [
        get_tool("preguntar_wolframalpha").schema()])
    monkeypatch.setattr(loop, "PASOS_ENCADENADOS_CLAUDE", 2)
    monkeypatch.setattr(loop, "_encadenar_con_claude", lambda: True)
    c = MagicMock()
    c.ultimo_proveedor = "claude"
    return c


def _correr(cliente, planes):
    cliente.chat_with_tools.side_effect = [_llamada("dolar hoy"),
                                           _llamada("USD to COP")]
    with patch("jarvis_local.tools.wolfram.ask_wolfram", side_effect=planes):
        return loop.run_agent(cliente, "como esta el dolar hoy")


def test_error_superado_por_la_misma_herramienta_se_descarta(cliente):
    r = _correr(cliente, [_plan(ERROR, ActionStatus.ERROR),
                          _plan(VALOR, ActionStatus.EXECUTED)])
    assert r.tools_used == ["preguntar_wolframalpha"] * 2
    assert r.text == VALOR
    assert "no entendió" not in r.text


def test_si_todas_fallan_el_error_se_mantiene(cliente):
    r = _correr(cliente, [_plan(ERROR, ActionStatus.ERROR),
                          _plan(ERROR + " (2)", ActionStatus.ERROR)])
    assert ERROR in r.text and "(2)" in r.text


def test_un_exito_seguido_de_error_conserva_ambos(cliente):
    r = _correr(cliente, [_plan(VALOR, ActionStatus.EXECUTED),
                          _plan(ERROR, ActionStatus.ERROR)])
    assert VALOR in r.text and ERROR in r.text
