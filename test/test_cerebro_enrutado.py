"""PLAN_CEREBRO D1/D2: una regla que NO resolvió la frase no responde por su
cuenta si Claude puede interpretarla, y una transcripción de voz dudosa no se
ejecuta a ciegas. Ningún test llama a la API real.

Origen (logs del 2026-12-08): «abre el volumen.» llegaba del HUD, el
catch-all del parser contestaba «¿Qué aplicación quieres abrir?» en 385 ms y
Claude nunca veía la frase.
"""
import math
from unittest.mock import patch

import pytest

from jarvis_local import jarvis as jarvis_mod
from jarvis_local.agent import loop
from jarvis_local.intent.entrada import (
    NOTA_VOZ_DUDOSA,
    TEXTO,
    UMBRAL_DUDOSA_POR_DEFECTO,
    CalidadEntrada,
)
from jarvis_local.intent.parser import parse_intent
from jarvis_local.intent.schemas import IntentResult

# ── contrato del parser: qué aclaraciones son definitivas ───────────────


def test_el_catch_all_de_abrir_es_una_pista_no_una_respuesta():
    r = parse_intent("abre el volumen")
    assert r.kind == "ambiguous"
    assert r.terminal is False


@pytest.mark.parametrize("frase", [
    "borra el archivo",              # BORRAR sin objeto
    "lista la carpeta /etc",         # ruta fuera de las permitidas
    "borra /etc/hosts",
    "enciende el bluetooth",         # límite real de capacidad
])
def test_las_aclaraciones_de_seguridad_siguen_siendo_definitivas(frase):
    r = parse_intent(frase)
    assert r.kind == "ambiguous"
    assert r.terminal is True


def test_terminal_por_tipo():
    assert IntentResult(kind="tool_execute", tool="open_app").terminal
    assert IntentResult(kind="chat").terminal
    assert not IntentResult(kind="ambiguous").terminal
    assert IntentResult(kind="ambiguous", definitiva=True).terminal


def test_todas_las_rutas_fuera_de_whitelist_estan_marcadas():
    """Ninguna aclaración de seguridad del parser puede olvidar la marca."""
    import inspect

    from jarvis_local.intent import parser
    fuente = inspect.getsource(parser)
    for motivo in ("Ruta fuera de whitelist", "BORRAR sin objeto"):
        trozos = fuente.split(motivo)[1:]
        assert trozos, motivo
        for resto in trozos:
            assert "definitiva=True" in resto[:120], motivo


# ── D1 en _parse_and_execute ────────────────────────────────────────────


@pytest.fixture
def j(jarvis_mock):
    j, mc = jarvis_mock
    j.agent_enabled = True
    j._pista_parser = None
    return j, mc


def test_ambigua_con_claude_baja_a_claude(j):
    jv, mc = j
    mc.claude_para_agente.return_value = True
    assert jarvis_mod._parse_and_execute("abre el volumen", jv) is None
    assert jv._pista_parser == "App no especificada"


def test_ambigua_sin_claude_conserva_la_aclaracion_local(j):
    jv, mc = j
    mc.claude_para_agente.return_value = False
    r = jarvis_mod._parse_and_execute("abre el volumen", jv)
    assert r and "aplicación" in r


def test_ambigua_con_agente_apagado_conserva_la_aclaracion(j):
    jv, mc = j
    mc.claude_para_agente.return_value = True
    jv.agent_enabled = False
    assert jarvis_mod._parse_and_execute("abre el volumen", jv)


def test_definitiva_no_baja_a_claude_aunque_este_disponible(j):
    jv, mc = j
    mc.claude_para_agente.return_value = True
    fija = IntentResult(kind="ambiguous", clarification="Ruta prohibida.",
                        definitiva=True)
    with patch("jarvis_local.intent.parser.parse_intent", return_value=fija):
        assert jarvis_mod._parse_and_execute("x", jv) == "Ruta prohibida."


def test_claude_que_falla_al_consultar_no_rompe_la_aclaracion(j):
    jv, mc = j
    mc.claude_para_agente.side_effect = RuntimeError("boom")
    assert jarvis_mod._parse_and_execute("abre el volumen", jv)


def test_chat_lleva_abre_el_volumen_al_agente(j):
    """La frase real del 8-dic: con Claude, la responde el agente."""
    jv, mc = j
    mc.claude_para_agente.return_value = True
    with patch.object(jv, "_try_agent",
                      return_value="¿Quiere subir el volumen o abrir una app?") as ag, \
            patch.object(jarvis_mod, "fast_respond", return_value=None):
        r = jv.chat("abre el volumen")
    assert r == "¿Quiere subir el volumen o abrir una app?"
    ag.assert_called_once()


# ── D2: calidad de la entrada ───────────────────────────────────────────


@pytest.mark.parametrize("calidad, dudosa", [
    (TEXTO, False),
    (CalidadEntrada(origen="voz", confianza=None), False),   # sin medida: no se inventa
    (CalidadEntrada(origen="voz", confianza=-0.1), False),
    (CalidadEntrada(origen="voz", confianza=UMBRAL_DUDOSA_POR_DEFECTO - 0.01), True),
    (CalidadEntrada(origen="voz", confianza=-1.2), True),
    (CalidadEntrada(origen="voz", confianza=math.nan), False),
    (CalidadEntrada(origen="texto", confianza=-3.0), False),  # el teclado no duda
])
def test_dudosa(calidad, dudosa):
    assert calidad.dudosa is dudosa


@pytest.mark.parametrize("valor, umbral", [
    (-0.8, -0.8), (None, UMBRAL_DUDOSA_POR_DEFECTO), ("x", UMBRAL_DUDOSA_POR_DEFECTO),
    (3.0, UMBRAL_DUDOSA_POR_DEFECTO), (-9.0, UMBRAL_DUDOSA_POR_DEFECTO),
])
def test_umbral_desde_config_validado(valor, umbral):
    c = CalidadEntrada.de_voz(-0.3, {"stt_confianza_dudosa": valor})
    assert c.umbral == umbral


DUDOSA = CalidadEntrada(origen="voz", confianza=-1.0)


def test_voz_dudosa_con_claude_salta_reglas_y_avisa_al_agente(j):
    jv, mc = j
    mc.claude_para_agente.return_value = True
    with patch.object(jv, "_try_agent", return_value="¿Dijo Word?") as ag, \
            patch.object(jarvis_mod, "_parse_and_execute") as parser, \
            patch.object(jarvis_mod, "fast_respond", return_value=None):
        r = jv.chat("abre el volumen", calidad=DUDOSA)
    assert r == "¿Dijo Word?"
    parser.assert_not_called()
    assert ag.call_args.kwargs["nota"] == NOTA_VOZ_DUDOSA


def test_voz_dudosa_sin_claude_no_ejecuta_la_accion(j):
    jv, mc = j
    mc.claude_para_agente.return_value = False
    with patch.object(jarvis_mod, "fast_respond", return_value=None), \
            patch.object(jarvis_mod, "_execute_tool_write") as ejecuta, \
            patch.object(jarvis_mod, "_execute_tool_read") as lee:
        r = jv.chat("sube el volumen", calidad=DUDOSA)
    ejecuta.assert_not_called()
    lee.assert_not_called()
    assert "sube el volumen" in r and "oído bien" in r


def test_voz_segura_sigue_el_camino_rapido(j):
    jv, mc = j
    mc.claude_para_agente.return_value = True
    with patch.object(jv, "_try_agent") as ag, \
            patch.object(jarvis_mod, "_parse_and_execute",
                         return_value="Volumen al 60 %") as parser:
        r = jv.chat("sube el volumen",
                    calidad=CalidadEntrada(origen="voz", confianza=-0.1))
    assert r == "Volumen al 60 %"
    parser.assert_called_once()
    ag.assert_not_called()


def test_sin_calidad_es_texto_como_siempre(j):
    jv, mc = j
    mc.claude_para_agente.return_value = True
    with patch.object(jarvis_mod, "_parse_and_execute",
                      return_value="ok") as parser:
        assert jv.chat("sube el volumen") == "ok"
    assert parser.call_args.kwargs.get("dudosa") is False


# ── la nota llega al modelo y desactiva la caché de decisiones ──────────


def test_la_nota_va_al_system_y_no_usa_la_cache(monkeypatch):
    vistos = {}

    class Cliente:
        def chat_with_tools(self, messages, tools=None, **kw):
            vistos["system"] = messages[0]["content"]
            vistos["user"] = messages[-1]["content"]
            return {"content": "¿Quiso decir Word, señor?", "tool_calls": []}

    cache_get = []
    monkeypatch.setattr(loop.decision_cache, "get",
                        lambda m: cache_get.append(m))
    r = loop.run_agent(Cliente(), "abre el volumen", nota=NOTA_VOZ_DUDOSA)
    assert NOTA_VOZ_DUDOSA in vistos.get("system", "")
    assert vistos["user"] == "abre el volumen"
    assert cache_get == []
    assert r.needs_clarification


# ── causa 6: el texto del agente es la respuesta (benchmark F) ──────────


@pytest.mark.parametrize("texto", [
    # pregunta en medio, no al final: antes se tiraba y respondía el chat
    "Entendí «cierra Word», señor. ¿Desea que la cierre? Guarde antes sus documentos.",
    # negativa honesta sin herramientas
    "No tengo forma de hacer eso desde aquí, señor.",
])
def test_texto_del_agente_sin_herramientas_no_se_redacta_otra_vez(j, texto):
    """Origen: «Abre el volumen» -> Sonnet aclaró sin herramientas, el texto
    no acababa en «?», se descartó y Haiku SIN herramientas contestó
    «Aumento el volumen del sistema» sin haber hecho nada."""
    jv, mc = j
    mc.claude_para_agente.return_value = True
    with patch("jarvis_local.agent.loop.run_agent",
               return_value=loop.AgentResult(text=texto, tools_used=[])), \
            patch.object(jarvis_mod, "fast_respond", return_value=None):
        r = jv.chat("abre el volumen")
    assert r == texto
    mc.chat.assert_not_called()          # ninguna segunda llamada al modelo


def test_agente_que_cede_con_chat_sigue_yendo_al_chat(j):
    jv, mc = j
    mc.claude_para_agente.return_value = True
    with patch("jarvis_local.agent.loop.run_agent",
               return_value=loop.AgentResult(text="", tools_used=[])):
        assert jv._try_agent("¿para qué sirve hibernar?", "x") is None


# ── el agente no desmiente lo que ejecutó el parser (en vivo, 2026-12-08) ─


def test_lo_que_ejecuta_el_parser_queda_marcado_y_el_agente_lo_ve(j):
    """«Abre Word» (parser) -> «Abre el volumen» (agente): Sonnet respondió
    «no llamé a ninguna herramienta para abrir Word… no tenía respaldo»,
    negando un resultado real porque no veía la llamada."""
    jv, _mc = j
    jarvis_mod._record_exchange(jv, "abre word", "Writer ya estaba abierta.",
                                "open_app", ejecutada=True)
    ultimo = jv.history.get_messages()[-1]
    assert ultimo["herramienta"] == "open_app"
    ctx = loop._historial_para_agente(jv.history.get_messages())
    assert "ejecutó «open_app»" in ctx[-1]["content"]
    assert "Writer ya estaba abierta." in ctx[-1]["content"]
    assert all(set(m) == {"role", "content"} for m in ctx)


def test_el_agente_recibe_la_nota_en_sus_mensajes(j):
    hist = [{"role": "user", "content": "abre word"},
            {"role": "assistant", "content": "Writer abierta.", "herramienta": "open_app"},
            {"role": "user", "content": "hola"},
            {"role": "assistant", "content": "Buenas, señor."}]
    visto = {}

    class _C:
        def chat_with_tools(self, messages, tools, **kw):
            visto["m"] = messages
            return {"role": "assistant", "content": "CHAT"}

    loop._run_simple(_C(), "abre el volumen", hist, 1)
    assert "m" in visto
    textos = [m["content"] for m in visto["m"] if m["role"] == "assistant"]
    assert textos[0].startswith("[Turno ya terminado: el sistema ejecutó «open_app»")
    assert textos[1] == "Buenas, señor."


def test_un_plan_pendiente_o_un_error_no_se_marca_como_ejecutado(j):
    """Un plan que espera confirmación no se ejecutó: el agente no debe
    leerlo como «resultado real»."""
    jv, _mc = j
    # El historial se restaura del store compartido, que ahora conserva las
    # marcas de otros tests (P6a): solo importan los dos intercambios nuevos.
    jv.history.clear()
    jarvis_mod._record_exchange(jv, "apaga el equipo", "¿Confirma que apago?",
                                "shutdown_pc")
    jarvis_mod._record_exchange(jv, "abre x", "No pude ejecutar 'open_app': e",
                                "open_app")
    assert all("herramienta" not in m for m in jv.history.get_messages())



@pytest.mark.parametrize("kind,parchear,marcada", [
    ("tool_execute", "_execute_tool_write", True),
    ("tool_read", "_execute_tool_read", True),
    ("tool_plan", "_create_tool_plan", False),
])
def test_el_parser_marca_solo_lo_que_ejecuta(j, kind, parchear, marcada):
    from jarvis_local.intent.schemas import IntentResult
    jv, _mc = j
    intent = IntentResult(kind=kind, tool="open_app", arguments={"app": "word"})
    with patch("jarvis_local.intent.parser.parse_intent", return_value=intent), \
            patch.object(jarvis_mod, parchear, return_value="salida"):
        assert jarvis_mod._parse_and_execute("abre word", jv) == "salida"
    ultimo = jv.history.get_messages()[-1]
    assert (ultimo.get("herramienta") == "open_app") is marcada


# ── el chat directo no se retracta de un turno respaldado por herramienta ─


def test_el_agente_marca_en_el_historial_la_herramienta_que_respaldo_el_turno(j):
    """Origen (sesión real): «¿Qué ves?» (see_screen) y luego «¿Por qué el cielo
    es azul?» -> «lo que describí fue inventado». El turno del agente se
    guardaba sin rastro de la herramienta."""
    jv, mc = j
    jv._persist_message = lambda *a, **k: None   # no ensuciar el store compartido
    mc.claude_para_agente.return_value = True
    with patch("jarvis_local.agent.loop.run_agent",
               return_value=loop.AgentResult(text="Veo una terminal.",
                                             tools_used=["see_screen"])):
        jv._try_agent("¿qué ves?", "x")
    assert jv.history.get_messages()[-1]["herramienta"] == "see_screen"


def test_un_plan_pendiente_del_agente_no_se_marca_como_ejecutado(j):
    jv, mc = j
    jv._persist_message = lambda *a, **k: None   # no ensuciar el store compartido
    mc.claude_para_agente.return_value = True
    with patch("jarvis_local.agent.loop.run_agent",
               return_value=loop.AgentResult(text="¿Confirma?", tools_used=["shutdown_pc"],
                                             pending_confirmation=True)):
        jv._try_agent("apaga", "x")
    assert "herramienta" not in jv.history.get_messages()[-1]


def test_el_chat_directo_recibe_la_nota_de_la_herramienta_del_turno_previo(j):
    jv, mc = j
    jv._persist_message = lambda *a, **k: None   # no ensuciar el store compartido
    jv.history.clear()
    jv.history.add_user("¿qué ves en mi pantalla?")
    jv.history.add_assistant("Veo una terminal.", herramienta="see_screen")
    mc.chat = lambda messages, stream=False, **kw: (visto.update(m=messages) or iter(["Dispersión."]))
    visto: dict = {}
    jv.auto_recall = None
    jv.memoria = None
    with patch("jarvis_local.jarvis._parse_and_execute", return_value=None), \
         patch.object(jv, "_try_agent", return_value=None):
        jv.chat("¿Por qué el cielo se ve azul?")
    previo = [m for m in visto["m"] if m["role"] == "assistant"][0]
    assert "ejecutó «see_screen»" in previo["content"]
    assert "Veo una terminal." in previo["content"]
    assert all("herramienta" not in m for m in visto["m"])


def test_el_system_del_chat_aclara_que_las_respuestas_previas_eran_reales():
    assert "NO las desmientas" in jarvis_mod.SYSTEM_PROMPT
