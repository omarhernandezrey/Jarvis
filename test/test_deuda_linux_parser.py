"""Deuda Linux: «ábreme la segunda» (empleo) y «se me antoja escuchar música»."""
import pytest

from jarvis_local.intent.parser import parse_intent
from jarvis_local.tools import jobs


@pytest.fixture
def listado(monkeypatch):
    monkeypatch.setattr(jobs, "_last_results", [{"link": "http://x"}] * 5)


@pytest.fixture
def sin_listado(monkeypatch):
    monkeypatch.setattr(jobs, "_last_results", [])


@pytest.mark.parametrize("frase,n", [
    ("abreme la segunda", 2), ("ábreme la segunda", 2),
    ("Ábreme la primera oferta", 1), ("abre la tercera vacante", 3),
    ("muéstrame la cuarta", 4), ("muestrame el quinto", 5),
    ("ver la décima", 10), ("abrir el segundo", 2),
    ("abre la 3", 3), ("abreme la oferta numero 4", 4),
    ("jarvis, ábreme la segunda.", 2),
])
def test_abrir_ordinal_con_listado(listado, frase, n):
    r = parse_intent(frase)
    assert (r.kind, r.tool, r.arguments) == ("tool_execute", "open_job", {"number": n})


@pytest.mark.parametrize("frase", ["abreme la segunda", "ábreme la 2"])
def test_abrir_ordinal_sin_listado_no_captura(sin_listado, frase):
    assert parse_intent(frase).tool != "open_job"


@pytest.mark.parametrize("frase", [
    "abre la segunda ventana de chrome", "abre la carpeta", "abre el navegador"])
def test_abrir_ordinal_negativos(listado, frase):
    assert parse_intent(frase).tool != "open_job"


@pytest.mark.parametrize("frase", [
    "se me antoja escuchar algo de música", "se me antoja escuchar musica",
    "quiero escuchar un poco de música", "me apetece escuchar música",
    "me provoca escuchar algo de musica", "ponme a escuchar música".replace(" a ", " "),
    "me gustaría escuchar música",
])
def test_escuchar_musica(frase):
    r = parse_intent(frase)
    assert r.kind == "tool_execute" and r.tool == "play_music"


@pytest.mark.parametrize("frase", [
    "no quiero música", "quiero escuchar a mi jefe",
    "no se me antoja escuchar música", "no quiero escuchar música",
])
def test_escuchar_musica_negativos(frase):
    r = parse_intent(frase)
    assert r.tool not in ("play_music", "spotify_play")
