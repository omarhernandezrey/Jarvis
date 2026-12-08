"""Wikipedia: una página de desambiguación no se resume como si fuera datos."""
from unittest.mock import MagicMock, patch

from jarvis_local.safety.policy import ActionStatus
from jarvis_local.tools import wiki


def _resp(json_data, status=200):
    r = MagicMock(status_code=status)
    r.json.return_value = json_data
    r.raise_for_status.return_value = None
    return r


def _get_falso(summary, titulos):
    def get(url, params=None, **_):
        if url == wiki.SEARCH_URL:
            return _resp(["q", titulos[: params["limit"]]])
        return _resp(summary)
    return get


def test_desambiguacion_devuelve_los_articulos_concretos():
    summary = {"type": "disambiguation", "title": "Rust",
               "extract": "El nombre Rust puede referirse a: un álbum…"}
    titulos = ["Rust", "Rust in Peace", "Rust (lenguaje de programación)",
               "Rust (película)"]
    with patch.object(wiki.requests, "get", side_effect=_get_falso(summary, titulos)):
        plan = wiki.wiki_summary("Rust")
    assert plan.status == ActionStatus.EXECUTED
    assert "Rust (lenguaje de programación)" in plan.result
    assert "ambiguo" in plan.result
    assert "puede referirse" not in plan.result       # no el extracto vacío
    assert "Rust; " not in plan.result                # no se ofrece a sí misma


def test_desambiguacion_sin_alternativas_pregunta():
    summary = {"type": "disambiguation", "title": "Xyz", "extract": "Xyz puede…"}
    with patch.object(wiki.requests, "get", side_effect=_get_falso(summary, ["Xyz"])):
        plan = wiki.wiki_summary("Xyz")
    assert "¿A cuál se refiere?" in plan.result


def test_articulo_normal_sigue_resumiendose():
    summary = {"type": "standard", "title": "Python",
               "extract": "Python es un lenguaje. Creado en 1991. Muy usado. Extra."}
    with patch.object(wiki.requests, "get",
                      side_effect=_get_falso(summary, ["Python"])):
        plan = wiki.wiki_summary("Python")
    assert plan.result == "Según Wikipedia: Python es un lenguaje. Creado en 1991. Muy usado."
