"""Regeneración 2: precisión del parser/capa rápida y reparto Haiku/Sonnet.

Todo offline: sin red, sin Ollama, sin índice real de apps.
"""
from unittest.mock import MagicMock, patch

import pytest

from jarvis_local.fast_response import fast_respond
from jarvis_local.intent.parser import corregir_oido, parse_intent
from jarvis_local.ollama_client import claude_usage
from jarvis_local.ollama_client.claude import ClaudeClient
from jarvis_local.ollama_client.client import OllamaClient
from jarvis_local.ollama_client.hybrid import HybridClient, necesita_razonar

# ── capa rápida: solo preguntas puras ───────────────────────────────────


@pytest.mark.parametrize("frase", [
    "qué hora es en tokio",
    "revisa el disco y dime qué hora es",
])
def test_fast_no_contesta_preguntas_con_mas_contenido(frase):
    assert fast_respond(frase) is None


@pytest.mark.parametrize("frase", ["qué hora es", "oye jarvis, qué hora es"])
def test_fast_sigue_contestando_la_hora_pura(frase):
    assert fast_respond(frase)


def test_atajo_literal_quita_los_dos_puntos():
    from jarvis_local.jarvis import _exact_response
    assert _exact_response("responde solo: listo") == "listo"


# ── parser ──────────────────────────────────────────────────────────────


def _intent(texto):
    return parse_intent(texto)


def test_alarma_guarda_hora_sin_meter_la_palabra_en_el_texto():
    r = _intent("ponga alarma a las 10:05 am")
    assert r.kind.startswith("tool")
    assert r.arguments.get("at") == "10:05"
    assert r.arguments.get("text") == "alarma"


def test_abre_el_volumen_es_ambiguo():
    assert _intent("abre el volumen").kind == "ambiguous"


@pytest.mark.parametrize("frase", [
    "compara python y go para un servicio web",
    "usa go para un servicio web",
    "explicame que es un servicio de linux",
])
def test_servicios_sin_falsos_positivos(frase):
    r = _intent(frase)
    assert not (r.kind.startswith("tool") and (r.tool or "").startswith("service"))


def test_empleo_no_toma_el_portal_como_ciudad():
    r = _intent("busca trabajo en conputrabajo")
    assert r.kind == "ambiguous"     # falta el cargo; el portal no es ciudad


@pytest.mark.parametrize("frase", ["no abras chrome", "jarvis no me cierres spotify"])
def test_prohibicion_no_ejecuta(frase):
    assert _intent(frase).kind == "chat"


def test_prohibicion_con_alternativa_si_actua():
    assert _intent("no abras chrome, mejor abre firefox").kind != "chat"


@pytest.mark.parametrize("entrada,salida", [
    ("sierra word", "cierra word"),
    ("sierralo", "cierralo"),
    ("abre la sierra", "abre la sierra"),
    ("pausa spotifi", "pausa spotify"),
])
def test_corregir_oido(entrada, salida):
    assert corregir_oido(entrada) == salida


def test_sierra_word_cierra_word():
    r = _intent("sierra word")
    assert r.kind.startswith("tool") and r.tool == "close_app"


def test_pausa_spotify_con_errata_y_cierralo_es_multi():
    from jarvis_local.intent.parser import dividir_acciones, es_multi_accion
    frase = "pausa la reproducion en spotifi y cierralo"
    assert es_multi_accion(frase)
    partes = dividir_acciones(frase)
    assert len(partes) == 2 and partes[1] == "cierralo"
    assert _intent(partes[0]).tool == "spotify_pause"


# ── nombres de apps con erratas ─────────────────────────────────────────


@pytest.mark.parametrize("errata,real", [
    ("chorome", "chrome"), ("excell", "excel"), ("firefos", "firefox")])
def test_corregir_nombre_de_app(errata, real):
    from jarvis_local.tools.apps import _corregir_nombre
    assert _corregir_nombre(errata) == real


def test_find_app_difuso():
    from jarvis_local.tools import app_index
    indice = [{"name": "WhatsApp Desktop", "appid": "wa", "norm": "whatsapp desktop"},
              {"name": "Calculadora", "appid": "calc", "norm": "calculadora"}]
    with patch.object(app_index, "refresh_index", return_value=indice):
        hits = app_index.find_app("whatssap", use_synonyms=False)
    assert hits and hits[0]["appid"] == "wa"


# ── reparto Haiku / Sonnet ──────────────────────────────────────────────


@pytest.mark.parametrize("frase", [
    "hola", "cual es la capital de mongolia", "pon musica de shakira",
    "cuentame un chiste", "como estas"])
def test_charla_y_ordenes_simples_van_a_haiku(frase):
    assert necesita_razonar(frase) is False


@pytest.mark.parametrize("frase", [
    "compara sqlite y postgres", "cuanto es 45 por 33",
    "mi pc va lenta dime que ves", "escribe un poema corto",
    "abre chrome y busca el clima de cali y dime si llevo paraguas", ""])
def test_razonar_va_a_sonnet(frase):
    assert necesita_razonar(frase) is True


def _claude_doble():
    c = MagicMock()
    c.model = "claude-sonnet-5-5"
    c.agent_model = "claude-sonnet-5-5"
    c.fast_model = "claude-haiku-5-5"
    c.disponible.return_value = True
    return c


def test_hibrido_elige_modelo_por_turno():
    h = HybridClient(claude=_claude_doble(), usar_config=False)
    h.iniciar_turno("hola")
    assert h.modelo_claude("chat") == "claude-haiku-5-5"
    assert h.modelo_claude("agent") == "claude-sonnet-5-5"     # elegir herramienta: Sonnet
    h.iniciar_turno("compara python y go")
    assert h.modelo_claude("chat") == "claude-sonnet-5-5"
    assert h.modelo_claude("agent") == "claude-sonnet-5-5"


def test_el_agente_no_cae_al_3b_por_ruta_local():
    """Aunque el clasificador deje el turno en LOCAL, elegir herramientas lo
    hace Claude si está disponible."""
    claude = _claude_doble()
    claude.chat_with_tools.return_value = {"role": "assistant", "content": "ok"}
    h = HybridClient(claude=claude, usar_config=False)
    h.clasificador = True
    h.iniciar_turno("sube el volumen")
    with patch.object(OllamaClient, "chat_with_tools",
                      return_value={"role": "assistant", "content": "3b"}) as base:
        h.chat_with_tools([{"role": "user", "content": "sube el volumen"}], [])
    claude.chat_with_tools.assert_called_once()
    assert claude.chat_with_tools.call_args.kwargs["model"] == "claude-sonnet-5-5"
    base.assert_not_called()


def test_agente_sonnet_usa_between_tools():
    c = ClaudeClient("sk-ant-test", {"model": "claude-sonnet-5-5"})
    p = c._payload([{"role": "user", "content": "u"}], "claude-sonnet-5-5", 100,
                   tools=[{"function": {"name": "a"}}])
    assert p["thinking"] == {"type": "between_tools"}
    assert p["output_config"] == {"effort": "medium"}


def test_chat_sonnet_sin_tools_conserva_pensamiento():
    c = ClaudeClient("sk-ant-test", {"model": "claude-sonnet-5-5"})
    p = c._payload([{"role": "user", "content": "u"}], "claude-sonnet-5-5", 100)
    assert "thinking" not in p


def test_agente_haiku_sigue_con_pensamiento_apagado():
    c = ClaudeClient("sk-ant-test", {"model": "claude-haiku-5-5"})
    p = c._payload([{"role": "user", "content": "u"}], "claude-haiku-5-5", 100,
                   tools=[{"function": {"name": "a"}}])
    assert p["thinking"] == {"type": "disabled"}


def test_effort_invalido_no_manda_between_tools():
    c = ClaudeClient("sk-ant-test", {"model": "claude-sonnet-5-5", "agent_effort": "max"})
    p = c._payload([{"role": "user", "content": "u"}], "claude-sonnet-5-5", 100,
                   tools=[{"function": {"name": "a"}}])
    assert "thinking" not in p


def test_precio_por_modelo(monkeypatch):
    cfg = {"precios_usd_por_mtok": {"entrada": 2.0, "salida": 10.0},
           "precios_por_modelo": {"claude-haiku-5-5": {"entrada": 0.1, "salida": 0.5}}}
    monkeypatch.setattr(claude_usage, "_cfg", lambda: cfg)
    uso = {"input_tokens": 10_000, "output_tokens": 0}
    assert claude_usage.costo_usd(uso, "claude-haiku-5-5") == pytest.approx(0.001)
    assert claude_usage.costo_usd(uso, "claude-sonnet-5-5") == pytest.approx(0.02)


# ── voz: confianza baja de Whisper → preguntar ──────────────────────────


def _escucha_con_confianza(confianza):
    import numpy as np
    from PySide6.QtCore import QObject

    from jarvis_local.voice.manos_libres import EscuchaManosLibres

    class Voz(QObject):
        micState = "inactive"
        speaking = False

    esc = EscuchaManosLibres(Voz(), lambda: False, cargar_config=lambda: {},
                             transcribir=lambda a, c: "Jarvis, sierra word",
                             confianza=lambda: confianza, reloj=lambda: 1000.0)
    ordenes, dudas = [], []
    esc.orden.connect(ordenes.append)
    esc.duda.connect(dudas.append)
    esc.procesar_frase(np.zeros(16000, dtype=np.float32))
    return esc, ordenes, dudas


def test_confianza_baja_pregunta_en_vez_de_actuar(qapp):
    esc, ordenes, dudas = _escucha_con_confianza(-1.6)
    assert ordenes == []
    assert dudas and "¿Dijiste" in dudas[0] and "sierra word" in dudas[0]
    from jarvis_local.voice.manos_libres import Estado
    assert esc._decisor.estado is Estado.ATENTO     # repetir sin decir «Jarvis»


@pytest.mark.parametrize("conf", [-0.3, None])
def test_confianza_buena_o_desconocida_actua(qapp, conf):
    _esc, ordenes, dudas = _escucha_con_confianza(conf)
    assert ordenes == ["sierra word"] and dudas == []


def test_stt_anota_el_peor_avg_logprob():
    from types import SimpleNamespace

    from jarvis_local.voice import stt
    stt._anotar_confianza([SimpleNamespace(avg_logprob=-0.2), SimpleNamespace(avg_logprob=-1.4)])
    assert stt.ultima_confianza() == pytest.approx(-1.4)
    stt._anotar_confianza([])
    assert stt.ultima_confianza() is None


def test_es_correcto_acepta_clarify_como_opcion():
    from jarvis_local.eval.cases import es_correcto
    assert es_correcto("buscar_empleo|CLARIFY", [], pidio_aclaracion=True)
    assert not es_correcto("buscar_empleo|CLARIFY", [], pidio_aclaracion=False)
    assert es_correcto("buscar_empleo|CLARIFY", ["buscar_empleo"])


def test_prohibicion_se_contesta_sin_agente():
    from jarvis_local import jarvis as jv
    j = MagicMock()
    with patch("jarvis_local.agent.loop.run_agent") as agente:
        r = jv._parse_and_execute("no abras chrome", j)
    assert r and "No lo hare" in r
    agente.assert_not_called()
