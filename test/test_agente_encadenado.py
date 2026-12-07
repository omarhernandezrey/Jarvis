"""Encadenado del agente con Claude, chistes con tema y arreglos del parser."""
from unittest.mock import MagicMock, patch

import pytest

from jarvis_local.agent import decision_log, loop
from jarvis_local.agent.registry import get_tool
from jarvis_local.intent.parser import parse_intent
from jarvis_local.tools import jokes


def _ofrecidas(*nombres):
    return [get_tool(n).schema() for n in nombres]


def _llamada(nombre, args):
    return {"role": "assistant", "content": "",
            "tool_calls": [{"function": {"name": nombre, "arguments": args}}]}


@pytest.fixture
def agente(tmp_path, monkeypatch):
    """Cliente falso + ejecucion falsa. Devuelve (client, activar)."""
    monkeypatch.setattr(decision_log, "LOG_PATH", tmp_path / "decisions.jsonl")
    monkeypatch.setattr(loop, "select_tools",
                        lambda *a, **k: _ofrecidas("clima", "contar_chiste"))
    monkeypatch.setattr(loop, "PASOS_ENCADENADOS_CLAUDE", 2)  # el tope por defecto es 5
    client = MagicMock()
    client.ultimo_proveedor = "claude"

    def activar(valor=True):
        monkeypatch.setattr(loop, "_encadenar_con_claude", lambda: valor)
    return client, activar


FRASE = "mira el clima de Cali y segun eso animame"
# Sin condicion sobre el resultado: su secuencia si se puede recordar (las
# compuestas no se cachean, ver test_compuestas_al_agente.py).
FRASE_SIN_CONDICION = "mira el clima de Cali y animame con algo"


# ── encadenado ──────────────────────────────────────────────────────────


def test_apagado_por_defecto_en_el_codigo(monkeypatch):
    """El valor por defecto es el del CODIGO: sin la clave en la configuracion
    no se encadena. No se mira el `config.yaml` del usuario, que puede tenerlo
    encendido."""
    from jarvis_local import config
    monkeypatch.setattr(config, "get_config", lambda: {"agent": {}})
    assert loop._encadenar_con_claude() is False
    monkeypatch.setattr(config, "get_config", lambda: {})
    assert loop._encadenar_con_claude() is False
    monkeypatch.setattr(config, "get_config",
                        lambda: {"agent": {"encadenar_con_claude": True}})
    assert loop._encadenar_con_claude() is True


def test_apagado_el_agente_hace_una_sola_llamada(agente):
    client, activar = agente
    activar(False)
    client.chat_with_tools.side_effect = [_llamada("clima", {"city": "Cali"}),
                                          _llamada("contar_chiste", {})]
    with patch.object(loop, "execute", return_value=("Llueve en Cali", False)):
        r = loop.run_agent(client, FRASE)
    assert client.chat_with_tools.call_count == 1
    assert r.tools_used == ["clima"]


def test_con_claude_encadena_una_segunda_herramienta(agente):
    client, activar = agente
    activar()
    client.chat_with_tools.side_effect = [_llamada("clima", {"city": "Cali"}),
                                          _llamada("contar_chiste", {}),
                                          _llamada("clima", {"city": "Bogota"})]
    with patch.object(loop, "execute",
                      side_effect=[("Llueve en Cali", False), ("Un chiste", False)]) as ej:
        r = loop.run_agent(client, FRASE)
    assert r.tools_used == ["clima", "contar_chiste"]
    assert r.text == "Llueve en Cali\nUn chiste"
    # tope duro: 2 pasos, aunque el modelo quisiera un tercero
    assert client.chat_with_tools.call_count == 2 and ej.call_count == 2
    # el segundo paso vio el resultado del primero, con el aviso
    # (la lista de mensajes es una sola y se va ampliando)
    mensajes = client.chat_with_tools.call_args_list[1].args[0]
    primero = next(m for m in mensajes if m["role"] == "tool")
    assert primero["content"].startswith("Llueve en Cali")
    assert "LISTO" in primero["content"]


def test_si_claude_dice_listo_se_entrega_solo_el_resultado(agente):
    client, activar = agente
    activar()
    client.chat_with_tools.side_effect = [
        _llamada("clima", {"city": "Cali"}),
        {"role": "assistant", "content": "LISTO"}]
    with patch.object(loop, "execute", return_value=("Llueve en Cali", False)):
        r = loop.run_agent(client, "como esta el dia por Cali")
    assert r.text == "Llueve en Cali" and r.tools_used == ["clima"]


def test_no_ejecuta_dos_veces_la_misma_llamada(agente):
    client, activar = agente
    activar()
    client.chat_with_tools.side_effect = [_llamada("clima", {"city": "Cali"}),
                                          _llamada("clima", {"city": "Cali"})]
    with patch.object(loop, "execute", return_value=("Llueve en Cali", False)) as ej:
        r = loop.run_agent(client, "como esta el dia por Cali")
    ej.assert_called_once()
    assert r.text == "Llueve en Cali" and r.tools_used == ["clima"]


def test_sin_claude_no_encadena_aunque_este_activado(agente):
    client, activar = agente
    activar()
    client.ultimo_proveedor = "ninguno"
    client.chat_with_tools.side_effect = [_llamada("clima", {"city": "Cali"}),
                                          _llamada("contar_chiste", {})]
    with patch.object(loop, "execute", return_value=("Llueve en Cali", False)):
        r = loop.run_agent(client, FRASE)
    assert client.chat_with_tools.call_count == 1 and r.tools_used == ["clima"]


def test_una_accion_pendiente_en_el_segundo_paso_corta_y_conserva_lo_hecho(agente):
    client, activar = agente
    activar()
    client.chat_with_tools.side_effect = [_llamada("clima", {"city": "Cali"}),
                                          _llamada("contar_chiste", {})]
    with patch.object(loop, "execute",
                      side_effect=[("Llueve en Cali", False), ("Plan: confirmar", True)]):
        r = loop.run_agent(client, FRASE)
    assert r.pending_confirmation is True
    assert r.text == "Llueve en Cali\nPlan: confirmar"


def test_el_encadenado_recuerda_toda_la_secuencia_en_la_cache(agente):
    client, activar = agente
    activar()
    client.chat_with_tools.side_effect = [_llamada("clima", {"city": "Cali"}),
                                          _llamada("contar_chiste", {})]
    with patch.object(loop, "execute", return_value=("ok", False)), \
            patch.object(loop.decision_cache, "put") as put:
        loop.run_agent(client, FRASE_SIN_CONDICION)
    put.assert_called_once_with(FRASE_SIN_CONDICION, [("clima", {"city": "Cali"}),
                                        ("contar_chiste", {})])


# ── chistes con tema ────────────────────────────────────────────────────


@pytest.mark.parametrize("tema", ["programadores", "programación", "informáticos",
                                  "de computadores"])
def test_chiste_de_programadores_es_de_programadores(tema):
    de_programacion = set(jokes.chistes_de("programacion"))
    assert len(de_programacion) >= 5
    assert not any("abeja" in j or "jaguar" in j for j in de_programacion)
    for _ in range(40):
        assert jokes.tell_joke(tema).result in de_programacion


def test_sin_tema_sigue_contando_cualquiera():
    assert jokes.tell_joke().result in jokes._JOKES


def test_tema_sin_chistes_lo_dice_en_vez_de_colar_otro():
    r = jokes.tell_joke("gatos").result
    assert r.startswith("No tengo chistes de gatos")


def test_el_parser_pasa_el_tema_del_chiste():
    r = parse_intent("búscame un chiste de programadores")
    assert r.tool == "tell_joke" and r.arguments == {"tema": "programadores"}
    r = parse_intent("cuéntame un chiste")
    assert r.tool == "tell_joke" and not r.arguments


def test_el_parser_no_responde_un_tema_que_no_tiene():
    r = parse_intent("cuéntame un chiste sobre gatos")
    assert r.kind == "chat" and r.tool is None


def test_la_herramienta_del_agente_acepta_el_tema():
    tool = get_tool("contar_chiste")
    assert "tema" in tool.parameters["properties"]
    assert tool.parameters["required"] == []


# ── parser: frases que se iban a la herramienta equivocada ──────────────


@pytest.mark.parametrize("frase,herramienta", [
    ("ponme al tanto de lo que pasa en el mundo hoy", "news_headlines"),
    ("ponme al corriente de lo que pasa en el mundo", "news_headlines"),
    ("qué tengo copiado en el portapapeles", "read_clipboard"),
    ("qué hay en el portapapeles", "read_clipboard"),
    ("qué tengo copiado", "read_clipboard"),
    ("cuál es mi dirección de red ahora mismo", "get_ip"),
])
def test_frases_corregidas(frase, herramienta):
    assert parse_intent(frase).tool == herramienta


@pytest.mark.parametrize("frase,herramienta", [
    ("ponme algo de Shakira", "spotify_play"),
    ("pon bohemian rhapsody", "spotify_play"),
    ("copia esto: hola mundo", "clip_write"),
    ("cómo está mi conexión de red", "net_status"),
    ("cuál es mi ip", "get_ip"),
    ("dame las noticias", "news_headlines"),
])
def test_lo_que_ya_funcionaba_sigue_igual(frase, herramienta):
    assert parse_intent(frase).tool == herramienta
