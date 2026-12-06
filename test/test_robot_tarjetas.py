"""Fase 8: tarjetas de la tablet. Esquema estricto (mismos casos que robot_web/test), rol
`tarjeta` del puente, conversores de herramientas y su cableado en el runtime."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from jarvis_local.ui.robot import tarjetas
from jarvis_local.ui.robot.puente import RobotBridge
from jarvis_local.ui.robot.tarjeta_validar import (
    MAX_TARJETA,
    TIPOS,
    validar_cerebro,
    validar_tarjeta,
)

CASOS = json.loads((Path(__file__).parent.parent / "robot_web" / "test" / "tarjetas_casos.json")
                   .read_text(encoding="utf-8"))


@pytest.fixture
def bridge(qapp):
    return RobotBridge()


@pytest.fixture(autouse=True)
def _sin_ganchos():
    yield
    tarjetas.desinstalar()


@pytest.mark.parametrize("nombre", sorted(CASOS["validas"]))
def test_tarjetas_validas(nombre):
    caso = CASOS["validas"][nombre]
    assert validar_tarjeta(caso) == caso
    assert validar_tarjeta(json.dumps(caso)) == caso


@pytest.mark.parametrize("nombre", sorted(CASOS["invalidas"]))
def test_tarjetas_invalidas(nombre):
    caso = CASOS["invalidas"][nombre]
    assert validar_tarjeta(caso) is None
    assert validar_tarjeta(json.dumps(caso)) is None


@pytest.mark.parametrize("crudo", ["", "{", "null", "[]", '"clima"', '{"tipo":"clima"',
                                   "NaN", '{"tipo":"clima","temperatura":NaN}',
                                   '{"tipo":"clima","temperatura":Infinity}', 42, None, True, [], b"\xff\xfe"])
def test_json_malo_se_descarta_sin_lanzar(crudo):
    assert validar_tarjeta(crudo) is None


def test_tope_de_tamano_igual_que_la_escena():
    assert MAX_TARJETA == 200_000
    assert validar_tarjeta(" " * (MAX_TARJETA + 1)) is None
    assert validar_tarjeta({"tipo": "codigo", "texto": "x" * MAX_TARJETA}) is None


def test_hay_un_caso_valido_por_tipo():
    assert {c["tipo"] for c in CASOS["validas"].values()} == set(TIPOS)


def test_cerebro():
    assert validar_cerebro("nube") == "nube" and validar_cerebro("local") == "local"
    for malo in ("NUBE", "luna", "", None, 3):
        assert validar_cerebro(malo) is None


def test_puente_emite_la_tarjeta_valida(bridge):
    visto = []
    bridge.mensaje.connect(lambda r, t: visto.append((r, t)))
    assert bridge.poner_tarjeta(CASOS["validas"]["clima"]) is True
    bridge.poner_mensaje("tarjeta", json.dumps(CASOS["validas"]["agenda"]))
    assert [r for r, _ in visto] == ["tarjeta", "tarjeta"]
    assert json.loads(visto[0][1]) == CASOS["validas"]["clima"]


def test_puente_descarta_lo_invalido(bridge):
    visto = []
    bridge.mensaje.connect(lambda r, t: visto.append((r, t)))
    assert bridge.poner_tarjeta(CASOS["invalidas"]["campo_desconocido"]) is False
    bridge.poner_mensaje("tarjeta", "{roto")
    bridge.poner_mensaje("tarjeta", "")
    assert visto == []


def test_puente_cerebro(bridge):
    visto = []
    bridge.cerebro.connect(visto.append)
    for nombre in ("nube", "local", "luna", "", None):
        bridge.poner_cerebro(nombre)
    assert visto == ["nube", "local"]


# ── conversores de herramientas ─────────────────────────────────────────

def test_tarjeta_clima_desde_get_weather():
    t = tarjetas.tarjeta_clima({"ciudad": "Cali", "descripcion": "lluvia ligera", "codigo": 61,
                                "temperatura": 24.1, "maxima": 29.0, "minima": None})
    assert t == {"tipo": "clima", "ciudad": "Cali", "descripcion": "lluvia ligera",
                 "icono": "lluvia", "temperatura": 24.1, "maxima": 29.0}
    assert tarjetas.tarjeta_clima({"ciudad": "X", "codigo": 999, "temperatura": 1})["icono"] == "nube"
    assert tarjetas.tarjeta_clima({"ciudad": "X"}) is None
    assert tarjetas.tarjeta_clima({"ciudad": "X", "temperatura": "caliente"}) is None


def test_tarjeta_agenda():
    t = tarjetas.tarjeta_agenda([("2026-12-04 10:00", "Reunión"), ("2026-12-05", "")])
    assert t["eventos"] == [{"hora": "2026-12-04 10:00", "titulo": "Reunión"},
                            {"hora": "2026-12-05", "titulo": "(sin título)"}]
    assert tarjetas.tarjeta_agenda([]) is not None
    assert len(tarjetas.tarjeta_agenda([("h", "t")] * 50)["eventos"]) == 20


def test_tarjeta_plan_y_correos():
    assert tarjetas.tarjeta_plan([{"texto": "Revisar correo", "hora": "09:00"}])["tipo"] == "plan"
    assert tarjetas.tarjeta_plan([]) is None
    assert tarjetas.tarjeta_correos([("Ana", "Factura")])["correos"][0]["de"] == "Ana"


def test_tarjeta_memoria_real(tmp_path):
    from jarvis_local.storage.perfil import PerfilStore
    from jarvis_local.tools import memoria
    PerfilStore(tmp_path).set_nombre("Omar")
    payload = memoria.payload_memoria(tmp_path)
    assert tarjetas.tarjeta_memoria(payload) == payload


# ── cableado de las herramientas ────────────────────────────────────────

def test_get_weather_emite_su_tarjeta(monkeypatch):
    from jarvis_local.tools import weather

    class R:
        def __init__(self, datos): self._d = datos
        def raise_for_status(self): pass
        def json(self): return self._d

    pronostico = {"current": {"temperature_2m": 21.0, "relative_humidity_2m": 60,
                              "apparent_temperature": 20.0, "weather_code": 0, "wind_speed_10m": 5},
                  "daily": {"temperature_2m_max": [25.0], "temperature_2m_min": [15.0]}}
    monkeypatch.setattr(weather, "geocode_city", lambda c: {"name": "Cali", "country": "Colombia",
                                                            "latitude": 3.4, "longitude": -76.5})
    monkeypatch.setattr(weather.requests, "get", lambda *a, **k: R(pronostico))
    emitidas = []
    tarjetas.instalar(emitidas.append)
    plan = weather.get_weather("Cali")
    assert "Cali" in plan.result
    assert emitidas == [{"tipo": "clima", "ciudad": "Cali", "descripcion": "cielo despejado",
                         "icono": "sol", "temperatura": 21.0, "maxima": 25.0, "minima": 15.0}]


def test_get_weather_sin_gancho_o_con_gancho_roto_sigue_respondiendo(monkeypatch):
    from jarvis_local.tools import weather
    monkeypatch.setattr(weather, "geocode_city", lambda c: {"name": "Cali", "country": "CO",
                                                            "latitude": 0, "longitude": 0})

    class R:
        def raise_for_status(self): pass
        def json(self): return {"current": {"temperature_2m": 1, "relative_humidity_2m": 1,
                                            "apparent_temperature": 1, "weather_code": 3,
                                            "wind_speed_10m": 1}, "daily": {}}
    monkeypatch.setattr(weather.requests, "get", lambda *a, **k: R())
    assert weather.get_weather("Cali").status.name == "EXECUTED"
    monkeypatch.setattr(weather, "_tarjeta_hook", lambda d: 1 / 0)
    assert weather.get_weather("Cali").status.name == "EXECUTED"


def test_ver_memoria_emite_su_tarjeta(tmp_path, monkeypatch):
    from jarvis_local.tools import memoria
    monkeypatch.setattr(memoria, "_data_dir", lambda: tmp_path)
    emitidas = []
    tarjetas.instalar(emitidas.append)
    memoria.ver_memoria()
    assert len(emitidas) == 1 and emitidas[0]["tipo"] == "memoria"
    assert validar_tarjeta(emitidas[0]) is not None


def test_tarjeta_que_no_cumple_el_esquema_no_se_emite(monkeypatch):
    from jarvis_local.tools import weather
    emitidas = []
    tarjetas.instalar(emitidas.append)
    weather._tarjeta_hook({"ciudad": "", "temperatura": 1})
    assert emitidas == []


def test_calendario_emite_su_tarjeta(monkeypatch):
    from jarvis_local.tools import gcalendar

    class Eventos:
        def list(self, **k): return self
        def execute(self): return {"items": [{"start": {"dateTime": "2026-12-04T10:00:00Z"},
                                               "summary": "Reunión"}]}

    class Servicio:
        def events(self): return Eventos()

    # googleapiclient es una dependencia opcional (extra «calendar») que el CI
    # no instala; el servicio está simulado, basta con que el import pase.
    import sys
    import types
    monkeypatch.setitem(sys.modules, "googleapiclient", types.ModuleType("googleapiclient"))
    monkeypatch.setattr(gcalendar, "_get_service", lambda: Servicio())
    monkeypatch.setattr(gcalendar, "CREDENTIALS_FILE", Path(__file__))
    emitidas = []
    tarjetas.instalar(emitidas.append)
    plan = gcalendar.upcoming_events()
    assert plan.status.name == "EXECUTED"
    assert emitidas == [{"tipo": "agenda", "titulo": "Próximos eventos",
                         "eventos": [{"hora": "2026-12-04 10:00", "titulo": "Reunión"}]}]


def test_runtime_lleva_la_tarjeta_a_la_tablet(qapp):
    """`instalar_tarjetas` cruza del hilo de la herramienta al puente (señal Qt)."""
    from jarvis_local.ui.robot.runtime import RobotRuntime
    from test.test_robot_runtime import _Chat, _Vm, _Voz  # dobles del runtime
    bridge = RobotBridge()
    runtime = RobotRuntime(bridge, _Vm(), _Chat(), _Voz(),
                           alternar_chat=lambda: None, cerrar_chat=lambda: None)
    runtime.instalar_tarjetas()
    visto = []
    bridge.mensaje.connect(lambda r, t: visto.append((r, json.loads(t))))
    from jarvis_local.tools import weather
    weather._tarjeta_hook({"ciudad": "Cali", "descripcion": "x", "codigo": 0, "temperatura": 20})
    assert visto and visto[0][0] == "tarjeta" and visto[0][1]["ciudad"] == "Cali"


def test_correos_recientes_emite_su_tarjeta_y_no_si_esta_vacia(monkeypatch):
    from jarvis_local.tools import gmail
    emitidas = []
    tarjetas.instalar(emitidas.append)
    monkeypatch.setattr(gmail, "leer_correos", lambda limite=5, solo_no_leidos=False: [
        {"de": "Ana Ruiz", "asunto": "Reunión del lunes", "no_leido": True}])
    assert gmail.correos_recientes().status.name == "EXECUTED"
    assert emitidas == [{"tipo": "correos", "correos": [
        {"de": "Ana Ruiz", "asunto": "Reunión del lunes"}]}]
    assert validar_tarjeta(emitidas[0]) is not None
    emitidas.clear()
    monkeypatch.setattr(gmail, "leer_correos", lambda limite=5, solo_no_leidos=False: [])
    gmail.correos_recientes()
    assert emitidas == []                      # bandeja vacía: sin tarjeta


def test_correos_con_gancho_roto_sigue_respondiendo(monkeypatch):
    from jarvis_local.tools import gmail
    monkeypatch.setattr(gmail, "leer_correos", lambda limite=5, solo_no_leidos=False: [
        {"de": "A", "asunto": "B", "no_leido": False}])
    monkeypatch.setattr(gmail, "_tarjeta_hook", lambda d: 1 / 0)
    assert gmail.correos_recientes().status.name == "EXECUTED"


def test_preparame_el_dia_emite_la_tarjeta_del_plan(monkeypatch):
    from datetime import datetime

    from jarvis_local.tools import dia
    ahora = datetime(2026, 12, 4, 8, 0).astimezone()
    monkeypatch.setattr(dia, "eventos_de_hoy", lambda a: [])
    monkeypatch.setattr(dia, "clima_actual", lambda: "soleado")
    monkeypatch.setattr(dia, "recordatorios_de_hoy", lambda a: [])
    monkeypatch.setattr(dia, "correos_sin_leer", lambda: [])
    monkeypatch.setattr(dia, "_ultima", None)
    emitidas = []
    tarjetas.instalar(emitidas.append)
    assert dia.preparar_dia(ahora).status.name == "EXECUTED"
    assert len(emitidas) == 1 and emitidas[0]["tipo"] == "plan"
    assert all(p["hecho"] is False and p["texto"] for p in emitidas[0]["pasos"])
    assert validar_tarjeta(emitidas[0]) is not None
