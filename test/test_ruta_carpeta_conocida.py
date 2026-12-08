"""«crea una carpeta X en Documentos.» debe caer en ~/Documentos/X, no en
Documentos/Documentos/X, y la puntuacion final de la frase no entra en la ruta.
Todo sobre un HOME falso en tmp_path: no se toca el disco real."""
from pathlib import Path

import pytest

from jarvis_local.intent.parser import parse_intent
from jarvis_local.tools.files import create_directory, create_file


@pytest.fixture
def home(tmp_path, monkeypatch):
    dirs = {"documents": tmp_path / "Documentos", "downloads": tmp_path / "Descargas",
            "desktop": tmp_path / "Escritorio", "music": tmp_path / "Musica",
            "pictures": tmp_path / "Imagenes", "videos": tmp_path / "Videos"}
    for d in dirs.values():
        d.mkdir()
    fake = lambda kind: str(dirs[kind])  # noqa: E731
    import jarvis_local.config as cfg
    import jarvis_local.intent.parser as parser
    import jarvis_local.safety.permissions as perm
    for mod in (cfg, parser, perm):
        monkeypatch.setattr(mod, "user_dir", fake)
    monkeypatch.setattr(perm, "ALLOWED_FOLDERS", [str(d) for d in dirs.values()])
    return tmp_path


@pytest.mark.parametrize("frase", [
    "Jarvis, crea una carpeta llamada prueba-robot en Documentos.",
    "crea una carpeta llamada prueba-robot en Documentos",
    "crea una carpeta llamada prueba-robot en Documentos.",
])
def test_crear_carpeta_en_documentos(home, frase):
    r = parse_intent(frase)
    assert r.tool == "create_directory"
    esperado = home / "Documentos" / "prueba-robot"
    assert Path(r.arguments["path"]) == esperado
    plan = create_directory(r.arguments["path"])
    assert esperado.is_dir()
    assert not (home / "Documentos" / "Documentos").exists()
    assert plan is not None


def test_crear_archivo_en_descargas_con_punto(home):
    r = parse_intent("crea un archivo notas.txt en Descargas.")
    assert Path(r.arguments["path"]) == home / "Descargas" / "notas.txt"
    create_file(r.arguments["path"], "hola")
    assert (home / "Descargas" / "notas.txt").read_text() == "hola"


def test_herramienta_resuelve_nombre_conocido_sin_parser(home):
    create_directory("Descargas/sub")
    assert (home / "Descargas" / "sub").is_dir()


def test_ruta_relativa_genuina_sigue_anclada_a_documentos(home):
    r = parse_intent("crea una carpeta nueva en proyectos/app.")
    assert r.tool == "create_directory"
    create_directory(r.arguments["path"])
    assert (home / "Documentos" / "proyectos" / "app" / "nueva").is_dir()


def test_no_abre_rutas_fuera_de_la_politica(home):
    r = parse_intent("crea una carpeta x en /etc.")
    assert r.tool != "create_directory"
    plan = create_directory("Documentos/../../fuera")
    assert not (home.parent / "fuera").exists()
    assert plan.status.name != "EXECUTED"
