"""Fase 2 — medición y presupuesto del gasto de Claude.

Ningún test sale a la red: las respuestas HTTP son dobles y el contador
escribe en un directorio temporal, con el reloj y el presupuesto inyectados.
"""
import json
from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest

from jarvis_local import observability
from jarvis_local.agent import decision_log
from jarvis_local.ollama_client import claude_usage
from jarvis_local.ollama_client.claude import ClaudeClient, ClaudeError
from jarvis_local.ollama_client.client import OllamaClient
from jarvis_local.ollama_client.hybrid import HybridClient

USO = {"input_tokens": 1000, "output_tokens": 200,
       "cache_creation_input_tokens": 400, "cache_read_input_tokens": 600}
# 1000*0.10 + 200*0.50 + 400*0.125 + 600*0.01 = 256 USD por millón de turnos
COSTO_USO = 0.000256


class _Reloj:
    def __init__(self, ahora: datetime):
        self.ahora = ahora

    def __call__(self) -> datetime:
        return self.ahora


@pytest.fixture
def gasto(tmp_path, monkeypatch):
    """Contador aislado: archivo temporal, reloj fijo y presupuesto propio."""
    cfg = {"presupuesto_diario_usd": 2.0, "presupuesto_mensual_usd": 55}
    reloj = _Reloj(datetime(2026, 11, 29, 10, 0))
    monkeypatch.setattr(claude_usage, "_ruta", lambda: tmp_path / "claude_usage.json")
    monkeypatch.setattr(claude_usage, "_cfg", lambda: cfg)
    monkeypatch.setattr(claude_usage, "_ahora", reloj)
    return type("Gasto", (), {"cfg": cfg, "reloj": reloj,
                              "ruta": tmp_path / "claude_usage.json"})


def _cliente():
    return ClaudeClient("sk-ant-test", {"model": "claude-haiku-5-5"})


def _respuesta(usage=USO, texto="ok", **extra):
    resp = MagicMock(status_code=200)
    resp.json.return_value = {"content": [{"type": "text", "text": texto}],
                              "stop_reason": "end_turn", "usage": usage, **extra}
    return resp


def _sse(*eventos):
    resp = MagicMock(status_code=200)
    resp.iter_lines.return_value = [f"data: {json.dumps(e)}" for e in eventos]
    return resp


# ── costo ───────────────────────────────────────────────────────────────


def test_costo_con_los_precios_oficiales_de_haiku(gasto):
    assert claude_usage.costo_usd(USO) == pytest.approx(COSTO_USO)


def test_costo_usa_los_precios_de_config(gasto):
    gasto.cfg["precios_usd_por_mtok"] = {"entrada": 1.0, "salida": 5.0,
                                         "cache_escritura": 1.25,
                                         "cache_lectura": 0.1}
    assert claude_usage.costo_usd(USO) == pytest.approx(COSTO_USO * 10)


def test_prompt_de_mas_de_100k_tokens_paga_la_tarifa_larga(gasto):
    corto = claude_usage.costo_usd({"input_tokens": 100_000, "output_tokens": 10})
    largo = claude_usage.costo_usd({"input_tokens": 100_001, "output_tokens": 10})
    assert largo == pytest.approx(corto * 5, rel=1e-4)


def test_usage_incompleto_o_basura_no_rompe(gasto):
    assert claude_usage.costo_usd(None) == 0
    assert claude_usage.costo_usd({"input_tokens": "x", "output_tokens": None}) == 0
    assert claude_usage.registrar(None) == 0
    assert not gasto.ruta.exists()


# ── contador persistente ────────────────────────────────────────────────


def test_registrar_acumula_por_dia_y_por_mes(gasto):
    claude_usage.registrar(USO, "claude-haiku-5-5")
    claude_usage.registrar(USO, "claude-haiku-5-5")
    datos = json.loads(gasto.ruta.read_text(encoding="utf-8"))
    dia, mes = datos["dias"]["2026-11-29"], datos["meses"]["2026-11"]
    assert dia["llamadas"] == mes["llamadas"] == 2
    assert dia["input_tokens"] == 2000 and dia["cache_read_input_tokens"] == 1200
    assert dia["usd"] == pytest.approx(2 * COSTO_USO)
    assert mes["modelo"] == "claude-haiku-5-5"


def test_el_dia_siguiente_empieza_en_cero_y_el_mes_sigue(gasto):
    claude_usage.registrar(USO)
    gasto.reloj.ahora = datetime(2026, 11, 30, 0, 1)
    g = claude_usage.gasto()
    assert g["hoy"] == 0
    assert g["mes"] == pytest.approx(COSTO_USO)
    gasto.reloj.ahora = datetime(2026, 12, 1, 0, 1)
    assert claude_usage.gasto()["mes"] == 0


def test_archivo_corrupto_no_tumba_nada(gasto):
    gasto.ruta.write_text("{esto no es json", encoding="utf-8")
    assert claude_usage.gasto()["hoy"] == 0
    assert claude_usage.registrar(USO) == pytest.approx(COSTO_USO)
    assert claude_usage.gasto()["hoy"] == pytest.approx(COSTO_USO)


def test_solo_se_conservan_los_ultimos_dias(gasto):
    for dia in range(1, 29):
        for mes in (7, 8, 9):
            gasto.reloj.ahora = datetime(2026, mes, dia)
            claude_usage.registrar(USO)
    datos = json.loads(gasto.ruta.read_text(encoding="utf-8"))
    assert len(datos["dias"]) == claude_usage._DIAS_A_CONSERVAR
    assert "2026-09-28" in datos["dias"] and "2026-07-01" not in datos["dias"]


def test_resumen_muestra_gastado_y_lo_que_queda(gasto):
    gasto.cfg["presupuesto_diario_usd"] = 2.0
    claude_usage.registrar({"output_tokens": 1_000_000})   # USD 0.50
    texto = claude_usage.resumen()
    assert "hoy USD 0.5000 de 2.00 (queda 1.50)" in texto
    assert "mes USD 0.5000 de 55.00 (queda 54.50)" in texto


def test_presupuesto_cero_es_sin_limite(gasto):
    gasto.cfg.update(presupuesto_diario_usd=0, presupuesto_mensual_usd=0)
    claude_usage.registrar({"output_tokens": 500_000_000})
    assert claude_usage.excedido() == ""
    assert "sin límite" in claude_usage.resumen()


# ── presupuesto ─────────────────────────────────────────────────────────


def test_presupuesto_diario_se_agota_y_vuelve_al_dia_siguiente(gasto):
    gasto.cfg["presupuesto_diario_usd"] = 0.0005
    claude_usage.registrar(USO)
    assert claude_usage.excedido() == ""
    claude_usage.registrar(USO)
    assert claude_usage.excedido() == "diario"
    gasto.reloj.ahora = datetime(2026, 11, 30, 0, 0)
    assert claude_usage.excedido() == ""


def test_presupuesto_mensual_manda_sobre_el_diario(gasto):
    gasto.cfg.update(presupuesto_diario_usd=0.0001, presupuesto_mensual_usd=0.0002)
    claude_usage.registrar(USO)
    assert claude_usage.excedido() == "mensual"
    gasto.reloj.ahora = datetime(2026, 11, 30)       # otro día, mismo mes
    assert claude_usage.excedido() == "mensual"
    gasto.reloj.ahora = datetime(2026, 12, 1)
    assert claude_usage.excedido() == ""


def test_el_aviso_se_da_una_sola_vez_por_periodo(gasto):
    gasto.cfg["presupuesto_diario_usd"] = 0.0001
    assert claude_usage.tomar_aviso() == ""          # aún no se agotó
    claude_usage.registrar(USO)
    aviso = claude_usage.tomar_aviso()
    assert "presupuesto diario" in aviso and "hasta mañana" in aviso
    assert claude_usage.tomar_aviso() == ""          # ni en otro proceso: está en disco
    gasto.reloj.ahora = datetime(2026, 11, 30)
    claude_usage.registrar(USO)
    assert "presupuesto diario" in claude_usage.tomar_aviso()


# ── captura de usage en el cliente ──────────────────────────────────────


def test_chat_y_agente_contabilizan_el_usage(gasto):
    c = _cliente()
    with patch.object(c._session, "post", return_value=_respuesta()):
        c.chat([{"role": "user", "content": "u"}])
        assert c.ultimo_uso["input_tokens"] == 1000
        assert c.ultimo_uso["cache_read_input_tokens"] == 600
        assert c.ultimo_uso["usd"] == pytest.approx(COSTO_USO)
        assert c.ultimo_uso["proveedor"] == "claude"
        assert c.ultimo_uso["modelo"] == "claude-haiku-5-5"
        assert c.ultimo_uso["secs"] >= 0
        c.chat_with_tools([{"role": "user", "content": "u"}],
                          [{"function": {"name": "a"}}])
    g = claude_usage.gasto()
    assert g["llamadas_hoy"] == 2
    assert g["hoy"] == pytest.approx(2 * COSTO_USO)


def test_el_stream_junta_el_usage_de_message_start_y_message_delta(gasto):
    c = _cliente()
    resp = _sse(
        {"type": "message_start", "message": {"usage": {
            "input_tokens": 1000, "output_tokens": 1,
            "cache_creation_input_tokens": 400, "cache_read_input_tokens": 600}}},
        {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Hola"}},
        {"type": "message_delta", "delta": {"stop_reason": "end_turn"},
         "usage": {"output_tokens": 200}},
        {"type": "message_stop"})
    with patch.object(c._session, "post", return_value=resp):
        assert "".join(c.chat([{"role": "user", "content": "u"}], stream=True)) == "Hola"
    assert c.ultimo_uso["output_tokens"] == 200
    assert c.ultimo_uso["cache_creation_input_tokens"] == 400
    assert claude_usage.gasto()["hoy"] == pytest.approx(COSTO_USO)


def test_un_refusal_tambien_se_cobra_y_se_contabiliza(gasto):
    c = _cliente()
    resp = _respuesta()
    resp.json.return_value["stop_reason"] = "refusal"
    with patch.object(c._session, "post", return_value=resp), pytest.raises(ClaudeError):
        c.chat([{"role": "user", "content": "u"}])
    assert claude_usage.gasto()["llamadas_hoy"] == 1


def test_respuesta_sin_usage_no_registra_ni_deja_uso_viejo(gasto):
    c = _cliente()
    with patch.object(c._session, "post", return_value=_respuesta()):
        c.chat([{"role": "user", "content": "u"}])
    with patch.object(c._session, "post", return_value=_respuesta(usage=None)):
        c.chat([{"role": "user", "content": "u"}])
    assert c.ultimo_uso is None
    assert claude_usage.gasto()["llamadas_hoy"] == 1


# ── cliente híbrido: pausa por presupuesto, aviso y medición ────────────


def _hibrido(claude):
    return HybridClient(claude=claude, usar_config=False)


def test_presupuesto_agotado_pausa_claude_y_responde_ollama(gasto):
    gasto.cfg["presupuesto_diario_usd"] = 0.0001
    claude = MagicMock()
    h = _hibrido(claude)
    assert h.claude_disponible()
    claude_usage.registrar(USO)
    assert not h.claude_disponible()
    with patch.object(OllamaClient, "chat_with_tools",
                      return_value={"role": "assistant", "content": "local"}):
        assert h.chat_with_tools([], [])["content"] == "local"
    claude.chat_with_tools.assert_not_called()
    assert "presupuesto diario agotado, vuelve mañana" in h.estado()
    # Al día siguiente vuelve solo, sin reiniciar.
    gasto.reloj.ahora = datetime(2026, 11, 30, 8, 0)
    assert h.claude_disponible()
    assert "Cerebro: Claude" in h.estado()


def test_el_stream_avisa_una_sola_vez_al_agotarse_el_presupuesto(gasto):
    gasto.cfg["presupuesto_diario_usd"] = 0.0001
    claude_usage.registrar(USO)
    h = _hibrido(MagicMock())
    mensajes = [{"role": "user", "content": "hola"}]
    with patch.object(OllamaClient, "chat", side_effect=lambda *a, **k: iter(["local"])):
        primero = "".join(h.chat(mensajes, stream=True))
        segundo = "".join(h.chat(mensajes, stream=True))
    assert primero.startswith("Aviso, señor: se alcanzó el presupuesto diario")
    assert primero.endswith("local")
    assert segundo == "local"


def test_sin_claude_configurado_no_hay_aviso(gasto):
    gasto.cfg["presupuesto_diario_usd"] = 0.0001
    claude_usage.registrar(USO)
    assert HybridClient(usar_config=False).tomar_aviso() == ""


def test_estado_muestra_el_gasto(gasto):
    claude = MagicMock()
    claude.model = "claude-haiku-5-5"
    claude_usage.registrar(USO)
    estado = _hibrido(claude).estado()
    assert "Cerebro: Claude claude-haiku-5-5" in estado
    assert "Gasto Claude: hoy USD 0.0003 de 2.00 (queda 2.00)" in estado
    assert "mes USD 0.0003 de 55.00" in estado


def test_el_hibrido_anota_cada_llamada_del_turno(gasto):
    c = _cliente()
    h = _hibrido(c)
    with patch.object(c._session, "post", return_value=_respuesta()), \
         patch.object(OllamaClient, "chat", return_value="local"):
        h.chat_with_tools([{"role": "user", "content": "u"}],
                          [{"function": {"name": "a"}}])
        h.chat([{"role": "user", "content": "u"}], model="llama3.2:3b")
    nube, local = h.llamadas_turno
    assert nube["proveedor"] == "claude" and nube["modelo"] == "claude-haiku-5-5"
    assert nube["output_tokens"] == 200 and nube["usd"] == pytest.approx(COSTO_USO)
    assert local == {"proveedor": "ollama", "modelo": "llama3.2:3b",
                     "secs": local["secs"]}
    assert h.ultima_llamada is local
    h.iniciar_turno()
    assert h.llamadas_turno == []


def test_doble_de_claude_sin_usage_no_ensucia_la_medicion(gasto):
    """Un MagicMock como Claude devuelve atributos MagicMock: no deben
    colarse en los logs (no son serializables)."""
    claude = MagicMock()
    claude.chat_with_tools.return_value = {"role": "assistant", "content": "x"}
    h = _hibrido(claude)
    h.chat_with_tools([], [])
    json.dumps(h.llamadas_turno)


# ── logs ────────────────────────────────────────────────────────────────


def test_decisions_jsonl_registra_proveedor_modelo_tokens_y_segundos(tmp_path, monkeypatch):
    monkeypatch.setattr(decision_log, "LOG_PATH", tmp_path / "decisions.jsonl")
    decision_log.log_decision(
        "clima en Cali", 0.8, ["weather"], ["28 C"], "ok",
        llm_calls=1, llm_secs=1.234,
        llm={"proveedor": "claude", "modelo": "claude-haiku-5-5",
             "input_tokens": 1000, "output_tokens": 200, "usd": COSTO_USO})
    decision_log.log_decision("hola", 0.0, [], [], "conversacion_directa")
    con, sin = [json.loads(linea) for linea in
                (tmp_path / "decisions.jsonl").read_text(encoding="utf-8").splitlines()]
    assert con["proveedor"] == "claude" and con["modelo"] == "claude-haiku-5-5"
    assert con["input_tokens"] == 1000 and con["output_tokens"] == 200
    assert con["llm_secs"] == 1.23 and con["usd"] == COSTO_USO
    assert "proveedor" not in sin


def test_trace_jsonl_registra_las_llamadas_al_modelo(tmp_path, monkeypatch):
    monkeypatch.setattr(observability, "TRACE_PATH", tmp_path / "trace.jsonl")
    ini = datetime(2026, 11, 29, 10, 0)
    llamada = {"proveedor": "claude", "modelo": "claude-haiku-5-5",
               "input_tokens": 1000, "output_tokens": 200, "usd": COSTO_USO,
               "secs": 1.2}
    observability.record(request_id="r1", entrada="hola", capas=[],
                         capa_resuelta="llm_directo", resultado="x",
                         elapsed_ms=1200, ts_inicio=ini, ts_fin=ini, llm=[llamada])
    observability.record(request_id="r2", entrada="hora", capas=[],
                         capa_resuelta="rapida", resultado="x",
                         elapsed_ms=5, ts_inicio=ini, ts_fin=ini)
    con, sin = [json.loads(linea) for linea in
                (tmp_path / "trace.jsonl").read_text(encoding="utf-8").splitlines()]
    assert con["llm"] == [llamada]
    assert "llm" not in sin


def test_el_agente_suma_el_uso_de_sus_llamadas():
    from jarvis_local.agent.loop import _sumar_uso

    cliente = MagicMock()
    acumulado: dict = {}
    _sumar_uso(acumulado, cliente)            # MagicMock sin medición: nada
    assert acumulado == {}
    cliente.ultima_llamada = {"proveedor": "claude", "modelo": "m",
                              "input_tokens": 10, "output_tokens": 2,
                              "usd": 0.001, "secs": 1.0}
    _sumar_uso(acumulado, cliente)
    _sumar_uso(acumulado, cliente)
    assert acumulado == {"proveedor": "claude", "modelo": "m",
                         "input_tokens": 20, "output_tokens": 4, "usd": 0.002}
    cliente.ultima_llamada = {"proveedor": "ollama", "modelo": "llama3.2:3b",
                              "secs": 9.0}
    _sumar_uso(acumulado, cliente)
    assert acumulado["proveedor"] == "ollama" and acumulado["input_tokens"] == 20


# ── doctor ──────────────────────────────────────────────────────────────


def _doctor_con_claude(monkeypatch, gasto):
    from jarvis_local import doctor

    cliente = MagicMock()
    cliente.ping.return_value = (True, "responde")
    monkeypatch.setattr("jarvis_local.config.get_config",
                        lambda: {"claude": {"enabled": True}})
    monkeypatch.setattr(ClaudeClient, "desde_config", classmethod(lambda cls: cliente))
    return doctor, cliente


def test_doctor_muestra_el_gasto_de_claude(gasto, monkeypatch):
    doctor, cliente = _doctor_con_claude(monkeypatch, gasto)
    claude_usage.registrar(USO)
    (ok_api, api), (ok_gasto, linea) = doctor._check_claude()
    assert ok_api and ok_gasto
    assert "Claude (API)" in api and "responde" in api
    assert "Claude (gasto)" in linea
    assert "hoy USD 0.0003 de 2.00" in linea and "mes USD 0.0003 de 55.00" in linea
    cliente.ping.assert_called_once()


def test_doctor_no_gasta_la_peticion_de_prueba_sin_presupuesto(gasto, monkeypatch):
    doctor, cliente = _doctor_con_claude(monkeypatch, gasto)
    gasto.cfg["presupuesto_diario_usd"] = 0.0001
    claude_usage.registrar(USO)
    (_, api), _ = doctor._check_claude()
    assert "presupuesto diario agotado" in api
    cliente.ping.assert_not_called()


def test_run_agent_deja_el_uso_en_decisions_jsonl(tmp_path, monkeypatch):
    """De punta a punta: el turno del agente registra quién respondió,
    con qué modelo, cuántos tokens y cuánto costó — con herramienta o sin ella."""
    from jarvis_local.agent.loop import run_agent

    monkeypatch.setattr(decision_log, "LOG_PATH", tmp_path / "decisions.jsonl")
    medicion = {"proveedor": "claude", "modelo": "claude-haiku-5-5",
                "input_tokens": 400, "output_tokens": 40,
                "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0,
                "usd": 0.00006, "secs": 0.8}
    con_herramienta = MagicMock()
    con_herramienta.ultima_llamada = medicion
    con_herramienta.chat_with_tools.return_value = {
        "role": "assistant", "content": "",
        "tool_calls": [{"function": {"name": "contar_chiste", "arguments": {}}}]}
    assert run_agent(con_herramienta, "cuentame algo gracioso").tools_used == ["contar_chiste"]

    en_texto = MagicMock()
    en_texto.ultima_llamada = medicion
    en_texto.chat_with_tools.return_value = {"role": "assistant",
                                             "content": "No puedo hacer eso, senor."}
    run_agent(en_texto, "cuentame algo gracioso pero en klingon")

    lineas = [json.loads(linea) for linea in
              (tmp_path / "decisions.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [linea["resultado"] for linea in lineas] == ["ok", "respuesta_en_texto"]
    for linea in lineas:
        assert linea["proveedor"] == "claude"
        assert linea["modelo"] == "claude-haiku-5-5"
        assert linea["input_tokens"] == 400 and linea["output_tokens"] == 40
        assert linea["usd"] == 0.00006
        assert linea["llm_calls"] == 1 and linea["llm_secs"] >= 0
        assert "secs" not in linea
