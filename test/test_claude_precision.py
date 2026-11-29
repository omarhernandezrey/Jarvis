"""Precisión del agente con Claude: variante del prompt, rescate de llamadas
escritas como texto, cesión al chat y el arnés que compara proveedores."""
import json
from unittest.mock import MagicMock, patch

import pytest

from jarvis_local.agent import decision_log, loop, prompts
from jarvis_local.agent.registry import get_tool
from jarvis_local.eval import cases_agente, comparar
from jarvis_local.ollama_client.client import OllamaClient
from jarvis_local.ollama_client.hybrid import HybridClient

# ── prompt del agente para Claude ───────────────────────────────────────


def test_para_claude_quita_los_ejemplos_y_explica_como_responder():
    original = [{"role": "system", "content": prompts.AGENT_SYSTEM_PROMPT},
                {"role": "user", "content": "clima en Cali"}]
    adaptado = prompts.para_claude(original)
    system = adaptado[0]["content"]
    assert "[llama" not in system and "EJEMPLOS:" not in system
    assert "tool use" in system and prompts.SOLO_CHAT in system
    # Las reglas siguen intactas y el resto de mensajes no se toca.
    assert "TU UNICA TAREA AHORA" in system
    assert adaptado[1] is original[1]


def test_para_claude_no_modifica_el_original_ni_pierde_la_pista_de_contexto():
    contenido = prompts.AGENT_SYSTEM_PROMPT + "\n\n" + prompts.CONTEXT_HINT
    original = [{"role": "system", "content": contenido}]
    adaptado = prompts.para_claude(original)
    assert original[0]["content"] == contenido          # Ollama conserva sus ejemplos
    assert adaptado[0]["content"].endswith(prompts.CONTEXT_HINT)
    assert "[llama" not in adaptado[0]["content"]


def test_para_claude_deja_en_paz_otros_mensajes_de_sistema():
    otros = [{"role": "system", "content": "Eres JARVIS, conversa."},
             {"role": "user", "content": [{"type": "text", "text": "hola"}]}]
    assert prompts.para_claude(otros) == otros


def test_el_prompt_de_ollama_conserva_sus_ejemplos():
    """El 3B local depende de los few-shot: no se le pueden quitar."""
    assert '[llama abrir_aplicacion(app="chrome")]' in prompts.AGENT_SYSTEM_PROMPT


def test_el_hibrido_da_a_claude_su_variante_y_a_ollama_el_original():
    mensajes = [{"role": "system", "content": prompts.AGENT_SYSTEM_PROMPT},
                {"role": "user", "content": "clima en Cali"}]
    claude = MagicMock()
    claude.chat_with_tools.side_effect = RuntimeError("sin red")
    h = HybridClient(claude=claude, usar_config=False)
    with patch.object(OllamaClient, "chat_with_tools",
                      return_value={"role": "assistant", "content": "local"}) as base:
        h.chat_with_tools(mensajes, [])
    enviado_a_claude = claude.chat_with_tools.call_args.args[0]
    assert "EJEMPLOS:" not in enviado_a_claude[0]["content"]
    assert base.call_args.args[0][0]["content"] == prompts.AGENT_SYSTEM_PROMPT


# ── llamada escrita como texto ──────────────────────────────────────────


def _ofrecidas(*nombres):
    return [get_tool(n).schema() for n in nombres]


def test_rescata_la_notacion_de_los_ejemplos():
    calls = loop._salvage_tool_calls('[llama clima(city="Cali")]',
                                     _ofrecidas("clima", "noticias"))
    assert calls == [{"function": {"name": "clima", "arguments": {"city": "Cali"}}}]


def test_rescate_convierte_numeros_y_admite_varios_argumentos():
    calls = loop._salvage_tool_calls(
        "[llama controlar_volumen(accion='nivel', nivel=50)]",
        _ofrecidas("controlar_volumen"))
    assert calls[0]["function"]["arguments"] == {"accion": "nivel", "nivel": 50}
    sin_args = loop._salvage_tool_calls("[llama noticias()]", _ofrecidas("noticias"))
    assert sin_args[0]["function"] == {"name": "noticias", "arguments": {}}


def test_rescata_las_variantes_en_prosa_dentro_del_corchete():
    ofrecidas = _ofrecidas("organizar_ventanas", "noticias")
    calls = loop._salvage_tool_calls(
        '[Llamada a organizar_ventanas con accion="minimizar_todo"]', ofrecidas)
    assert calls[0]["function"] == {"name": "organizar_ventanas",
                                    "arguments": {"accion": "minimizar_todo"}}
    calls = loop._salvage_tool_calls("[Llamada a la herramienta: noticias]", ofrecidas)
    assert calls[0]["function"] == {"name": "noticias", "arguments": {}}


@pytest.mark.parametrize("texto", [
    '[llama borrar_todo(path="/")]',                       # no ofrecida
    "[no llamo a clima: el usuario lo prohibio]",          # la niega
    "[llama clima o noticias]",                            # ambigua: dos ofrecidas
    'No voy a hacerlo: [llama clima(city="Cali")]',        # no es la respuesta entera
    "Entendido, senor. No abrire Chrome.",
])
def test_no_rescata_lo_que_no_es_una_llamada_valida(texto):
    assert loop._salvage_tool_calls(texto, _ofrecidas("clima", "noticias")) == []


def test_run_agent_ejecuta_la_llamada_escrita_como_texto(tmp_path, monkeypatch):
    monkeypatch.setattr(decision_log, "LOG_PATH", tmp_path / "decisions.jsonl")
    monkeypatch.setattr(loop, "select_tools", lambda *a, **k: _ofrecidas("clima"))
    client = MagicMock()
    client.chat_with_tools.return_value = {
        "role": "assistant", "content": '[llama clima(city="Cali")]'}
    with patch.object(loop, "execute", return_value=("Clima en Cali: 30 grados", False)) as ej:
        r = loop.run_agent(client, "necesitare paraguas manana en Cali")
    ej.assert_called_once_with("clima", {"city": "Cali"})
    assert r.tools_used == ["clima"] and "30 grados" in r.text


# ── Claude cede el turno al chat ────────────────────────────────────────


@pytest.mark.parametrize("contenido", ["CHAT", "chat", " CHAT.\n"])
def test_chat_no_llega_al_usuario(tmp_path, monkeypatch, contenido):
    monkeypatch.setattr(decision_log, "LOG_PATH", tmp_path / "decisions.jsonl")
    monkeypatch.setattr(loop, "select_tools", lambda *a, **k: _ofrecidas("wikipedia"))
    client = MagicMock()
    client.chat_with_tools.return_value = {"role": "assistant", "content": contenido}
    r = loop.run_agent(client, "explicame que es un contenedor de software")
    assert r.text == "" and r.tools_used == [] and r.needs_clarification is False
    linea = json.loads((tmp_path / "decisions.jsonl").read_text(encoding="utf-8")
                       .splitlines()[-1])
    assert linea["resultado"] == "cede_al_chat" and linea["llm_calls"] == 1


def test_un_texto_que_solo_menciona_chat_sigue_siendo_respuesta(tmp_path, monkeypatch):
    monkeypatch.setattr(decision_log, "LOG_PATH", tmp_path / "decisions.jsonl")
    monkeypatch.setattr(loop, "select_tools", lambda *a, **k: _ofrecidas("wikipedia"))
    client = MagicMock()
    client.chat_with_tools.return_value = {
        "role": "assistant", "content": "¿Se refiere al chat de WhatsApp, senor?"}
    r = loop.run_agent(client, "abre el chat ese")
    assert r.needs_clarification is True and "WhatsApp" in r.text


# ── arnés de comparación ────────────────────────────────────────────────


def test_los_casos_apuntan_a_herramientas_que_existen():
    for entrada, esperado, args, categoria in cases_agente.todos():
        assert entrada and categoria in ("herramienta", "conversacion")
        if esperado is None:
            assert args == {}
            continue
        nombres = esperado.split("|")
        for nombre in nombres:
            assert get_tool(nombre) is not None, nombre
        # Cada argumento esperado existe en alguna de las herramientas aceptadas.
        propiedades = set()
        for nombre in nombres:
            propiedades |= set(get_tool(nombre).schema()["function"]["parameters"]
                               .get("properties", {}))
        assert set(args) <= propiedades, (entrada, args)


def test_args_correctos_ignora_tildes_y_mayusculas():
    assert comparar.args_correctos({"ciudad": "medellin"}, {"ciudad": "Medellín"}) is True
    assert comparar.args_correctos({"nivel": "50"}, {"nivel": 50}) is True
    assert comparar.args_correctos({"city": "cali"}, {"city": "Bogotá"}) is False
    assert comparar.args_correctos({"city": "cali"}, {}) is False
    assert comparar.args_correctos({}, {"city": "Cali"}) is None
    # Solo se comprueba el argumento que la herramienta elegida tiene.
    assert comparar.args_correctos({"song": "juanes", "query": "juanes"},
                                   {"song": "Juanes"}) is True


def test_resumir_cuenta_solo_lo_que_llego_al_modelo():
    def reg(capa, categoria, ok, ok_args=None, entrada=100, salida=10):
        return {"capa": capa, "categoria": categoria, "ok": ok, "ok_args": ok_args,
                "segundos": 2.0, "usd": 0.001,
                "tokens": {"input_tokens": entrada, "output_tokens": salida,
                           "cache_creation_input_tokens": 0,
                           "cache_read_input_tokens": 0}}
    r = comparar.resumir([
        reg("parser", "herramienta", True, True),
        reg("agente", "herramienta", True, True),
        reg("agente", "herramienta", True, False),
        reg("chat", "herramienta", False),
        reg("chat", "conversacion", True),
    ])
    assert r["casos"] == 5 and r["resueltos_por_parser"] == 1
    assert (r["herramienta_ok"], r["herramienta_total"]) == (2, 3)
    assert (r["args_ok"], r["args_total"]) == (1, 2)
    assert (r["conversacion_ok"], r["conversacion_total"]) == (1, 1)
    assert r["tokens_entrada_medio"] == 100 and r["tokens_salida_medio"] == 10
    assert r["usd_total"] == 0.004 and r["segundos_medio"] == 2.0


def test_medir_caso_registra_decision_tokens_y_costo():
    jarvis = MagicMock()
    jarvis.client.llamadas_turno = [
        {"proveedor": "claude", "input_tokens": 2000, "output_tokens": 40,
         "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0, "usd": 0.00022}]
    traza = MagicMock(capa="agente", tools=["clima"], args=[{"city": "Cali"}],
                      segundos=1.234, respuesta="Clima en Cali")
    with patch.object(comparar, "trace_message", return_value=traza):
        r = comparar.medir_caso(jarvis, "paraguas en Cali", "clima",
                                {"city": "cali"}, "herramienta")
    jarvis.client.iniciar_turno.assert_called_once()
    assert r["ok"] is True and r["ok_args"] is True
    assert r["tokens"]["input_tokens"] == 2000 and r["usd"] == 0.00022
    assert r["proveedores"] == ["claude"] and r["segundos"] == 1.23
