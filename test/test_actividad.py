"""F2: actividad de herramientas en tiempo real (observador, enganches y puente)."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication

from jarvis_local import actividad
from jarvis_local.agent import registry
from jarvis_local.safety.policy import ActionPlan, ActionStatus
from jarvis_local.ui.robot.puente import MAX_TRABAJO, RobotBridge

_app = QApplication.instance() or QApplication([])


@pytest.fixture
def eventos():
    vistos = []
    baja = actividad.suscribir(vistos.append)
    yield vistos
    baja()


def _pares(vistos):
    return [(e.tipo, e.herramienta, e.ok, e.verificado) for e in vistos]


def test_suscribir_y_desuscribir():
    vistos = []
    baja = actividad.suscribir(vistos.append)
    actividad.inicio("x")
    baja()
    baja()                                   # idempotente
    actividad.inicio("y")
    assert [e.herramienta for e in vistos] == ["x"]


def test_oyente_que_lanza_no_rompe_a_los_demas():
    vistos = []

    def roto(_e):
        raise RuntimeError("boom")

    b1, b2 = actividad.suscribir(roto), actividad.suscribir(vistos.append)
    try:
        actividad.inicio("t")
        actividad.fin("t", True, None)
    finally:
        b1()
        b2()
    assert [e.tipo for e in vistos] == ["inicio", "fin"]


def test_verificado_y_ok_de_plan():
    p = ActionPlan(action="a", params={"verify": {"ok": False}}, status=ActionStatus.ERROR)
    assert actividad.verificado_de(p) is False and actividad.ok_de_plan(p) is False
    assert actividad.verificado_de(ActionPlan(action="a", params={"verify": {"ok": None}})) is None
    assert actividad.verificado_de(ActionPlan(action="a")) is None
    assert actividad.verificado_de("texto") is None
    assert actividad.ok_de_plan(ActionPlan(action="a", status=ActionStatus.EXECUTED)) is True


def _tool(monkeypatch, nombre, run):
    t = registry.Tool(name=nombre, description="Hace algo. Más texto.",
                      parameters={"type": "object", "properties": {}}, run=run)
    monkeypatch.setitem(registry._BY_NAME, nombre, t)


def test_registry_un_par_con_exito_y_verificado(monkeypatch, eventos):
    plan = ActionPlan(action="a", status=ActionStatus.EXECUTED,
                      params={"verify": {"ok": True}})
    _tool(monkeypatch, "t_ok", lambda **_: plan)
    registry.execute("t_ok", {})
    assert _pares(eventos) == [("inicio", "t_ok", None, None), ("fin", "t_ok", True, True)]


def test_registry_un_par_si_la_herramienta_lanza(monkeypatch, eventos):
    def _boom(**_):
        raise RuntimeError("x")

    _tool(monkeypatch, "t_boom", _boom)
    texto, _ = registry.execute("t_boom", {})
    assert "No pude ejecutar" in texto
    assert _pares(eventos) == [("inicio", "t_boom", None, None), ("fin", "t_boom", False, None)]


def test_registry_herramienta_inexistente_no_emite(eventos):
    registry.execute("no_existe_jamas", {})
    assert eventos == []


def _write(monkeypatch, nombre, fn):
    from jarvis_local import jarvis
    monkeypatch.setitem(jarvis._WRITE_TOOLS, nombre, fn)
    return jarvis._execute_tool_write


def test_write_un_par_con_exito_toma_verificado_del_plan(monkeypatch, eventos):
    plan = ActionPlan(action="a", status=ActionStatus.EXECUTED, params={"verify": {"ok": None}})
    ejecutar = _write(monkeypatch, "w_ok", lambda a: plan)
    ejecutar("w_ok", {})
    assert _pares(eventos) == [("inicio", "w_ok", None, None), ("fin", "w_ok", True, None)]


def test_write_verificacion_negativa_es_ok_false(monkeypatch, eventos):
    plan = ActionPlan(action="a", status=ActionStatus.ERROR, params={"verify": {"ok": False}})
    ejecutar = _write(monkeypatch, "w_mal", lambda a: plan)
    ejecutar("w_mal", {})
    assert _pares(eventos)[-1] == ("fin", "w_mal", False, False)
    assert len(eventos) == 2


def test_write_un_par_si_lanza(monkeypatch, eventos):
    def _boom(a):
        raise RuntimeError("x")

    ejecutar = _write(monkeypatch, "w_boom", _boom)
    with pytest.raises(RuntimeError):
        ejecutar("w_boom", {})
    assert _pares(eventos) == [("inicio", "w_boom", None, None), ("fin", "w_boom", False, None)]


def _chat():
    from jarvis_local.ui.hud.chat_service import ChatService
    from jarvis_local.ui.hud.conversation_model import ConversationModel
    from jarvis_local.ui.hud.viewmodel import ViewModel
    return ChatService(ViewModel(), ConversationModel())


def test_chat_service_ignora_actividad_si_no_esta_ocupado():
    svc = _chat()
    vistos = []
    svc.toolStarted.connect(vistos.append)
    actividad.inicio("abrir_aplicacion")
    actividad.fin("abrir_aplicacion", True, None)
    svc.cerrar()
    assert vistos == []


def test_chat_service_emite_inicio_y_fin_y_se_desuscribe():
    svc = _chat()
    svc._busy = True
    inicios, fines, usadas, estados = [], [], [], []
    svc.toolStarted.connect(inicios.append)
    svc.toolFinished.connect(lambda n, ok, v: fines.append((n, ok, v)))
    svc.toolUsed.connect(lambda n, ms, ok: usadas.append((n, ms >= 0, ok)))
    svc.wantState.connect(estados.append)
    actividad.inicio("abrir_aplicacion")
    actividad.fin("abrir_aplicacion", False, False)
    _app.processEvents()
    assert estados == ["executing", "thinking"]
    assert len(inicios) == 1 and 0 < len(inicios[0]) <= 40
    assert fines == [("abrir_aplicacion", False, False)]
    assert usadas == [("abrir_aplicacion", True, False)]
    svc.cerrar()
    actividad.inicio("otra")
    _app.processEvents()
    assert len(inicios) == 1


def test_etiqueta_herramienta_desconocida_usa_el_nombre():
    from jarvis_local.ui.hud.chat_service import ChatService
    assert ChatService._etiqueta("cosa_rara_sin_registro") == "cosa rara sin registro"


def test_puente_trabajo_saneado():
    b = RobotBridge()
    vistos = []
    b.trabajo.connect(vistos.append)
    b.poner_trabajo("Abre\x00 una\n\tapp\x1b[31m")
    b.poner_trabajo("x" * 500)
    b.poner_trabajo("   ")
    b.poner_trabajo(None)  # type: ignore[arg-type]
    assert vistos[0] == "Abre una app [31m"
    assert len(vistos[1]) == MAX_TRABAJO
    assert len(vistos) == 2


def test_puente_acepta_estado_working():
    b = RobotBridge()
    vistos = []
    b.estado.connect(vistos.append)
    b.poner_estado("working")
    assert vistos == ["working"]


def test_etiqueta_herramienta_solo_del_parser_usa_la_etiqueta_corta():
    """`weather` no está en el registry del agente: se resuelve en el catálogo completo
    (alias/intent) y sale la etiqueta corta, no la descripción larga."""
    from jarvis_local.ui.hud.chat_service import ChatService
    assert ChatService._etiqueta("weather") == "Consultando clima"
    assert ChatService._etiqueta("open_app") == "Abriendo app"


def test_etiqueta_sin_etiqueta_corta_cae_a_la_descripcion_truncada(monkeypatch):
    """Respaldo: una herramienta sin entrada en ETIQUETAS usa la descripción recortada."""
    from jarvis_local.tools import catalog
    from jarvis_local.ui.hud.chat_service import ChatService
    monkeypatch.delitem(catalog.ETIQUETAS, "abrir_aplicacion")
    etiqueta = ChatService._etiqueta("abrir_aplicacion")
    assert etiqueta.endswith("…") and len(etiqueta) <= 41
    assert catalog.by_name("abrir_aplicacion").description.startswith(etiqueta.rstrip("…"))
    assert not etiqueta.rstrip("…").endswith(" ")


def test_etiquetas_catalogo_toda_herramienta_tiene_etiqueta_corta():
    """Cada herramienta del catálogo (y cada alias) produce una etiqueta de 2-4 palabras
    (o 1 si es un sustantivo como «Volumen») y de ≤ 30 caracteres; ninguna entrada sobra."""
    from jarvis_local.tools.catalog import CONTRACTS, ETIQUETAS
    from jarvis_local.ui.hud.chat_service import ChatService
    assert {c.name for c in CONTRACTS} == set(ETIQUETAS)
    for c in CONTRACTS:
        for nombre in c.all_names():
            etiqueta = ChatService._etiqueta(nombre)
            assert etiqueta == ETIQUETAS[c.name], nombre
            assert 0 < len(etiqueta) <= 30, (nombre, etiqueta)
            assert 1 <= len(etiqueta.split()) <= 4, (nombre, etiqueta)
            assert etiqueta[0].isupper() and "…" not in etiqueta, (nombre, etiqueta)


# ── F3: `comprobado` separa "VERIFY no pudo" de "no hubo VERIFY" y el desenlace ──
def test_comprobado_de_distingue_sin_verify_de_verify_sin_veredicto():
    assert actividad.comprobado_de(ActionPlan(action="a")) is False
    assert actividad.comprobado_de(ActionPlan(action="a", params={"verify": {"ok": None}})) is True
    assert actividad.comprobado_de(ActionPlan(action="a", params={"verify": {"ok": True}})) is True
    assert actividad.comprobado_de("texto") is False


def test_fin_lleva_comprobado_y_los_oyentes_viejos_siguen_funcionando(eventos):
    actividad.fin("t", True, None)
    actividad.fin("t", True, None, True)
    assert [e.comprobado for e in eventos] == [False, True]
    assert _pares(eventos)[0] == ("fin", "t", True, None)      # la tupla de siempre


@pytest.mark.parametrize(("ok", "verificado", "comprobado", "esperado"), [
    (False, None, False, "fallo"),
    (False, True, True, "fallo"),
    (True, False, True, "fallo"),
    (True, True, True, "verificado"),
    (True, None, True, "incierto"),
    (True, None, False, "hecho"),
])
def test_desenlace_puro(ok, verificado, comprobado, esperado):
    assert actividad.desenlace(ok, verificado, comprobado) == esperado


def test_registry_y_write_propagan_comprobado(monkeypatch, eventos):
    plan = ActionPlan(action="a", status=ActionStatus.EXECUTED, params={"verify": {"ok": None}})
    _tool(monkeypatch, "t_c", lambda **_: plan)
    registry.execute("t_c", {})
    _write(monkeypatch, "w_c", lambda a: plan)("w_c", {})
    sin = ActionPlan(action="a", status=ActionStatus.EXECUTED)
    _write(monkeypatch, "w_s", lambda a: sin)("w_s", {})
    assert [e.comprobado for e in eventos if e.tipo == "fin"] == [True, True, False]


def test_chat_service_emite_comprobado_en_tool_finished():
    svc = _chat()
    svc._busy = True
    fines = []
    svc.toolFinished.connect(lambda n, ok, v, c: fines.append((n, ok, v, c)))
    actividad.fin("x", True, None, True)
    _app.processEvents()
    svc.cerrar()
    assert fines == [("x", True, None, True)]
