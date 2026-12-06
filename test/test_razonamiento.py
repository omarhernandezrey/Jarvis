"""Razonamiento: la charla y las preguntas van a Claude; el atajo literal no piensa por el usuario."""
import pytest

from jarvis_local import jarvis as J
from jarvis_local.ollama_client import hybrid as H


@pytest.mark.parametrize("frase", [
    "por que el cielo es azul y cuanto tarda la luz del sol en llegar",
    "compara python con go para un proyecto pequeno",
    "si tengo 3 manzanas y regalo la mitad cuantas me quedan",
    "que opinas de mudarme a otra ciudad por trabajo",
    "mi computador va lento, ayudame a diagnosticar que pasa",
    "cuentame algo interesante",
])
def test_razonar_va_a_la_nube(frase):
    assert H.clasificar_dificultad(frase).cerebro == H.NUBE


@pytest.mark.parametrize("frase", ["que hora es", "abre chrome"])
def test_trivial_sigue_local(frase):
    assert H.clasificar_dificultad(frase).cerebro == H.LOCAL


def test_atajo_literal_se_conserva():
    assert J._exact_response("responde solo hola") == "hola"
    assert J._exact_response('di solo "si, senor"') == "si, senor"


def test_atajo_pregunta_condicional_no_es_literal():
    assert J._exact_response("responde solo si debo llevar paraguas manana segun el clima") is None


def test_prompt_ya_no_limita_la_longitud():
    from pathlib import Path
    txt = (Path(J.__file__).parent / "prompts" / "system.txt").read_text(encoding="utf-8")
    assert "2-3 oraciones" not in txt and "razona" in txt


def test_config_apunta_a_sonnet():
    from jarvis_local.config import get_config
    c = get_config()["claude"]
    assert c["model"] == "claude-sonnet-5-5" and c["max_tokens_chat"] >= 2000


def test_pedir_analisis_con_dato_va_a_la_nube_y_no_al_parser():
    f = "revisa el estado del sistema y dime que ves y que haria"
    assert H.clasificar_dificultad(f).cerebro == H.NUBE
    assert J._parse_and_execute(f, object()) is None
    assert H.clasificar_dificultad("estado del sistema").cerebro == H.LOCAL
