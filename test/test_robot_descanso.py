"""F5 Descanso: lectura/validación de `robot.descanso_min`, su paso a la escena y el aviso dormido/despierto.

La lógica del tiempo (dormirse, despertar, saludo) vive en la escena y se prueba en
`robot_web/test/descanso.test.ts`; aquí se blinda lo que decide Python.
"""
from __future__ import annotations

import math
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from jarvis_local.ui.robot.puente import (
    DESCANSO_DEFECTO_MIN,
    DESCANSO_MAX_MIN,
    RobotBridge,
    validar_descanso_min,
)

RAIZ = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("valor, esperado", [
    (5, 5.0), (0.1, 0.1), (0, 0.0), (0.0, 0.0), (12.5, 12.5), (DESCANSO_MAX_MIN, DESCANSO_MAX_MIN),
    (10**9, DESCANSO_MAX_MIN),
])
def test_validar_acepta_numeros_no_negativos_con_decimales(valor, esperado):
    assert validar_descanso_min(valor) == esperado


@pytest.mark.parametrize("valor", [
    -1, -0.1, "5", "abc", "", None, True, False, [], {}, math.nan, math.inf, -math.inf,
])
def test_validar_negativo_o_no_numerico_da_el_defecto(valor):
    assert validar_descanso_min(valor) == DESCANSO_DEFECTO_MIN == 5.0


def test_config_yaml_declara_robot_descanso_min_valido():
    """Existe y es un valor aceptado tal cual (sin caer al defecto); no fija el número: se puede
    poner 0.1 en config.yaml para verificar en vivo sin romper la suite."""
    cfg = yaml.safe_load((RAIZ / "config.yaml").read_text(encoding="utf-8"))
    valor = cfg["robot"]["descanso_min"]
    assert validar_descanso_min(valor, defecto=-1.0) == float(min(valor, DESCANSO_MAX_MIN))


@pytest.mark.parametrize("config, esperado", [
    ({"robot": {"descanso_min": 0.1}}, 0.1),
    ({"robot": {"descanso_min": 0}}, 0.0),
    ({"robot": {"descanso_min": 20}}, 20.0),
    ({"robot": {"descanso_min": -3}}, 5.0),
    ({"robot": {"descanso_min": "mucho"}}, 5.0),
    ({"robot": {"descanso_min": None}}, 5.0),
    ({"robot": {}}, 5.0),
    ({"robot": "no soy un dict"}, 5.0),
    ({}, 5.0),
])
def test_app_lee_la_config_y_la_pasa_a_la_escena(qapp, monkeypatch, config, esperado):
    from jarvis_local.ui.robot import app

    monkeypatch.setattr("jarvis_local.config.get_config", lambda: config)
    ventana = SimpleNamespace(bridge=RobotBridge())
    llegadas = []
    ventana.bridge.descanso.connect(llegadas.append)
    app._aplicar_descanso(ventana)
    assert llegadas == [esperado]
    assert ventana.bridge.descanso_min == esperado


def test_app_sin_config_legible_usa_el_defecto(qapp, monkeypatch):
    from jarvis_local.ui.robot import app

    def roto():
        raise RuntimeError("config.yaml ilegible")

    monkeypatch.setattr("jarvis_local.config.get_config", roto)
    ventana = SimpleNamespace(bridge=RobotBridge())
    app._aplicar_descanso(ventana)
    assert ventana.bridge.descanso_min == 5.0


def test_puente_reenvia_los_minutos_cuando_la_escena_conecta(qapp):
    b = RobotBridge()
    assert b.descanso_min == 5.0
    b.poner_descanso(0.1)
    llegadas = []
    b.descanso.connect(llegadas.append)
    b.listo()  # la página carga DESPUÉS de fijar el valor: debe recibirlo igualmente
    assert llegadas == [0.1]


def test_puente_valor_invalido_no_deja_un_valor_peligroso(qapp):
    b = RobotBridge()
    b.poner_descanso(0.5)
    assert b.poner_descanso(-9) == 5.0   # vuelve al defecto, no conserva el anterior ni acepta el negativo
    assert b.descanso_min == 5.0


def test_puente_dormido_avisa_solo_de_los_cambios(qapp):
    b = RobotBridge()
    cambios = []
    b.dormidoCambio.connect(cambios.append)
    assert b.dormido_actual is False
    b.dormido(True)
    b.dormido(True)
    assert b.dormido_actual is True
    b.dormido(False)
    assert cambios == [True, False]


def test_puente_escena_recargada_despierta(qapp):
    b = RobotBridge()
    b.dormido(True)
    b.listo()
    assert b.dormido_actual is False

