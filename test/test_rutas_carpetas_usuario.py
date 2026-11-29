"""Las carpetas del usuario se nombran de palabra («Descargas», «~/Documentos»)
y `listar_archivos` las encuentra, sin abrir nada fuera de lo permitido."""
from pathlib import Path

import pytest

from jarvis_local import config
from jarvis_local.safety import permissions
from jarvis_local.safety.policy import ActionStatus
from jarvis_local.tools import files


@pytest.fixture
def casa(tmp_path, monkeypatch):
    """Un home falso con Documentos y Descargas, ambas permitidas."""
    docs = tmp_path / "Documentos"
    desc = tmp_path / "Descargas"
    (docs / "Jarvis").mkdir(parents=True)
    desc.mkdir()
    (docs / "nota.txt").write_text("x")
    (docs / "Jarvis" / "plan.md").write_text("x")
    (desc / "factura.pdf").write_text("x")
    (tmp_path / "secreto.txt").write_text("x")
    carpetas = {"documents": docs, "downloads": desc}

    def user_dir(kind):
        return str(carpetas.get(kind, tmp_path / kind))

    monkeypatch.setattr(config, "user_dir", user_dir)
    monkeypatch.setattr(permissions, "user_dir", user_dir)
    monkeypatch.setattr(permissions, "ALLOWED_FOLDERS", [str(docs), str(desc)])
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    return tmp_path


@pytest.mark.parametrize("dicho, carpeta", [
    ("Documentos", "Documentos"),
    ("documentos", "Documentos"),
    ("~/Documentos", "Documentos"),
    ("Descargas", "Descargas"),
    ("descargas", "Descargas"),
    ("DESCARGAS", "Descargas"),
    ("~/Descargas", "Descargas"),
    ("Downloads", "Descargas"),
    ("Documentos/Jarvis", "Documentos/Jarvis"),
    ("Jarvis", "Documentos/Jarvis"),
])
def test_resuelve_la_carpeta_dicha_de_palabra(casa, dicho, carpeta):
    plan = files.list_files(dicho)
    assert plan.status == ActionStatus.EXECUTED, plan.reason
    assert Path(plan.params["path"]) == (casa / carpeta).resolve()


def test_documentos_no_se_duplica(casa):
    plan = files.list_files("Documentos")
    assert "nota.txt" in plan.result and "Documentos/Documentos" not in plan.params["path"]


def test_descargas_lista_su_contenido(casa):
    assert "factura.pdf" in files.list_files("descargas").result


def test_subcarpeta_real_de_documentos_tiene_prioridad(casa):
    (casa / "Documentos" / "descargas").mkdir()
    (casa / "Documentos" / "descargas" / "propio.txt").write_text("x")
    assert "propio.txt" in files.list_files("descargas").result


def test_ruta_absoluta_queda_igual(casa):
    absoluta = str(casa / "Descargas")
    assert config.resolver_ruta_usuario(absoluta) == absoluta
    assert config.resolver_ruta_usuario("") == ""


@pytest.mark.parametrize("fuera", ["~", "~/secreto.txt", "~/.ssh", "/etc",
                                   "Descargas/../../secreto.txt",
                                   "Documentos/../secreto.txt"])
def test_no_abre_nada_fuera_de_lo_permitido(casa, fuera):
    plan = files.list_files(fuera)
    assert plan.status != ActionStatus.EXECUTED


def test_carpeta_inexistente_sigue_avisando(casa):
    plan = files.list_files("Descargas/no-existe")
    assert plan.status != ActionStatus.EXECUTED
    assert "no existe" in plan.reason.lower()


# ── buscar_archivos resuelve las carpetas igual que listar_archivos ─────


@pytest.mark.parametrize("dicho", ["Descargas", "descargas", "~/Descargas",
                                   "Downloads"])
def test_buscar_resuelve_la_carpeta_dicha_de_palabra(casa, dicho):
    plan = files.search_files("factura", dicho)
    assert plan.status == ActionStatus.EXECUTED
    assert plan.result == str(casa / "Descargas" / "factura.pdf")


def test_buscar_en_documentos_no_duplica_la_carpeta(casa):
    plan = files.search_files("plan", "Documentos")
    assert plan.status == ActionStatus.EXECUTED
    assert plan.params["path"] == str(casa / "Documentos")
    assert plan.result == str(casa / "Documentos" / "Jarvis" / "plan.md")


@pytest.mark.parametrize("fuera", ["~", "~/.ssh", "/etc", "Documentos/../.."])
def test_buscar_no_mira_fuera_de_lo_permitido(casa, fuera):
    plan = files.search_files("secreto", fuera)
    assert plan.status == ActionStatus.BLOCKED
    assert "secreto.txt" not in (plan.result or "")
