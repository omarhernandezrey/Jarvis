"""F6 — memoria de proyectos: el proyecto que el usuario declara sobrevive a la
ventana del historial (perfil + resumen) y llega al agente, que es quien
contesta «¿en qué proyecto estoy?» antes que el chat.

Cliente falseado, todo en `tmp_path`: sin red ni reloj real.
"""
import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from jarvis_local.agent import decision_log, loop
from jarvis_local.memory_context import persistente
from jarvis_local.memory_context.persistente import (
    MemoriaPersistente,
    construir_contexto,
    estimar_tokens,
)
from jarvis_local.memory_context.resumen import resumir_y_guardar
from jarvis_local.storage.diario import Diario
from jarvis_local.storage.perfil import MAX_POR_CATEGORIA, PerfilStore

SECRETO = "sk-ant-api03-" + "A1b2C3d4E5f6G7h8" * 3
FARO = "Faro-prueba: API en FastAPI con PostgreSQL para gestionar reservas"


class Cliente:
    def __init__(self, respuesta: str):
        self.respuesta = respuesta

    def chat(self, messages, model=None, stream=False):
        return self.respuesta


def _resumen_json(proyectos: list[str]) -> str:
    return json.dumps({"resumen": "Habló de su proyecto.", "temas_abiertos": [],
                       "perfil": {"nombre": "", "proyectos": proyectos,
                                  "preferencias": [], "rutinas": []}})


def _sesion(tmp_path, proyectos: list[str]) -> MemoriaPersistente:
    """Una sesión de dos turnos cuyo resumen declara `proyectos`; se cierra."""
    mem = MemoriaPersistente(tmp_path)
    mem.registrar_turno("user", "Estoy trabajando en un proyecto")
    mem.registrar_turno("assistant", "Entendido")
    mem.registrar_turno("user", "Gracias, eso es todo por hoy")
    assert resumir_y_guardar(mem.diario.sesion, mem.diario, mem.perfil,
                             Cliente(_resumen_json(proyectos)))
    return mem


def test_el_proyecto_declarado_llega_al_perfil_y_al_resumen(tmp_path):
    _sesion(tmp_path, [FARO])
    assert PerfilStore(tmp_path).datos()["proyectos"] == [FARO]
    # Sesión nueva, SIN historial: lo único que hay es el disco.
    nueva = MemoriaPersistente(tmp_path)
    assert nueva.diario.ultimo_resumen()["resumen"] == "Habló de su proyecto."
    ctx = nueva.contexto()
    assert "Proyecto actual" in ctx and FARO in ctx


def test_el_agente_recibe_la_memoria_en_su_system(tmp_path, monkeypatch):
    _sesion(tmp_path, [FARO])
    memoria = MemoriaPersistente(tmp_path).contexto()
    monkeypatch.setattr(decision_log, "LOG_PATH", tmp_path / "decisions.jsonl")
    cliente = MagicMock()
    cliente.chat_with_tools.return_value = {"role": "assistant",
                                            "content": "Faro-prueba, señor.",
                                            "tool_calls": []}
    loop.run_agent(cliente, "¿En qué proyecto estoy trabajando?", memoria=memoria)
    system = cliente.chat_with_tools.call_args.args[0][0]["content"]
    assert FARO in system and system.startswith(loop.AGENT_SYSTEM_PROMPT)


def test_el_agente_sin_memoria_no_cambia_su_system(tmp_path, monkeypatch):
    monkeypatch.setattr(decision_log, "LOG_PATH", tmp_path / "decisions.jsonl")
    cliente = MagicMock()
    cliente.chat_with_tools.return_value = {"role": "assistant", "content": "ok",
                                            "tool_calls": []}
    loop.run_agent(cliente, "¿qué proyecto?")
    system = cliente.chat_with_tools.call_args.args[0][0]["content"]
    assert system == loop.AGENT_SYSTEM_PROMPT


def test_try_agent_pasa_el_bloque_persistente(tmp_path):
    from jarvis_local.jarvis import Jarvis
    capturado: dict = {}

    def _falso(client, texto, **kw):
        capturado.update(kw)
        raise RuntimeError("corta aquí")   # _try_agent lo captura y devuelve None

    yo = SimpleNamespace(agent_enabled=True, client=MagicMock(),
                         history=MagicMock(get_messages=lambda: []),
                         memoria=SimpleNamespace(contexto=lambda: "BLOQUE"))
    with patch("jarvis_local.agent.loop.run_agent", _falso):
        assert Jarvis._try_agent(yo, "¿qué proyecto?", "x") is None
    assert capturado["memoria"] == "BLOQUE"


def test_un_proyecto_nuevo_reemplaza_al_viejo_como_actual(tmp_path):
    _sesion(tmp_path, ["Faro-prueba: API de reservas"])
    _sesion(tmp_path, ["Brújula: app móvil de rutas"])
    ctx = MemoriaPersistente(tmp_path).contexto()
    actual = next(linea for linea in ctx.splitlines() if "Proyecto actual" in linea)
    assert "Brújula" in actual and "Faro" not in actual
    assert "Proyecto anterior: Faro-prueba" in ctx


def test_retomar_un_proyecto_viejo_lo_vuelve_a_poner_actual(tmp_path):
    p = PerfilStore(tmp_path)
    p.fusionar({"proyectos": ["Faro", "Brújula"]})
    p.fusionar({"proyectos": ["faro"]})
    assert [x.casefold() for x in p.datos()["proyectos"]] == ["brújula", "faro"]


def test_los_proyectos_rotan_al_llegar_al_tope(tmp_path):
    p = PerfilStore(tmp_path)
    for i in range(MAX_POR_CATEGORIA + 3):
        p.agregar("proyectos", f"proyecto {i}")
    lista = p.datos()["proyectos"]
    assert len(lista) == MAX_POR_CATEGORIA
    assert lista[-1] == f"proyecto {MAX_POR_CATEGORIA + 2}"
    assert "proyecto 0" not in lista


def test_el_proyecto_no_guarda_ni_inyecta_secretos(tmp_path):
    _sesion(tmp_path, [f"Faro con la clave {SECRETO}"])
    assert SECRETO not in (tmp_path / "perfil.json").read_text(encoding="utf-8")
    assert SECRETO not in MemoriaPersistente(tmp_path).contexto()
    # Aunque el perfil ya trajera el secreto, el bloque lo redacta.
    assert SECRETO not in construir_contexto({"proyectos": [f"Faro {SECRETO}"]}, None)


def test_el_bloque_con_proyectos_respeta_el_tope_de_tokens():
    perfil = {"nombre": "Omar",
              "proyectos": [f"Proyecto número {i}: " + "descripción larga " * 20
                            for i in range(30)]}
    for tope in (60, 150, 350):
        bloque = construir_contexto(perfil, {"resumen": "x" * 500, "ts": "2026-01-01"}, tope)
        assert estimar_tokens(bloque) <= tope
    # Con poco presupuesto, el proyecto ACTUAL sobrevive a los anteriores.
    chico = construir_contexto({"proyectos": ["viejo " * 10, "actual"]}, None, 40)
    assert "Proyecto actual" in chico and "actual" in chico


def test_sin_resumen_ni_perfil_no_hay_bloque(tmp_path):
    assert MemoriaPersistente(tmp_path).contexto() == ""
    assert isinstance(Diario(tmp_path), Diario)


# ── cierre de sesión (robot/HUD) y espera al resumen de fondo ───────────────

def _servicio():
    from jarvis_local.ui.hud.chat_service import ChatService
    from jarvis_local.ui.hud.conversation_model import ConversationModel
    from jarvis_local.ui.hud.viewmodel import ViewModel
    return ChatService(ViewModel(), ConversationModel())


def test_cerrar_el_servicio_resume_la_sesion_una_sola_vez():
    svc = _servicio()
    svc._jarvis = MagicMock()
    svc.cerrar()
    svc.cerrar()
    svc._jarvis.cerrar_sesion.assert_called_once_with()


def test_cerrar_sin_jarvis_construido_no_hace_nada():
    _servicio().cerrar()


def test_cerrar_con_resumen_lento_no_cuelga_la_salida():
    import threading
    import time
    svc = _servicio()
    parar = threading.Event()
    svc._jarvis = MagicMock()
    svc._jarvis.cerrar_sesion.side_effect = lambda: parar.wait(5)
    t0 = time.monotonic()
    svc._cerrar_sesion(tope_s=0.2)
    assert time.monotonic() - t0 < 2
    parar.set()


def test_cerrar_con_resumen_que_explota_no_rompe_el_cierre():
    svc = _servicio()
    svc._jarvis = MagicMock()
    svc._jarvis.cerrar_sesion.side_effect = RuntimeError("boom")
    svc.cerrar()   # no lanza


def test_el_primer_contexto_espera_al_resumen_de_fondo(tmp_path):
    import threading
    mem = _sesion(tmp_path, [FARO])
    # Sesión nueva cuyo resumen de la anterior "llega" desde otro hilo.
    PerfilStore(tmp_path).limpiar()
    nueva = MemoriaPersistente(tmp_path)

    def _fondo():
        PerfilStore(tmp_path).agregar("proyectos", FARO)
        persistente.invalidar()

    hilo = threading.Thread(target=_fondo)
    nueva.hilo_resumen = hilo
    hilo.start()
    assert FARO in nueva.contexto()
    assert mem is not None


def test_la_espera_al_resumen_tiene_tope(tmp_path, monkeypatch):
    import threading
    parar = threading.Event()
    hilo = threading.Thread(target=lambda: parar.wait(5), daemon=True)
    hilo.start()
    monkeypatch.setattr(persistente, "ESPERA_RESUMEN_S", 0.1)
    mem = MemoriaPersistente(tmp_path)
    mem.hilo_resumen = hilo
    assert mem.contexto() == ""    # no esperó los 5 s
    parar.set()
