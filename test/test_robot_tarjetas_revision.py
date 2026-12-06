"""Tarjetas del robot: endurecimiento tras la revisión."""
from __future__ import annotations

import json

from jarvis_local.tools import memoria
from jarvis_local.ui.robot import tarjetas
from jarvis_local.ui.robot.tarjeta_validar import validar_tarjeta
from jarvis_local.utf16 import largo_utf16, recortar_utf16


def test_numero_gigante_se_rechaza_sin_lanzar():
    tarjeta = {"tipo": "grafico", "modo": "barras", "etiquetas": ["a"], "valores": [10**400]}
    assert validar_tarjeta(tarjeta) is None
    assert validar_tarjeta(json.dumps(tarjeta)) is None
    clima = {"tipo": "clima", "ciudad": "X", "descripcion": "", "icono": "sol", "temperatura": 10**400}
    assert validar_tarjeta(clima) is None


def test_data_url_con_salto_final_se_rechaza():
    ok = "data:image/png;base64,AAAA"
    assert validar_tarjeta({"tipo": "imagen", "src": ok}) is not None
    assert validar_tarjeta({"tipo": "imagen", "src": ok + "\n"}) is None


def test_plan_recorta_filtra_y_limita():
    pasos = [{"texto": "x" * 500, "hora": "9" * 50, "hecho": False},
             {"texto": "   "}, {"texto": ""}, "no soy dict", {"hora": "10:00"},
             *[{"texto": f"paso {i}"} for i in range(40)]]
    t = tarjetas.tarjeta_plan(pasos)
    assert t is not None
    assert len(t["pasos"]) == 20
    assert len(t["pasos"][0]["texto"]) == 160 and len(t["pasos"][0]["hora"]) == 20
    assert all(p["texto"] for p in t["pasos"])


def test_plan_sin_pasos_validos_es_none():
    assert tarjetas.tarjeta_plan([{"texto": ""}, 3]) is None


def test_recorte_utf16_no_parte_pares_y_pasa_el_validador():
    assert recortar_utf16("a😀b", 2) == "a"
    assert largo_utf16(recortar_utf16("😀" * 100, 160)) <= 160
    t = tarjetas.tarjeta_plan([{"texto": "😀" * 200}])
    assert t is not None and largo_utf16(t["pasos"][0]["texto"]) <= 160
    assert largo_utf16(memoria._seguro("😀" * 300, 200)) <= 200  # noqa: SLF001
