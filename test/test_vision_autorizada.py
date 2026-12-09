"""F7: la captura de pantalla solo ocurre si el usuario la pidió (o hay visión continua opt-in),
y mientras ocurre el robot OBSERVA (no «trabaja»). Auditoría de los caminos que envían la pantalla
a Claude reflejada en tests; todo con dobles (ni capturas reales ni llamadas a Claude)."""
from __future__ import annotations

import os
import re
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from PySide6.QtCore import Signal

from jarvis_local import actividad
from jarvis_local.agent.loop import _captura_no_ofrecida, run_agent
from jarvis_local.tools import catalog
from jarvis_local.ui.robot import vision, vision_continua
from jarvis_local.ui.robot.puente import RobotBridge
from jarvis_local.ui.robot.runtime import RobotRuntime, estado_robot
from test.test_robot_runtime import _Chat, _Vm, _Voz

RAIZ = Path(__file__).resolve().parent.parent / "jarvis_local"


# ── auditoría: quién puede capturar y mandar a Claude ────────────────────────
def test_solo_vision_py_envia_imagenes_a_claude():
    """Si aparece otro llamador de `preguntar_con_imagen`, hay un camino nuevo que auditar."""
    llamadores = {
        str(p.relative_to(RAIZ)) for p in RAIZ.rglob("*.py")
        if re.search(r"\.preguntar_con_imagen\(", p.read_text(encoding="utf-8"))}
    assert llamadores == {os.path.join("ui", "robot", "vision.py")}


def test_solo_la_herramienta_y_la_continua_capturan_para_claude():
    """`capturar_pantalla` (captura sin guardar, para Claude) solo la usan `VisionClaude`
    (herramienta a petición), el runtime (visión continua opt-in) y la propia definición."""
    usuarios = {
        str(p.relative_to(RAIZ)) for p in RAIZ.rglob("*.py")
        if "capturar_pantalla" in p.read_text(encoding="utf-8")}
    assert usuarios == {os.path.join("ui", "robot", "vision.py"),
                        os.path.join("ui", "robot", "runtime.py")}


def test_unica_herramienta_con_ve_pantalla_es_ver_pantalla():
    marcadas = [c.name for c in catalog.CONTRACTS if c.ve_pantalla]
    assert marcadas == ["ver_pantalla"]
    # la captura a disco (no va a Claude) NO es visión
    assert not catalog.by_name("captura_de_pantalla").ve_pantalla


def test_continua_apagada_por_defecto_no_captura(qapp, monkeypatch):
    def _no_debe_capturar():
        raise AssertionError("la visión continua capturó con config apagada")

    monkeypatch.setattr(vision, "capturar_pantalla", _no_debe_capturar)
    monkeypatch.setattr("jarvis_local.config.get_config", lambda: {"vision": {"continua": False}})
    rt = _runtime(_ChatVision())
    rt.vision = vision.VisionClaude(MagicMock())       # incluso con visión disponible
    rt._arrancar_vision_continua()
    assert rt.vision_continua is None


def test_continua_sin_cliente_de_claude_no_arranca(qapp, monkeypatch):
    monkeypatch.setattr("jarvis_local.config.get_config", lambda: {"vision": {"continua": True}})
    rt = _runtime(_ChatVision())
    rt.vision = vision.VisionDesactivada()
    rt._arrancar_vision_continua()
    assert rt.vision_continua is None


# ── agente: la captura solo si el retriever la ofreció en este turno ─────────
def _oferta(*nombres):
    return [{"function": {"name": n}} for n in nombres]


def test_captura_no_ofrecida():
    assert _captura_no_ofrecida("ver_pantalla", _oferta("clima", "estado_del_sistema")) is True
    assert _captura_no_ofrecida("ver_pantalla", []) is True
    assert _captura_no_ofrecida("ver_pantalla", _oferta("clima", "ver_pantalla")) is False
    assert _captura_no_ofrecida("clima", []) is False         # solo vigila la captura
    assert _captura_no_ofrecida("no_existe", []) is False


def test_agente_rechaza_ver_pantalla_que_no_se_le_ofrecio(monkeypatch):
    ejecutadas = []
    monkeypatch.setattr("jarvis_local.agent.loop.execute",
                        lambda n, a: ejecutadas.append(n) or ("hecho", False))
    monkeypatch.setattr("jarvis_local.agent.loop.select_tools",
                        lambda *a, **k: _oferta_schema("estado_del_sistema"))
    cliente = MagicMock()
    cliente.chat_with_tools = MagicMock(side_effect=[
        {"role": "assistant", "content": "",
         "tool_calls": [{"function": {"name": "ver_pantalla", "arguments": {}}}]},
        {"role": "assistant", "content": "No puedo mirar la pantalla sin que lo pidas."},
    ])
    run_agent(cliente, "cuánta ram tengo libre")
    assert "ver_pantalla" not in ejecutadas


def _oferta_schema(*nombres):
    return [{"type": "function", "function": {"name": n, "parameters": {}}} for n in nombres]


# ── actividad: el inicio/fin de la herramienta lleva «visión» ────────────────
@pytest.mark.parametrize("nombre", ["ver_pantalla", "see_screen"])
def test_actividad_marca_la_vision(nombre):
    vistos = []
    baja = actividad.suscribir(vistos.append)
    try:
        actividad.inicio(nombre)
        actividad.fin(nombre, True, None)
    finally:
        baja()
    assert [(e.tipo, e.vision) for e in vistos] == [("inicio", True), ("fin", True)]


@pytest.mark.parametrize("nombre", ["abrir_aplicacion", "captura_de_pantalla", "screenshot", "cosa_rara"])
def test_actividad_otras_herramientas_no_son_vision(nombre):
    vistos = []
    baja = actividad.suscribir(vistos.append)
    try:
        actividad.inicio(nombre)
        actividad.fin(nombre, True, None)
    finally:
        baja()
    assert [e.vision for e in vistos] == [False, False]


def test_chat_service_avisa_la_vision_antes_de_executing_y_despues_de_thinking(qapp):
    from jarvis_local.ui.hud.chat_service import ChatService
    from jarvis_local.ui.hud.conversation_model import ConversationModel
    from jarvis_local.ui.hud.viewmodel import ViewModel
    svc = ChatService(ViewModel(), ConversationModel())
    svc._busy = True
    orden = []
    svc.visionChanged.connect(lambda v: orden.append(f"vision:{v}"))
    svc.wantState.connect(lambda s: orden.append(f"estado:{s}"))
    try:
        actividad.inicio("ver_pantalla")
        actividad.fin("ver_pantalla", True, None)
        assert orden == ["vision:True", "estado:executing", "estado:thinking", "vision:False"]
        orden.clear()
        actividad.inicio("abrir_aplicacion")
        actividad.fin("abrir_aplicacion", True, None)
        assert orden == ["estado:executing", "estado:thinking"]       # sin aviso de visión
    finally:
        svc.cerrar()


# ── runtime: executing -> observing con visión; thinking al terminar ─────────
class _ChatVision(_Chat):
    visionChanged = Signal(bool)


def _runtime(chat):
    return RobotRuntime(RobotBridge(), _Vm(), chat, _Voz(),
                        alternar_chat=lambda: None, cerrar_chat=lambda: None,
                        voz_activada=lambda: False)


def test_estado_robot_con_vision():
    assert estado_robot("executing", True) == "observing"
    assert estado_robot("executing") == "working"
    assert estado_robot("executing", False) == "working"
    assert estado_robot("thinking", True) == "thinking"       # solo `executing` se reinterpreta


def test_runtime_vision_es_observing_y_al_acabar_vuelve_a_thinking(qapp):
    chat = _ChatVision()
    rt = _runtime(chat)
    estados = []
    rt.bridge.estado.connect(estados.append)
    chat.visionChanged.emit(True)
    rt.vm.stateChanged.emit("executing")
    rt.vm.stateChanged.emit("thinking")
    chat.visionChanged.emit(False)
    rt.vm.stateChanged.emit("executing")                       # una herramienta normal: working
    assert estados == ["observing", "thinking", "working"]


def test_runtime_sin_senal_de_vision_sigue_funcionando(qapp):
    rt = _runtime(_Chat())                                     # doble antiguo sin visionChanged
    estados = []
    rt.bridge.estado.connect(estados.append)
    rt.vm.stateChanged.emit("executing")
    assert estados == ["working"]


# ── visión continua: OBSERVING breve sin pisar la conversación ───────────────
def _png() -> bytes:
    import io

    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (16, 16), (10, 20, 30)).save(buf, format="PNG")
    return buf.getvalue()


class _Describe:
    def describir_datos(self, datos, pregunta, señalar=True):
        return "x"


def _continua(avisos, *, capturador=None, excedido=lambda: ""):
    return vision_continua.VisionContinua(
        _Describe(), capturador or _png, intervalo=30, presupuesto_excedido=excedido,
        al_observar=avisos.append, esperar=lambda _s: True)


def test_continua_avisa_observar_alrededor_de_cada_captura():
    avisos = []
    assert _continua(avisos).tick() is True
    assert avisos == [True, False]


def test_continua_avisa_fin_aunque_la_captura_falle():
    avisos = []

    def roto():
        raise OSError("portal caído")

    assert _continua(avisos, capturador=roto).tick() is False
    assert avisos == [True, False]


def test_continua_sin_presupuesto_no_captura_ni_avisa():
    avisos = []

    def no_capturar():
        raise AssertionError("capturó sin presupuesto")

    c = _continua(avisos, capturador=no_capturar, excedido=lambda: "agotado")
    assert c.tick() is False
    assert avisos == []


def test_continua_un_aviso_roto_no_rompe_la_vision():
    def roto(_activo):
        raise RuntimeError("boom")

    c = vision_continua.VisionContinua(_Describe(), _png, intervalo=30,
                                       presupuesto_excedido=lambda: "", al_observar=roto,
                                       esperar=lambda _s: True)
    assert c.tick() is True


def test_runtime_continua_observa_solo_desde_el_reposo(qapp):
    rt = _runtime(_ChatVision())
    estados = []
    rt.bridge.estado.connect(estados.append)
    rt._observacion_continua(True)
    assert rt.bridge.estado_actual == "observing"
    rt._observacion_continua(False)
    assert rt.bridge.estado_actual == "idle"
    # Hablando (o escuchando, pensando...) no se interrumpe nada
    rt.bridge.poner_estado("speaking")
    rt._observacion_continua(True)
    rt._observacion_continua(False)
    assert rt.bridge.estado_actual == "speaking"
    assert estados == ["observing", "idle", "speaking"]


def test_runtime_continua_no_pisa_el_observing_de_una_lectura_pedida(qapp):
    chat = _ChatVision()
    rt = _runtime(chat)
    rt._observacion_continua(True)                              # continua captura...
    chat.visionChanged.emit(True)                               # ...y el usuario pide ver_pantalla
    rt.vm.stateChanged.emit("executing")
    rt._observacion_continua(False)                             # la continua termina
    assert rt.bridge.estado_actual == "observing"               # la lectura pedida sigue observando
