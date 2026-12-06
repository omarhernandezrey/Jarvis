"""El Empleo: URL de busqueda que filtra y parseo contra HTML real (offline)."""
import os

from jarvis_local.tools.jobs import (
    build_elempleo_url,
    es_relevante,
    parse_elempleo,
)

_FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures",
                        "elempleo_busqueda.html")


def test_url_con_ciudad():
    assert build_elempleo_url("Desarrollador Python", "Bogotá") == (
        "https://www.elempleo.com/co/ofertas-empleo/bogota/"
        "trabajo-desarrollador-python")


def test_url_sin_ciudad():
    assert build_elempleo_url("Desarrollador Python") == (
        "https://www.elempleo.com/co/ofertas-empleo/trabajo-desarrollador-python")


def test_parse_fixture_real():
    with open(_FIXTURE, encoding="utf-8") as f:
        jobs = parse_elempleo(f.read())
    assert len(jobs) == 3
    for j in jobs:
        assert j["fuente"] == "El Empleo"
        assert j["titulo"]
        assert j["link"].startswith("https://www.elempleo.com/co/ofertas-trabajo/")
        assert "bogot" in j["ubicacion"].lower()
        assert es_relevante(j["titulo"], "desarrollador python")
