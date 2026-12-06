"""Cliente de Claude y cliente híbrido (Claude primero, Ollama de respaldo).

Ningún test sale a la red: el ClaudeClient se sustituye por dobles y el
OllamaClient base se parchea.
"""
from unittest.mock import MagicMock, patch

import pytest

from jarvis_local.ollama_client.claude import (
    ClaudeClient,
    ClaudeError,
    convertir_herramientas,
    convertir_mensajes,
    respuesta_a_ollama,
)
from jarvis_local.ollama_client.client import OllamaClient
from jarvis_local.ollama_client.hybrid import HybridClient

# ── conversión de formatos ──────────────────────────────────────────────


def test_system_va_aparte_y_primer_mensaje_es_user():
    sistema, msgs = convertir_mensajes([
        {"role": "system", "content": "Eres JARVIS"},
        {"role": "assistant", "content": "hola"},
        {"role": "user", "content": "clima en Bogotá"},
    ])
    assert sistema == "Eres JARVIS"
    assert msgs[0]["role"] == "user"
    assert [m["role"] for m in msgs] == ["user", "assistant", "user"]


def test_tool_calls_se_emparejan_con_su_resultado():
    sistema, msgs = convertir_mensajes([
        {"role": "system", "content": "s"},
        {"role": "user", "content": "clima en Cali"},
        {"role": "assistant", "content": "",
         "tool_calls": [{"function": {"name": "weather",
                                      "arguments": {"city": "Cali"}}}]},
        {"role": "tool", "name": "weather", "content": "28 °C"},
    ])
    uso = msgs[1]["content"][0]
    assert uso == {"type": "tool_use", "id": uso["id"], "name": "weather",
                   "input": {"city": "Cali"}}
    resultado = msgs[2]["content"][0]
    assert msgs[2]["role"] == "user"
    assert resultado["type"] == "tool_result"
    assert resultado["tool_use_id"] == uso["id"]
    assert resultado["content"] == "28 °C"


def test_argumentos_en_texto_json_se_parsean():
    _, msgs = convertir_mensajes([
        {"role": "user", "content": "x"},
        {"role": "assistant", "content": "",
         "tool_calls": [{"function": {"name": "a", "arguments": '{"q": 1}'}}]},
        {"role": "tool", "name": "a", "content": "ok"},
    ])
    assert msgs[1]["content"][0]["input"] == {"q": 1}


def test_llamada_sin_resultado_se_cierra_como_no_ejecutada():
    """El bucle corta tras corregir la 1.ª de dos llamadas: la 2.ª no tiene
    resultado y Anthropic rechazaría la petición si no se cierra."""
    _, msgs = convertir_mensajes([
        {"role": "user", "content": "x"},
        {"role": "assistant", "content": "",
         "tool_calls": [{"function": {"name": "a", "arguments": {}}},
                        {"function": {"name": "b", "arguments": {}}}]},
        {"role": "tool", "name": "a", "content": "falta el argumento"},
    ])
    resultados = msgs[2]["content"]
    assert [r["type"] for r in resultados] == ["tool_result", "tool_result"]
    assert resultados[1]["content"] == "(no ejecutada)"
    ids_uso = {b["id"] for b in msgs[1]["content"]}
    assert {r["tool_use_id"] for r in resultados} == ids_uso


def test_mensajes_consecutivos_del_mismo_rol_se_fusionan():
    _, msgs = convertir_mensajes([
        {"role": "user", "content": "uno"},
        {"role": "user", "content": "dos"},
    ])
    assert len(msgs) == 1 and len(msgs[0]["content"]) == 2


def test_herramientas_ollama_a_anthropic():
    tools = [{"type": "function", "function": {
        "name": "weather", "description": "clima",
        "parameters": {"type": "object", "properties": {"city": {"type": "string"}},
                       "required": ["city"]}}}]
    out = convertir_herramientas(tools)
    assert out == [{"name": "weather", "description": "clima",
                    "input_schema": tools[0]["function"]["parameters"]}]


def test_respuesta_con_tool_use_vuelve_en_formato_ollama():
    msg = respuesta_a_ollama({"content": [
        {"type": "text", "text": "Consulto. "},
        {"type": "tool_use", "id": "t1", "name": "weather", "input": {"city": "Cali"}},
    ]})
    assert msg == {"role": "assistant", "content": "Consulto.",
                   "tool_calls": [{"function": {"name": "weather",
                                                "arguments": {"city": "Cali"}}}]}


def test_respuesta_solo_texto_no_trae_tool_calls():
    msg = respuesta_a_ollama({"content": [{"type": "text", "text": "Hola"}]})
    assert msg == {"role": "assistant", "content": "Hola"}


@pytest.mark.parametrize("status,texto,esperado", [
    (401, "invalid x-api-key", True),
    (403, "forbidden", True),
    (400, "Your credit balance is too low", True),
    (400, "messages: roles must alternate", False),
    (529, "overloaded", False),
    (0, "sin red", False),
])
def test_clasificacion_de_errores(status, texto, esperado):
    assert ClaudeError(texto, status=status).sin_credito_o_key is esperado


def test_payload_con_herramientas_y_cache_del_system():
    c = ClaudeClient("sk-ant-test", {"model": "claude-haiku-5-5"})
    p = c._payload([{"role": "system", "content": "S"},
                    {"role": "user", "content": "u"}],
                   "claude-haiku-5-5", 100,
                   tools=[{"function": {"name": "a", "description": "d"}}])
    assert p["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert p["tools"][0]["name"] == "a"
    assert "stream" not in p


def test_el_chat_cachea_el_system_y_el_agente_no():
    """El prefijo del agente (herramientas + system) cambia con cada frase:
    cachearlo solo paga la escritura (+25 %) sin leerla nunca."""
    c = ClaudeClient("sk-ant-test", {"model": "claude-haiku-5-5"})
    resp = MagicMock(status_code=200)
    resp.json.return_value = {"content": [{"type": "text", "text": "ok"}],
                              "stop_reason": "end_turn"}
    mensajes = [{"role": "system", "content": "S"}, {"role": "user", "content": "u"}]
    with patch.object(c._session, "post", return_value=resp) as post:
        c.chat(mensajes)
        c.chat_with_tools(mensajes, [{"function": {"name": "a"}}])
    chat, agente = (llamada.kwargs["json"]["system"][0] for llamada in post.call_args_list)
    assert chat["cache_control"] == {"type": "ephemeral"}
    assert "cache_control" not in agente


def _payload_minimo(modelo):
    c = ClaudeClient("sk-ant-test", {"model": modelo})
    return c._payload([{"role": "user", "content": "u"}], modelo, 100)


@pytest.mark.parametrize("modelo", ["claude-haiku-5-5", "claude-sonnet-5-5"])
def test_payload_no_envia_parametros_de_muestreo(modelo):
    """Claude 5 responde 400 a temperature/top_p/top_k no predeterminados."""
    p = _payload_minimo(modelo)
    assert not {"temperature", "top_p", "top_k"} & set(p)


def test_payload_apaga_el_pensamiento_solo_en_haiku():
    """Haiku acepta thinking disabled; Sonnet/Opus lo rechazan con 400."""
    assert _payload_minimo("claude-haiku-5-5")["thinking"] == {"type": "disabled"}
    assert "thinking" not in _payload_minimo("claude-sonnet-5-5")
    assert "thinking" not in _payload_minimo("claude-opus-5-5")


def test_chat_y_agente_mandan_payload_sin_temperature():
    """Lo que realmente sale por HTTP en chat() y chat_with_tools()."""
    c = ClaudeClient("sk-ant-test", {"model": "claude-haiku-5-5"})
    resp = MagicMock(status_code=200)
    resp.json.return_value = {"content": [{"type": "text", "text": "ok"}],
                              "stop_reason": "end_turn"}
    with patch.object(c._session, "post", return_value=resp) as post:
        assert c.chat([{"role": "user", "content": "u"}]) == "ok"
        c.chat_with_tools([{"role": "user", "content": "u"}],
                          [{"function": {"name": "a"}}])
    assert post.call_count == 2
    for llamada in post.call_args_list:
        enviado = llamada.kwargs["json"]
        assert "temperature" not in enviado
        assert enviado["thinking"] == {"type": "disabled"}


def test_bloques_thinking_se_ignoran_al_leer_la_respuesta():
    msg = respuesta_a_ollama({"content": [
        {"type": "thinking", "thinking": "", "signature": "abc"},
        {"type": "text", "text": "Hola"}]})
    assert msg == {"role": "assistant", "content": "Hola"}


def test_refusal_es_error_y_no_respuesta_vacia():
    with pytest.raises(ClaudeError) as exc:
        respuesta_a_ollama({"content": [], "stop_reason": "refusal"})
    assert exc.value.es_rechazo
    assert not exc.value.sin_credito_o_key


def test_refusal_en_stream_es_error():
    c = ClaudeClient("sk-ant-test", {"model": "claude-haiku-5-5"})
    resp = MagicMock(status_code=200)
    resp.iter_lines.return_value = [
        'data: {"type": "message_delta", "delta": {"stop_reason": "refusal"}}',
    ]
    with patch.object(c._session, "post", return_value=resp), \
         pytest.raises(ClaudeError) as exc:
        list(c.chat([{"role": "user", "content": "u"}], stream=True))
    assert exc.value.es_rechazo
    resp.close.assert_called_once()


def test_interruptor_no_claude(monkeypatch):
    """El conftest pone JARVIS_NO_CLAUDE=1: aunque hubiera key, no hay cliente."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-de-verdad-no")
    assert ClaudeClient.desde_config() is None


# ── cliente híbrido ─────────────────────────────────────────────────────


def _hibrido(claude):
    return HybridClient(claude=claude, usar_config=False)


def test_sin_claude_todo_va_a_ollama():
    h = HybridClient(usar_config=False)
    with patch.object(OllamaClient, "chat_with_tools",
                      return_value={"role": "assistant", "content": "local"}) as base:
        assert h.chat_with_tools([], [])["content"] == "local"
    base.assert_called_once()
    assert h.ultimo_proveedor == "ollama"


def test_agente_va_a_claude_cuando_esta_disponible():
    claude = MagicMock()
    claude.chat_with_tools.return_value = {"role": "assistant", "content": "nube"}
    h = _hibrido(claude)
    with patch.object(OllamaClient, "chat_with_tools") as base:
        assert h.chat_with_tools([{"role": "user", "content": "x"}], [])["content"] == "nube"
    base.assert_not_called()
    assert h.ultimo_proveedor == "claude"


def test_fallo_de_claude_responde_ollama_y_pausa():
    claude = MagicMock()
    claude.chat_with_tools.side_effect = ClaudeError("sin red")
    h = _hibrido(claude)
    with patch.object(OllamaClient, "chat_with_tools",
                      return_value={"role": "assistant", "content": "local"}):
        assert h.chat_with_tools([], [])["content"] == "local"
        assert not h.claude_disponible()
        h.chat_with_tools([], [])
    # En pausa: la segunda petición ya no intenta Claude.
    assert claude.chat_with_tools.call_count == 1


def test_error_400_de_formato_no_pausa_claude():
    claude = MagicMock()
    claude.chat_with_tools.side_effect = ClaudeError("roles", status=400)
    h = _hibrido(claude)
    with patch.object(OllamaClient, "chat_with_tools", return_value={}):
        h.chat_with_tools([], [])
    assert h.claude_disponible()


def test_refusal_responde_ollama_sin_pausar_claude():
    claude = MagicMock()
    claude.chat_with_tools.side_effect = ClaudeError("refusal", tipo="refusal")
    claude.chat.side_effect = ClaudeError("refusal", tipo="refusal")
    h = _hibrido(claude)
    with patch.object(OllamaClient, "chat_with_tools",
                      return_value={"role": "assistant", "content": "local"}), \
         patch.object(OllamaClient, "chat", return_value="local"):
        assert h.chat_with_tools([], [])["content"] == "local"
        assert h.chat([{"role": "user", "content": "x"}]) == "local"
    assert h.ultimo_proveedor == "ollama"
    assert h.claude_disponible()


def test_modelo_explicito_va_directo_a_ollama():
    """El router_fallback de loop.py pide un modelo de Ollama por nombre."""
    claude = MagicMock()
    h = _hibrido(claude)
    with patch.object(OllamaClient, "chat_with_tools", return_value={}) as base:
        h.chat_with_tools([], [], model="qwen2.5:3b")
    claude.chat_with_tools.assert_not_called()
    assert base.call_args.kwargs["model"] == "qwen2.5:3b"


def test_chat_desactivado_en_config_usa_ollama():
    claude = MagicMock()
    h = _hibrido(claude)
    h.claude_chat = False
    with patch.object(OllamaClient, "chat", return_value="local") as base:
        assert h.chat([{"role": "user", "content": "hola"}]) == "local"
    base.assert_called_once()
    claude.chat.assert_not_called()


def test_stream_de_claude():
    claude = MagicMock()
    claude.chat.return_value = iter(["Hola, ", "señor"])
    h = _hibrido(claude)
    assert "".join(h.chat([{"role": "user", "content": "hola"}], stream=True)) == "Hola, señor"
    assert h.ultimo_proveedor == "claude"


def test_stream_falla_antes_del_primer_token_sigue_con_ollama():
    def _falla():
        raise ClaudeError("sin red")
        yield  # pragma: no cover  (generador)

    claude = MagicMock()
    claude.chat.return_value = _falla()
    h = _hibrido(claude)
    with patch.object(OllamaClient, "chat", return_value=iter(["lo", "cal"])):
        salida = "".join(h.chat([{"role": "user", "content": "x"}], stream=True))
    # el respaldo avisa una vez de que se razona con el modelo local
    assert salida.endswith("local") and "modelo local" in salida
    assert h.ultimo_proveedor == "ollama"


def test_stream_falla_a_mitad_no_repite_con_ollama():
    def _corta():
        yield "Hola "
        raise ClaudeError("se cortó")

    claude = MagicMock()
    claude.chat.return_value = _corta()
    h = _hibrido(claude)
    with patch.object(OllamaClient, "chat") as base:
        assert "".join(h.chat([{"role": "user", "content": "x"}], stream=True)) == "Hola "
    base.assert_not_called()


def test_con_claude_listo_no_exige_ollama_para_arrancar():
    h = _hibrido(MagicMock())
    with patch.object(OllamaClient, "is_running", return_value=False), \
         patch.object(OllamaClient, "model_exists", return_value=False):
        assert h.is_running() is True
        assert h.model_exists("llama3.2:3b") is True


def test_estado_legible():
    claude = MagicMock()
    claude.model = "claude-haiku-5-5"
    assert "Claude claude-haiku-5-5" in _hibrido(claude).estado()
    assert "Ollama local" in HybridClient(usar_config=False).estado()


# ── el agente usa más herramientas candidatas con Claude ────────────────


def test_agente_pide_mas_herramientas_con_claude(monkeypatch):
    from jarvis_local.agent import loop

    pedidos = {}

    def _select(consulta, top_k=loop.select_tools.__defaults__[0], **kw):
        pedidos["top_k"] = top_k
        return []

    monkeypatch.setattr(loop, "select_tools", _select)
    claude = MagicMock()
    claude.chat_with_tools.return_value = {"role": "assistant", "content": "Listo, señor."}
    h = _hibrido(claude)
    h.agent_top_k = 8
    loop.run_agent(h, "cuéntame algo interesante sobre los volcanes", history=None)
    assert pedidos["top_k"] == 8
