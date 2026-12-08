"""Frases compuestas (condicion o calculo sobre el resultado de otra accion):
con Claude encadenando van enteras al agente y su texto final es la respuesta.
Sin Claude, todo sigue como antes. Ningun test llama a la API real."""
from unittest.mock import MagicMock, patch

import pytest

from jarvis_local import jarvis as jarvis_mod
from jarvis_local.agent import decision_log, loop
from jarvis_local.agent.registry import get_tool
from jarvis_local.intent.parser import es_compuesta, parse_intent
from jarvis_local.llm_client.brain import ClaudeBrain

MULTIPLICADA = "averigua la temperatura de Bogotá y dime cuánto es multiplicada por 3"

COMPUESTAS = [
    "consulta el clima de Bogotá; con ese dato, si hace frío cuéntame un chiste",
    "revisa cómo va el disco; si está por encima del 10 por ciento muéstrame mis descargas",
    "mira qué canción está sonando; si no suena nada dime los titulares de hoy",
    "consulta el clima de Cali; solo si está nevando cuéntame un chiste",
    "fíjate en cuánta batería me queda y, si está por encima del 50 por ciento, dime qué hora es",
    "dime el clima de Cali y si llueve abre el navegador",
    "averigua qué temperatura hace en Bogotá y, con ese dato, dime el triple",
    MULTIPLICADA,
]

SIMPLES = [
    "cómo está el clima en Medellín",
    "cuál es mi dirección de red ahora mismo",
    "que hora es",
    "abre Chrome",
    "abre Chrome, si puedes",
    "cuánto es 5 multiplicado por 3",
    "cuanto es cinco multiplicado por tres",
    "cuanto es 12 dividido por 4",
    "dime si va a llover en Cali",
    "si llueve mañana avísame",
    "y si abres Chrome",
    "cuentame un chiste",
    "estado del sistema",
    # dos acciones INDEPENDIENTES: se siguen partiendo y resolviendo al instante
    "dime el clima de Cali y despues abre Chrome",
    "abre Chrome y luego pon musica",
]


@pytest.mark.parametrize("frase", COMPUESTAS)
def test_detecta_las_compuestas(frase):
    assert es_compuesta(frase)


@pytest.mark.parametrize("frase", SIMPLES)
def test_las_simples_no_son_compuestas(frase):
    assert not es_compuesta(frase)


@pytest.mark.parametrize("frase, herramienta", [
    ("cómo está el clima en Medellín", "weather"),
    ("cuál es mi dirección de red ahora mismo", "get_ip"),
    ("cuentame un chiste", "tell_joke"),
    ("abre Chrome", "open_app"),
    ("cuánto es 5 multiplicado por 3", "calculate"),
])
def test_el_parser_sigue_resolviendo_las_simples(frase, herramienta):
    assert parse_intent(frase).tool == herramienta


# ── quien puede resolver una compuesta ──────────────────────────────────


def _hibrido(disponible=True):
    return ClaudeBrain(claude=MagicMock() if disponible else None, usar_config=False)


def test_claude_para_agente_refleja_la_disponibilidad(monkeypatch):
    from jarvis_local.llm_client import claude_usage
    monkeypatch.setattr(claude_usage, "excedido", lambda: "")
    assert _hibrido().claude_para_agente() is True
    assert _hibrido(disponible=False).claude_para_agente() is False
    monkeypatch.setattr(claude_usage, "excedido", lambda: "diario")
    assert _hibrido().claude_para_agente() is False


def test_resuelve_compuestas_exige_claude_y_encadenado(monkeypatch):
    con_claude = MagicMock()
    con_claude.claude_para_agente.return_value = True
    sin_claude = MagicMock()
    sin_claude.claude_para_agente.return_value = False
    monkeypatch.setattr(loop, "_encadenar_con_claude", lambda: True)
    assert loop.resuelve_compuestas(con_claude) is True
    assert loop.resuelve_compuestas(sin_claude) is False
    assert loop.resuelve_compuestas(object()) is False       # cliente sin Claude
    monkeypatch.setattr(loop, "_encadenar_con_claude", lambda: False)
    assert loop.resuelve_compuestas(con_claude) is False


# ── enrutado en Jarvis.chat ─────────────────────────────────────────────


@pytest.fixture
def jarvis_con(jarvis_mock, monkeypatch):
    j, mc = jarvis_mock
    j.agent_enabled = True

    def preparar(claude=True, encadenado=True):
        mc.claude_para_agente.return_value = claude
        monkeypatch.setattr(loop, "_encadenar_con_claude", lambda: encadenado)
    return j, preparar


def test_la_compuesta_va_entera_al_agente(jarvis_con):
    j, preparar = jarvis_con
    preparar()
    with patch.object(j, "_try_agent", return_value="No nieva en Cali.") as ag, \
            patch.object(jarvis_mod, "fast_respond") as rapida, \
            patch.object(jarvis_mod, "_parse_and_execute") as parser, \
            patch.object(j, "_chat_encadenado") as partida:
        r = j.chat(COMPUESTAS[3])
    assert r == "No nieva en Cali."
    assert ag.call_args.args[0] == COMPUESTAS[3]
    rapida.assert_not_called()
    parser.assert_not_called()
    partida.assert_not_called()


@pytest.mark.parametrize("claude, encadenado", [(False, True), (True, False)])
def test_sin_claude_o_sin_encadenado_sigue_la_cascada_de_siempre(
        jarvis_con, claude, encadenado):
    j, preparar = jarvis_con
    preparar(claude=claude, encadenado=encadenado)
    with patch.object(j, "_try_agent") as ag, \
            patch.object(jarvis_mod, "_parse_and_execute",
                         return_value="del parser") as parser:
        r = j.chat("consulta el clima de Cali; solo si está nevando avísame")
    assert r == "del parser"
    parser.assert_called_once()
    ag.assert_not_called()


def test_la_simple_no_pasa_por_el_agente_aunque_haya_claude(jarvis_con):
    j, preparar = jarvis_con
    preparar()
    with patch.object(j, "_try_agent") as ag, \
            patch.object(jarvis_mod, "_parse_and_execute",
                         return_value="Clima en Medellin") as parser:
        r = j.chat("cómo está el clima en Medellín")
    assert r == "Clima en Medellin"
    parser.assert_called_once()
    ag.assert_not_called()


def test_si_el_agente_no_la_resuelve_cae_a_la_cascada_sin_repetirlo(jarvis_con):
    j, preparar = jarvis_con
    preparar()
    with patch.object(j, "_try_agent", return_value=None) as ag, \
            patch.object(j, "_chat_encadenado", return_value=None), \
            patch.object(jarvis_mod, "_parse_and_execute",
                         return_value="del parser") as parser:
        r = j.chat(COMPUESTAS[3])
    assert r == "del parser"
    assert ag.call_count == 1
    parser.assert_called_once()


# ── respuesta final con el texto de Claude ──────────────────────────────


def _llamada(nombre, args):
    return {"role": "assistant", "content": "",
            "tool_calls": [{"function": {"name": nombre, "arguments": args}}]}


@pytest.fixture
def agente(tmp_path, monkeypatch):
    monkeypatch.setattr(decision_log, "LOG_PATH", tmp_path / "decisions.jsonl")
    monkeypatch.setattr(loop, "select_tools", lambda *a, **k: [
        get_tool("clima").schema(), get_tool("contar_chiste").schema()])
    monkeypatch.setattr(loop, "PASOS_ENCADENADOS_CLAUDE", 2)  # el tope por defecto es 5
    monkeypatch.setattr(loop, "_encadenar_con_claude", lambda: True)
    client = MagicMock()
    client.ultimo_proveedor = "claude"
    return client


def test_el_texto_de_claude_tras_la_herramienta_es_la_respuesta(agente):
    agente.chat_with_tools.side_effect = [
        _llamada("clima", {"city": "Bogota"}),
        {"role": "assistant", "content": "Son 16,9 grados; por 3 da 50,7."}]
    with patch.object(loop, "execute", return_value=("Clima: 16.9 grados", False)), \
            patch.object(loop.decision_cache, "put") as put, \
            patch.object(loop.decision_cache, "get") as get:
        r = loop.run_agent(agente, MULTIPLICADA)
    assert r.text == "Son 16,9 grados; por 3 da 50,7."
    assert r.tools_used == ["clima"]
    # sin llamada extra: las dos que ya hacia el encadenado
    assert agente.chat_with_tools.call_count == 2
    # una compuesta ni se lee ni se guarda en la cache de decisiones
    put.assert_not_called()
    get.assert_not_called()


def test_en_una_peticion_simple_con_listo_sale_la_salida_y_se_cachea(agente):
    agente.chat_with_tools.side_effect = [
        _llamada("clima", {"city": "Cali"}),
        {"role": "assistant", "content": "LISTO"}]
    with patch.object(loop, "execute", return_value=("Clima: 30 grados", False)), \
            patch.object(loop.decision_cache, "put") as put:
        r = loop.run_agent(agente, "hace calor por Cali o que")
    assert r.text == "Clima: 30 grados"
    put.assert_called_once()          # la simple se sigue cacheando
    # y a Claude se le pide lo de siempre: LISTO u otra herramienta
    tool = next(m for m in agente.chat_with_tools.call_args_list[1].args[0]
                if m["role"] == "tool")
    assert tool["content"].endswith(loop.AVISO_SEGUNDO_PASO)


def test_en_una_peticion_simple_la_redaccion_de_claude_es_la_respuesta(agente):
    """Antes se descartaba (contrato de e9c305e). Ahora la decisión LISTO o
    redactar es de Claude según el aviso; S1–S3 del benchmark vigilan que una
    consulta directa no pierda su dato. La redacción no se cachea."""
    agente.chat_with_tools.side_effect = [
        _llamada("clima", {"city": "Cali"}),
        {"role": "assistant", "content": "En Cali hace calor, 30 grados."}]
    with patch.object(loop, "execute", return_value=("Clima: 30 grados", False)), \
            patch.object(loop.decision_cache, "put") as put:
        r = loop.run_agent(agente, "hace calor por Cali o que")
    assert r.text == "En Cali hace calor, 30 grados."
    put.assert_not_called()


@pytest.mark.parametrize("fin", ["LISTO", "listo.", " LISTO\n", ""])
def test_listo_o_vacio_entrega_la_salida_de_la_herramienta(agente, fin):
    agente.chat_with_tools.side_effect = [
        _llamada("clima", {"city": "Cali"}),
        {"role": "assistant", "content": fin}]
    with patch.object(loop, "execute", return_value=("Llueve en Cali", False)):
        r = loop.run_agent(agente, COMPUESTAS[3])
    assert r.text == "Llueve en Cali"


def test_con_el_modelo_local_no_hay_segunda_llamada_ni_texto(agente):
    agente.ultimo_proveedor = "ninguno"
    agente.chat_with_tools.side_effect = [
        _llamada("clima", {"city": "Cali"}),
        {"role": "assistant", "content": "texto que no debe salir"}]
    with patch.object(loop, "execute", return_value=("Llueve en Cali", False)):
        r = loop.run_agent(agente, MULTIPLICADA)
    assert r.text == "Llueve en Cali"
    assert agente.chat_with_tools.call_count == 1


def test_dos_herramientas_encadenadas_siguen_entregando_sus_resultados(agente):
    agente.chat_with_tools.side_effect = [_llamada("clima", {"city": "Cali"}),
                                          _llamada("contar_chiste", {})]
    with patch.object(loop, "execute",
                      side_effect=[("Llueve en Cali", False), ("Un chiste", False)]):
        r = loop.run_agent(agente, COMPUESTAS[5])
    assert r.text == "Llueve en Cali\nUn chiste"
    assert agente.chat_with_tools.call_count == 2


def test_el_aviso_de_la_compuesta_pide_conclusion_o_listo():
    assert loop.TODO_RESUELTO in loop.AVISO_COMPUESTA
    assert "calculo" in loop.AVISO_COMPUESTA
    assert loop.TODO_RESUELTO in loop.AVISO_SEGUNDO_PASO


def test_el_segundo_paso_lleva_la_fecha_y_la_hora(agente, monkeypatch):
    from datetime import datetime
    monkeypatch.setattr(loop, "_ahora", lambda: datetime(2026, 11, 29, 17, 5))
    agente.chat_with_tools.side_effect = [
        _llamada("clima", {"city": "Cali"}),
        {"role": "assistant", "content": "Son las 17:05."}]
    with patch.object(loop, "execute", return_value=("Llueve en Cali", False)):
        loop.run_agent(agente, "dime el clima de Cali y si llueve dime la hora")
    mensajes = agente.chat_with_tools.call_args_list[1].args[0]
    tool = next(m for m in mensajes if m["role"] == "tool")
    assert tool["content"].startswith("Llueve en Cali")
    assert tool["content"].endswith("Fecha y hora actuales: 2026-11-29 17:05.]")


E_FRASE = "Abre Chrome, busca información sobre Python y prepara un resumen"


def test_con_varias_herramientas_la_sintesis_de_claude_es_la_respuesta(agente, monkeypatch):
    monkeypatch.setattr(loop, "PASOS_ENCADENADOS_CLAUDE", 5)  # el de producción
    """Escenario E: las salidas pegadas no son un resumen (PLAN_CEREBRO §5.4)."""
    agente.chat_with_tools.side_effect = [
        _llamada("abrir_aplicacion", {"app": "chrome"}),
        _llamada("wikipedia", {"topic": "Python"}),
        {"role": "assistant", "content": "Abrí Chrome. En resumen: Python es un "
                                         "lenguaje interpretado y legible."}]
    with patch.object(loop, "execute", side_effect=[
            ("Chrome abierto", False), ("Según Wikipedia: Python es…", False)]), \
            patch.object(loop.decision_cache, "put") as put:
        r = loop.run_agent(agente, E_FRASE)
    assert r.text.startswith("Abrí Chrome. En resumen")
    assert r.tools_used == ["abrir_aplicacion", "wikipedia"]
    put.assert_not_called()   # una síntesis no se reproduce desde la caché


def test_con_varias_herramientas_listo_sigue_entregando_sus_salidas(agente, monkeypatch):
    monkeypatch.setattr(loop, "PASOS_ENCADENADOS_CLAUDE", 5)  # el de producción
    agente.chat_with_tools.side_effect = [
        _llamada("abrir_aplicacion", {"app": "chrome"}),
        _llamada("wikipedia", {"topic": "Python"}),
        {"role": "assistant", "content": "LISTO"}]
    with patch.object(loop, "execute", side_effect=[
            ("Chrome abierto", False), ("Python es…", False)]):
        r = loop.run_agent(agente, E_FRASE)
    assert r.text == "Chrome abierto\nPython es…"


def test_la_misma_herramienta_dos_veces_con_listo_entrega_sus_salidas(agente, monkeypatch):
    monkeypatch.setattr(loop, "PASOS_ENCADENADOS_CLAUDE", 5)  # el de producción
    agente.chat_with_tools.side_effect = [
        _llamada("clima", {"city": "Cali"}), _llamada("clima", {"city": "Bogotá"}),
        {"role": "assistant", "content": "LISTO"}]
    with patch.object(loop, "execute", side_effect=[
            ("Cali 30", False), ("Bogotá 15", False)]):
        r = loop.run_agent(agente, "clima en cali y en bogota")
    assert "Cali 30" in r.text and "Bogotá 15" in r.text


def test_una_sola_herramienta_y_claude_redacta_lo_pedido(agente, monkeypatch):
    """«Busca Python en Wikipedia y resúmelo en tres puntos» devolvía el
    extracto crudo aunque Claude había redactado el resumen (R1, 2026-12-08)."""
    monkeypatch.setattr(loop, "PASOS_ENCADENADOS_CLAUDE", 5)
    resumen = "1. Alto nivel.\n2. Legible.\n3. Multiparadigma."
    agente.chat_with_tools.side_effect = [
        _llamada("wikipedia", {"topic": "Python"}),
        {"role": "assistant", "content": resumen}]
    with patch.object(loop, "execute", side_effect=[("Según Wikipedia: Python…", False)]):
        r = loop.run_agent(agente, "Busca Python en Wikipedia y resúmelo en tres puntos")
    assert r.text == resumen


def test_entera_la_pregunta_llega_a_claude_y_su_respuesta_sale(agente, monkeypatch):
    """R2: partida, «dime cuál es más antiguo» nunca llegaba a Claude."""
    monkeypatch.setattr(loop, "PASOS_ENCADENADOS_CLAUDE", 5)
    agente.chat_with_tools.side_effect = [
        _llamada("wikipedia", {"topic": "Python"}), _llamada("wikipedia", {"topic": "Rust"}),
        {"role": "assistant", "content": "Python (1991) es más antiguo que Rust (2015)."}]
    with patch.object(loop, "execute", side_effect=[("Python 1991", False),
                                                     ("Rust 2015", False)]) as ex:
        r = loop.run_agent(agente, "Busca Python y Rust y dime cuál es más antiguo",
                           dividir=False)
    primero = agente.chat_with_tools.call_args_list[0].args[0]
    usuario = [m["content"] for m in primero if m["role"] == "user"]
    assert "más antiguo" in usuario[-1]
    assert r.text.startswith("Python (1991) es más antiguo")
    assert ex.call_count == 2                       # nada se ejecuta dos veces


def test_partida_la_clausula_sin_herramienta_no_llega_a_claude(agente, monkeypatch):
    """Caracteriza por qué hace falta `dividir=False`: con la división, el
    primer mensaje a Claude no contiene la pregunta."""
    monkeypatch.setattr(loop, "PASOS_ENCADENADOS_CLAUDE", 5)
    agente.chat_with_tools.side_effect = [
        _llamada("wikipedia", {"topic": "Python"}),
        {"role": "assistant", "content": "LISTO"}] + [
        {"role": "assistant", "content": ""}] * 5
    with patch.object(loop, "execute", return_value=("Python 1991", False)):
        loop.run_agent(agente, "Busca Python y Rust y dime cuál es más antiguo")
    primero = agente.chat_with_tools.call_args_list[0].args[0]
    usuario = [m["content"] for m in primero if m["role"] == "user"]
    assert "más antiguo" not in usuario[-1]


def test_el_aviso_pide_sintesis_si_hubo_varias_herramientas():
    assert "VARIAS herramientas" in loop.AVISO_SEGUNDO_PASO
    assert "resumir" in loop.AVISO_SEGUNDO_PASO


def test_el_volumen_pide_aclarar_si_no_se_dice_que_hacer():
    d = get_tool("controlar_volumen").description
    assert "abre el volumen" in d and "pregunta" in d


def test_tres_herramientas_y_aun_queda_vuelta_para_la_sintesis(agente, monkeypatch):
    """El bucle se cortaba en 3 vueltas: E con abrir+buscar+Wikipedia nunca
    llegaba a la síntesis (benchmark 2026-12-08, 4 de 5 corridas)."""
    monkeypatch.setattr(loop, "PASOS_ENCADENADOS_CLAUDE", 5)
    agente.chat_with_tools.side_effect = [
        _llamada("abrir_aplicacion", {"app": "chrome"}),
        _llamada("buscar_en_google", {"query": "python"}),
        _llamada("wikipedia", {"topic": "Python"}),
        {"role": "assistant", "content": "Abrí Chrome y busqué. Resumen: …"}]
    with patch.object(loop, "execute", side_effect=[
            ("a", False), ("b", False), ("c", False)]):
        r = loop.run_agent(agente, E_FRASE)
    assert r.text == "Abrí Chrome y busqué. Resumen: …"
    assert agente.chat_with_tools.call_count == 4


def test_tras_la_segunda_herramienta_distinta_no_se_ofrece_listo(agente, monkeypatch):
    monkeypatch.setattr(loop, "PASOS_ENCADENADOS_CLAUDE", 5)
    agente.chat_with_tools.side_effect = [
        _llamada("abrir_aplicacion", {"app": "chrome"}),
        _llamada("wikipedia", {"topic": "Python"}),
        {"role": "assistant", "content": "Resumen."}]
    with patch.object(loop, "execute", side_effect=[("a", False), ("b", False)]):
        loop.run_agent(agente, E_FRASE)
    tools = [m["content"] for m in agente.chat_with_tools.call_args_list[-1].args[0]
             if m["role"] == "tool"]
    assert tools[0].endswith(loop.AVISO_SEGUNDO_PASO)   # 1 herramienta
    assert tools[1].endswith(loop.AVISO_VARIAS)          # ya van 2
    assert loop.TODO_RESUELTO not in loop.AVISO_VARIAS


def test_una_sintesis_que_empieza_por_listo_no_es_la_senal_listo(agente, monkeypatch):
    """Respuesta real de Claude (2026-12-08) que se tiraba por empezar con «Listo»."""
    monkeypatch.setattr(loop, "PASOS_ENCADENADOS_CLAUDE", 5)
    sintesis = ("Listo, señor. Abrí Chrome y lancé la búsqueda.\n\n"
                "**Resumen sobre Python:** lenguaje interpretado y legible.")
    agente.chat_with_tools.side_effect = [
        {"role": "assistant", "content": "",
         "tool_calls": [{"function": {"name": "abrir_aplicacion", "arguments": {"app": "chrome"}}},
                        {"function": {"name": "wikipedia", "arguments": {"topic": "Python"}}}]},
        {"role": "assistant", "content": sintesis}]
    with patch.object(loop, "execute", side_effect=[("a", False), ("b", False)]):
        r = loop.run_agent(agente, E_FRASE)
    assert r.text == sintesis


@pytest.mark.parametrize("t,es", [("LISTO", True), ("listo.", True), (" Listo!\n", True),
                                  ("Listo, señor. Abrí Chrome.", False), ("", False)])
def test_es_listo_solo_si_es_la_respuesta_entera(t, es):
    assert loop._es_listo(t) is es



# ── multiacción con una cláusula que el parser no resuelve (R2/R3) ──────

PARTE_SIN_PARSER = "Abre Chrome y dime cuál es la capital de Australia"


def test_multiaccion_con_clausula_sin_parser_va_entera_y_sin_dividir(jarvis_con):
    j, preparar = jarvis_con
    preparar()
    with patch.object(j, "_try_agent", return_value="Chrome abierto. Canberra.") as ag, \
            patch.object(j, "_chat_encadenado") as partida:
        r = j.chat(PARTE_SIN_PARSER)
    assert r == "Chrome abierto. Canberra."
    assert ag.call_args.args[0] == PARTE_SIN_PARSER
    assert ag.call_args.kwargs["dividir"] is False
    partida.assert_not_called()


def test_dos_ordenes_de_parser_no_tocan_al_agente(jarvis_con):
    """P2: «abre Chrome y pon música» se sigue partiendo y resolviendo al
    instante, aunque haya Claude."""
    j, preparar = jarvis_con
    preparar()
    with patch.object(j, "_try_agent") as ag, \
            patch.object(jarvis_mod, "_parse_and_execute", return_value="hecho") as parser:
        j.chat("Abre Chrome y pon música")
    ag.assert_not_called()
    assert [c.args[0] for c in parser.call_args_list] == ["Abre Chrome", "pon música"]


def test_sin_claude_la_multiaccion_se_sigue_partiendo(jarvis_con):
    j, preparar = jarvis_con
    preparar(claude=False)
    with patch.object(j, "_chat_encadenado", return_value="partida") as partida:
        r = j.chat(PARTE_SIN_PARSER)
    assert r == "partida"
    partida.assert_called_once()


@pytest.mark.parametrize("frase, resuelve", [
    ("abre Chrome", True), ("pon música", True),
    ("dime cuál es la capital de Australia", False),
    ("Busca en Wikipedia Python y Rust", False),
    ("no abras chrome", True),
])
def test_parser_la_resolveria_solo_parsea(frase, resuelve):
    with patch.object(jarvis_mod, "_parse_and_execute") as ejecuta:
        assert jarvis_mod._parser_la_resolveria(frase) is resuelve
    ejecuta.assert_not_called()


def test_redaccion_que_pierde_un_dato_cede_a_la_salida(agente):
    """Banco SA (2026-12-08): «¿llueve en Manizales?» → «no llueve, 23 °C»
    perdía humedad, viento y mínimas. Si falta un número, sale la salida."""
    salida = "Manizales: nublado, 23.0 grados, humedad 52 por ciento, viento 7.1 km/h"
    agente.chat_with_tools.side_effect = [
        _llamada("clima", {"city": "Manizales"}),
        {"role": "assistant", "content": "No llueve en Manizales, señor: 23 °C."}]
    with patch.object(loop, "execute", return_value=(salida, False)):
        r = loop.run_agent(agente, "¿llueve en Manizales?")
    assert r.text == salida


def test_redaccion_que_conserva_los_datos_se_acepta(agente):
    salida = "Manizales: nublado, 23.0 grados, humedad 52 por ciento"
    redactada = "No llueve en Manizales: está nublado, 23 grados y humedad del 52 %."
    agente.chat_with_tools.side_effect = [
        _llamada("clima", {"city": "Manizales"}),
        {"role": "assistant", "content": redactada}]
    with patch.object(loop, "execute", return_value=(salida, False)):
        r = loop.run_agent(agente, "¿llueve en Manizales?")
    assert r.text == redactada


@pytest.mark.parametrize("texto, salidas, ok", [
    ("unos 52,3 millones", ["52.3 million people"], True),
    ("23 grados", ["23.0 grados"], True),
    ("31 grados", ["sensación de 31.1"], False),
    ("sin cifras", [], True),
    ("tres puntos", ["Python es un lenguaje"], True),
])
def test_conserva_numeros(texto, salidas, ok):
    assert loop._conserva_numeros(texto, salidas) is ok
