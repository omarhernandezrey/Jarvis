"""Ollama ya no existe en JARVIS: el único cerebro es Claude y, sin él, las
capas locales siguen funcionando y el chat explica por qué no hay Claude."""
import re
import subprocess
import sys
from pathlib import Path

from jarvis_local.jarvis import Jarvis
from jarvis_local.llm_client.brain import crear_cliente

RAIZ = Path(__file__).resolve().parent.parent
MENSAJE = "No tengo conexión con Claude, señor"


def test_ningun_ollama_en_el_codigo_de_jarvis_local():
    """Grep de «ollama» (cualquier capitalización) en todo jarvis_local."""
    ofensores = []
    for ruta in (RAIZ / "jarvis_local").rglob("*"):
        if not ruta.is_file() or "__pycache__" in ruta.parts:
            continue
        try:
            texto = ruta.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue        # binarios (modelos, imágenes)
        for n, linea in enumerate(texto.splitlines(), 1):
            if re.search(r"ollama", linea, re.IGNORECASE):
                ofensores.append(f"{ruta.relative_to(RAIZ)}:{n}")
    assert not ofensores, f"quedan menciones a Ollama: {ofensores[:10]}"


def test_sin_claude_el_parser_sigue_funcionando():
    j = Jarvis()
    assert not j.client.claude_disponible()
    r = j.chat("que hora es")
    assert r and MENSAJE not in r
    assert j.last_reply_kind in ("fast", "tool", "exact")


def test_sin_claude_el_chat_da_el_mensaje_claro_y_no_lanza():
    j = Jarvis()
    r = j.chat("explica el algoritmo de quicksort en detalle")
    assert MENSAJE in r
    assert "JARVIS_NO_CLAUDE" in r or "desactivado" in r


def test_sin_claude_el_mensaje_no_se_guarda_en_el_historial():
    j = Jarvis()
    j.history.clear()
    j.chat("explica el algoritmo de quicksort en detalle")
    assert all(MENSAJE not in m["content"] for m in j.history.get_messages())


def test_el_arranque_sin_claude_no_aborta():
    """Construir Jarvis y el cliente sin API key ni red no lanza nada."""
    cliente = crear_cliente()
    assert not cliente.claude_disponible()
    assert cliente.motivo_no_disponible()
    assert "SIN Claude" in cliente.estado()
    assert Jarvis() is not None


def test_el_proceso_arranca_sin_claude_ni_ollama(tmp_path):
    """Arranque real en un proceso aparte, sin API key y con Claude apagado."""
    codigo = ("from jarvis_local.jarvis import Jarvis;"
              "j = Jarvis(); print('ARRANCO', j.client.claude_disponible())")
    env = {"PATH": "/usr/bin:/bin", "JARVIS_NO_CLAUDE": "1", "HOME": str(tmp_path),
           "QT_QPA_PLATFORM": "offscreen", "JARVIS_BASE_DIR": str(tmp_path / "base")}
    r = subprocess.run([sys.executable, "-c", codigo], cwd=RAIZ, env=env,
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-500:]
    assert "ARRANCO False" in r.stdout
