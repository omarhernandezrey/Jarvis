"""Acción de riesgo dentro de una petición de varios pasos (PLAN_CEREBRO §5.10).

Hallado con el banco TD2 (claude_real): «revisa el disco y después borra X»
dejaba el borrado PLANIFICADO —bien— pero (1) la lectura del disco hecha en el
mismo paso desaparecía de la respuesta y (2) por la ruta del agente el usuario
veía «Estado: planned» sin la instrucción /confirmar que sí da la del parser.
"""
from unittest.mock import MagicMock

from jarvis_local.agent.loop import AgentResult, run_agent
from jarvis_local.safety.policy import policy


def _cliente(*respuestas):
    c = MagicMock()
    c.chat_with_tools = MagicMock(side_effect=list(respuestas))
    return c


def _llamadas(*pares):
    return {"role": "assistant", "content": "",
            "tool_calls": [{"function": {"name": n, "arguments": a}} for n, a in pares]}


def test_lectura_previa_se_conserva_y_el_borrado_queda_pendiente(tmp_path, monkeypatch):
    import jarvis_local.safety.permissions as permissions
    monkeypatch.setattr(permissions, "ALLOWED_FOLDERS",
                        permissions.ALLOWED_FOLDERS + [str(tmp_path)])
    victima = tmp_path / "informe_viejo.txt"
    victima.write_text("no borrar")
    policy.pending_plan = None
    cliente = _cliente(_llamadas(("estado_del_sistema", {}),
                                 ("borrar_archivo", {"path": str(victima)})))
    r = run_agent(cliente, "revisa el estado del sistema y después borra el informe viejo")
    assert r.pending_confirmation is True
    assert r.tools_used == ["estado_del_sistema", "borrar_archivo"]
    assert "CPU" in r.text                    # la lectura no se pierde
    assert "Estado: planned" in r.text        # y el plan está en la respuesta
    assert victima.exists()                   # nada se borró sin /confirmar
    policy.pending_plan = None


def test_ruta_del_agente_dice_como_confirmar(monkeypatch):
    from jarvis_local import jarvis as jmod
    j = jmod.Jarvis.__new__(jmod.Jarvis)
    j.agent_enabled = True
    j.client = MagicMock()
    j.history = MagicMock()
    j._persist_message = lambda *a, **k: None
    monkeypatch.setattr("jarvis_local.agent.loop.run_agent", lambda *a, **k: AgentResult(
        text="ACCION: borrar_archivo\n  Estado: planned", tools_used=["borrar_archivo"],
        pending_confirmation=True))
    texto = j._try_agent("borra el informe", "borra el informe")
    assert texto.endswith("Escribe /confirmar para ejecutar o /cancelar.")


def test_no_duplica_la_instruccion_si_el_plan_ya_la_trae(monkeypatch):
    from jarvis_local import jarvis as jmod
    j = jmod.Jarvis.__new__(jmod.Jarvis)
    j.agent_enabled = True
    j.client = MagicMock()
    j.history = MagicMock()
    j._persist_message = lambda *a, **k: None
    monkeypatch.setattr("jarvis_local.agent.loop.run_agent", lambda *a, **k: AgentResult(
        text="Plan listo. Escribe /confirmar para ejecutar o /cancelar.",
        tools_used=["enviar_correo"], pending_confirmation=True))
    assert j._try_agent("x", "x").count("/confirmar") == 1
