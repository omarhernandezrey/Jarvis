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


# --- La ciudad pedida se respeta aunque el portal no la reconozca en la URL ---
from jarvis_local.tools.jobs import en_ciudad, filtrar_por_ciudad  # noqa: E402


def _o(ubicacion):
    return {"titulo": "Dev", "empresa": "X", "ubicacion": ubicacion}


def test_en_ciudad_ignora_tildes_mayusculas_y_dc():
    assert en_ciudad(_o("Bogotá"), "bogota")
    assert en_ciudad(_o("BOGOTA, D.C."), "Bogotá D.C.")
    assert en_ciudad(_o("Santa Marta, Magdalena"), "santa marta")
    assert not en_ciudad(_o("Medellín"), "Bogotá")
    assert not en_ciudad(_o("Santa Marta"), "Marta Linda")


def test_filtra_las_de_otra_ciudad():
    ofertas = [_o("Bogotá"), _o("Cali"), _o("Bogotá D.C.")]
    assert [o["ubicacion"] for o in filtrar_por_ciudad(ofertas, "Bogotá")] == [
        "Bogotá", "Bogotá D.C."]


def test_ciudad_desconocida_no_devuelve_ofertas_de_otras():
    with open(_FIXTURE, encoding="utf-8") as f:
        jobs = parse_elempleo(f.read())
    assert filtrar_por_ciudad(jobs, "Ciudad Inventada") == []
    assert len(filtrar_por_ciudad(jobs, "bogotá")) == 3


def test_sin_ciudad_no_filtra():
    ofertas = [_o("Cali"), _o("")]
    assert filtrar_por_ciudad(ofertas, "  ") == ofertas


def test_fetch_all_aplica_el_filtro_a_el_empleo(monkeypatch):
    from jarvis_local.tools import jobs as jb
    with open(_FIXTURE, encoding="utf-8") as f:
        html_ee = f.read()

    def falso(url):
        return html_ee if "elempleo" in url else ""
    monkeypatch.setattr(jb, "_fetch", falso)
    assert jb.fetch_all("desarrollador python", "Ciudad Inventada") == []
    assert len(jb.fetch_all("desarrollador python", "Bogotá")) == 3


_FIXTURE_CT = os.path.join(os.path.dirname(__file__), "fixtures",
                           "computrabajo_busqueda.html")


def test_computrabajo_tambien_filtra_por_ciudad(monkeypatch):
    """Computrabajo intercala ofertas de otras ciudades en el listado de
    Bogotá (recorte real 2026-12-08: 2 de Bogotá + 1 de Medellín)."""
    from jarvis_local.tools import jobs as jb
    with open(_FIXTURE_CT, encoding="utf-8") as f:
        html_ct = f.read()

    def falso(url):
        return html_ct if "computrabajo" in url else ""
    monkeypatch.setattr(jb, "_fetch", falso)
    # "programador" aparece en una de Bogotá; "desarrollador" en la otra y en
    # la de Medellín: con es_relevante sobre un cargo amplio quedan las 3.
    ofertas = jb.fetch_all("desarrollador coordinador programador", "Bogotá")
    assert ofertas, "el parser de Computrabajo debe leer el recorte real"
    assert all("Bogot" in o["ubicacion"] for o in ofertas)
    sin_ciudad = jb.fetch_all("desarrollador coordinador programador", "")
    assert any("Medell" in o["ubicacion"] for o in sin_ciudad)


def test_una_oferta_sin_ubicacion_no_se_descarta():
    """Revisión: si el portal cambia su marcado y el parser no halla la ubicación,
    el filtro vaciaba la fuente entera. Sin ubicación no consta que sea de otra ciudad."""
    ofertas = [{"titulo": "Dev", "ubicacion": ""}, {"titulo": "QA"},
               {"titulo": "Ops", "ubicacion": "Medellín, Antioquia"}]
    assert [o["titulo"] for o in filtrar_por_ciudad(ofertas, "Bogotá")] == ["Dev", "QA"]
