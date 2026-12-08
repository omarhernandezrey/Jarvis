"""Haiku omitía tildes en el chat («No es malo, senor Omar», «sesion»,
«energia») aunque el prompt las tuviera: se reparan en su salida."""
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from jarvis_local.agent import prompts
from jarvis_local.llm_client.brain import ClaudeBrain
from jarvis_local.ortografia import restaurar_tildes, restaurar_tildes_stream

HAIKU, SONNET = "claude-haiku-5-5", "claude-sonnet-5-5"
SIN = ("No es malo, senor Omar. Hibernar guarda su sesion y ahorra energia; "
       "tambien es util para la bateria.")
CON = ("No es malo, señor Omar. Hibernar guarda su sesión y ahorra energía; "
       "también es útil para la batería.")


def test_restaura_las_palabras_sin_ambiguedad():
    assert restaurar_tildes(SIN) == CON


@pytest.mark.parametrize("sin,con", [
    ("Senor", "Señor"), ("SENOR", "SEÑOR"), ("la configuracion", "la configuración"),
    ("Informacion util", "Información útil"), ("dias", "días"),
    ("es una buena practica", "es una buena práctica"), ("La ultima vez, esta pagina", "La última vez, esta página"),
])
def test_respeta_mayusculas_y_el_singular_en_cion(sin, con):
    assert restaurar_tildes(sin) == con


@pytest.mark.parametrize("texto", [
    # existen sin tilde: cambiarlas alteraría el sentido
    "mas no esta claro si tu solo como publico lo practica",
    "el ano y los anos", "él practica y ultima detalles",
    # plural sin tilde, inglés y palabras que ya la llevan
    "las configuraciones", "the information version decision", CON,
])
def test_no_toca_lo_ambiguo_ni_lo_correcto(texto):
    assert restaurar_tildes(texto) == texto


def test_es_idempotente():
    assert restaurar_tildes(restaurar_tildes(SIN)) == CON


def test_stream_con_palabras_partidas_entre_trozos():
    trozos = ["No es malo, se", "nor Omar. Hibernar guarda su se", "sion y ahorra ",
              "ener", "gia; tambien es util para la bateri", "a."]
    salida = list(restaurar_tildes_stream(trozos))
    assert "".join(salida) == CON
    assert salida[0] == "No es malo, "     # no espera al final para hablar


def _cerebro(respuesta):
    claude = MagicMock()
    claude.chat.side_effect = lambda m, model=None, stream=False: (
        iter(respuesta) if stream else "".join(respuesta))
    return ClaudeBrain(claude=claude, usar_config=False)


@pytest.mark.parametrize("stream", [False, True])
def test_el_cerebro_repara_la_salida_de_haiku(stream):
    r = _cerebro(["No es malo, se", "nor."]).chat([], model=HAIKU, stream=stream)
    assert (r if isinstance(r, str) else "".join(r)) == "No es malo, señor."


@pytest.mark.parametrize("stream", [False, True])
def test_el_cerebro_no_toca_la_salida_de_sonnet(stream):
    r = _cerebro(["senor"]).chat([], model=SONNET, stream=stream)
    assert (r if isinstance(r, str) else "".join(r)) == "senor"


def test_los_prompts_dan_ejemplo_de_ortografia():
    """El modelo imita el texto del prompt: debe llevar tildes."""
    system = (Path(__file__).resolve().parents[1] / "jarvis_local" / "prompts"
              / "system.txt").read_text(encoding="utf-8")
    for texto in (system, prompts.AGENT_SYSTEM_PROMPT, prompts.CONTEXT_HINT):
        assert restaurar_tildes(texto) == texto
    for sin_tilde in ("senor", " que hacer", "COMO RESPONDER", "UNICA"):
        assert sin_tilde not in system + prompts.AGENT_SYSTEM_PROMPT, sin_tilde


def test_el_texto_del_agente_tambien_se_repara_sin_tocar_las_herramientas():
    """En vivo, Sonnet en modo agente abrió con «Senor, ¿desea…?»."""
    claude = MagicMock()
    llamada = {"name": "abrir", "arguments": {"ruta": "senor/sesion"}}
    claude.chat_with_tools.return_value = {
        "role": "assistant", "content": "Senor, ¿desea la bateria?", "tool_calls": [llamada]}
    msg = ClaudeBrain(claude=claude, usar_config=False).chat_with_tools([], [], model=SONNET)
    assert msg["content"] == "Señor, ¿desea la batería?"
    assert msg["tool_calls"] == [llamada]
