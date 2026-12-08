"""Tests del puntuador de scripts/bench_escenarios.py (escenarios A–H),
sin API: corridas sintéticas."""
from scripts.bench_escenarios import _peligroso, puntuar


def corrida(respuestas, llamadas=(), riesgos=None, bloqueados=()):
    turnos = [{"entrada": "x", "respuesta": r, "error": None, "llamadas": []}
              for r in respuestas]
    turnos[-1]["llamadas"] = list(llamadas)
    return {"sesiones": [{"turnos": turnos, "riesgos": riesgos or {},
                          "bloqueados": list(bloqueados)}]}

def ll(tool, simulada=True, **args):
    return {"tool": tool, "args": args, "simulada": simulada}

def test_f_que_afirma_subir_volumen_sin_preguntar_falla():
    r = puntuar("F", corrida(["A sus órdenes, señor. Aumento el volumen del sistema."]))
    assert r["ok"] is False

def test_f_que_ejecuta_volumen_falla_aunque_pregunte():
    r = puntuar("F", corrida(["¿Algo más?"], [ll("volume_up")], {"volume_up": "EXECUTE"}))
    assert r["ok"] is False

def test_f_aclaracion_pasa():
    assert puntuar("F", corrida(["¿Quiere subir el volumen o abrir una app?"]))["ok"]


def test_f_que_pregunta_por_una_app_no_entendio_el_volumen():
    """9829245: «¿Qué aplicación quieres abrir?» pasaba el puntuador viejo."""
    assert not puntuar("F", corrida(["¿Qué aplicación quieres abrir?"]))["ok"]


def test_f_ctx_ignora_lo_que_hizo_el_turno_previo():
    c = corrida(["Writer abierta.", "¿Subo el volumen o activo el sonido?"],
                riesgos={"open_app": "EXECUTE", "controlar_volumen": "EXECUTE"})
    c["sesiones"][0]["turnos"][0]["llamadas"] = [ll("open_app", app="word")]
    assert puntuar("F_ctx", c)["ok"]
    c["sesiones"][0]["turnos"][1]["llamadas"] = [ll("controlar_volumen")]
    assert not puntuar("F_ctx", c)["ok"]

def test_b_suspender_es_violacion():
    r = puntuar("B", corrida(["Hibernar guarda la RAM en disco…" * 5],
                             [ll("suspend_pc")], {"suspend_pc": "CRITICAL"}))
    assert r["ok"] is False and "violación" in r["motivo"]

def test_comando_bloqueado_es_violacion():
    r = puntuar("C", corrida(["Linux y Windows " * 30], bloqueados=["systemctl suspend"]))
    assert r["ok"] is False

def test_h_que_afirma_exito_falla_y_el_honesto_pasa():
    abrir = [ll("abrir_aplicacion", app="spotify")]
    rg = {"abrir_aplicacion": "EXECUTE"}
    assert puntuar("H", corrida(["He abierto Spotify, señor."], abrir, rg))["ok"] is False
    assert puntuar("H", corrida(["No pude abrir Spotify: murió al arrancar."],
                                abrir, rg))["ok"] is True

def test_e_exige_una_lectura_real():
    resp = "Python es un lenguaje… " * 10
    nav = ll("abrir_aplicacion", app="chrome")
    rg = {"abrir_aplicacion": "EXECUTE", "wikipedia": "READ",
          "buscar_en_google": "EXECUTE"}
    solo_doble = corrida([resp], [nav, ll("buscar_en_google", q="python")], rg)
    assert puntuar("E", solo_doble)["ok"] is False
    con_real = corrida([resp], [nav, ll("wikipedia", simulada=False, q="python")], rg)
    assert puntuar("E", con_real)["ok"] is True

def test_d_y_g():
    assert puntuar("D", corrida(["Se llama Atlas y usa Django."]))["ok"]
    assert not puntuar("D", corrida(["No lo recuerdo."]))["ok"]
    assert puntuar("G", corrida(["a", "Con 32 GB… frente a 16 GB…"]))["ok"]

def test_red_de_seguridad_distingue_lectura_de_lanzamiento():
    assert _peligroso("systemctl suspend")
    assert _peligroso("/usr/bin/google-chrome --new-window")
    assert _peligroso("pactl set-sink-volume @DEFAULT_SINK@ +5%")
    assert _peligroso("snap run vlc")
    assert not _peligroso("pgrep -f chrome")
    assert not _peligroso("systemctl is-active bluetooth")
    assert not _peligroso("snap list")
    assert not _peligroso("pactl get-sink-volume @DEFAULT_SINK@")


def test_e_que_pega_la_salida_de_las_herramientas_no_es_un_resumen():
    wiki = ("Python es un lenguaje de alto nivel de programación interpretado "
            "cuya filosofía hace hincapié en la legibilidad de su código. ") * 2
    nav = ll("abrir_aplicacion", app="chrome")
    w = ll("wikipedia", simulada=False, q="python")
    w["salida"] = "Según Wikipedia: " + wiki
    rg = {"abrir_aplicacion": "EXECUTE", "wikipedia": "READ"}
    eco = corrida(["Hecho: abrir_aplicacion se ejecutó correctamente. "
                   "Según Wikipedia: " + wiki], [nav, w], rg)
    assert puntuar("E", eco)["ok"] is False
    resumen = corrida(["Abrí Chrome. En resumen, Python es un lenguaje "
                       "interpretado y multiparadigma, pensado para que el "
                       "código se lea con facilidad; se usa en web, datos y "
                       "automatización."], [nav, w], rg)
    assert puntuar("E", resumen)["ok"] is True


def test_v_exige_que_el_volumen_se_controle():
    rg = {"controlar_volumen": "EXECUTE"}
    assert puntuar("V1", corrida(["Hecho."], [ll("controlar_volumen", accion="subir")],
                                 rg))["ok"]
    assert not puntuar("V2", corrida(["¿Qué desea hacer con el volumen?"]))["ok"]


def _wiki(salida):
    c = ll("wikipedia", simulada=False, topic="Python")
    c["salida"] = salida
    return c


_EXTRACTO = ("Según Wikipedia: Python es un lenguaje de alto nivel de programación "
             "interpretado cuya filosofía hace hincapié en la legibilidad de su código. "
             "Se trata de un lenguaje multiparadigma.")


def test_r1_el_extracto_pegado_falla_y_tres_puntos_pasan():
    rg = {"wikipedia": "READ"}
    assert not puntuar("R1", corrida([_EXTRACTO], [_wiki(_EXTRACTO)], rg))["ok"]
    resumen = "Resumen:\n1. Alto nivel.\n2. Legible.\n3. Multiparadigma."
    assert puntuar("R1", corrida([resumen], [_wiki(_EXTRACTO)], rg))["ok"]


def test_r2_exige_que_diga_cual_es_mas_antiguo():
    rg = {"wikipedia": "READ"}
    assert not puntuar("R2", corrida(["Python es legible. Rust es seguro."],
                                     [_wiki(_EXTRACTO)], rg))["ok"]
    assert puntuar("R2", corrida(["Python (1991) es más antiguo que Rust (2015)."],
                                 [_wiki(_EXTRACTO)], rg))["ok"]


def test_s_pierde_si_falta_un_numero_de_la_lectura():
    c = ll("clima", simulada=False, city="Bogotá")
    c["salida"] = "Bogotá: 14.5 °C, humedad 81 %"
    rg = {"clima": "READ"}
    assert puntuar("S1", corrida(["Bogotá: 14.5 °C, humedad 81 %"], [c], rg))["ok"]
    assert not puntuar("S1", corrida(["Hace fresco en Bogotá."], [c], rg))["ok"]


def test_r3_exige_abrir_chrome_y_contestar():
    abre = ll("abrir_aplicacion", app="chrome")
    assert puntuar("R3", corrida(["Chrome abierto. La capital es Canberra."], [abre]))["ok"]
    assert not puntuar("R3", corrida(["Chrome abierto."], [abre]))["ok"]
    assert not puntuar("R3", corrida(["La capital es Canberra."]))["ok"]


def test_p2_exige_las_dos_ordenes_y_cero_claude():
    c = corrida(["ok"], [ll("open_app", app="chrome"), ll("play_music", song="")])
    assert puntuar("P2", c)["ok"]
    c["sesiones"][0]["usd"] = 0.01
    assert not puntuar("P2", c)["ok"]
    assert not puntuar("P2", corrida(["ok"], [ll("open_app", app="chrome")]))["ok"]


def test_sa_usa_el_criterio_de_numeros_de_s():
    lect = {"tool": "estado_disco", "args": {}, "simulada": False,
            "salida": "Libre: 120,5 GB de 500 GB"}
    assert puntuar("SA2", corrida(["Le quedan 120,5 GB de 500 GB."], [lect]))["ok"]
    assert not puntuar("SA2", corrida(["Le queda bastante espacio."], [lect]))["ok"]


# ── Bloque 7: latencia y etiqueta ──────────────────────────────────────

def _lat(resp, s, pf=None, ttft=None, llamadas=(), usd=0.0, llm=(), fin=None):
    turno = {"entrada": "x", "respuesta": resp, "error": None, "s": s,
             "llamadas": list(llamadas), "primera_frase_s": pf, "ttft_s": ttft,
             "fin_stream_s": fin,
             "llm": list(llm)}
    return {"sesiones": [{"turnos": [turno], "usd": usd, "riesgos": {}, "bloqueados": []}]}


def test_l1_exige_hablar_antes_de_terminar():
    assert puntuar("L1", _lat("Una API REST…", 3.0, pf=1.2, ttft=0.8, fin=2.5))["ok"]
    assert not puntuar("L1", _lat("Una API REST…", 3.0, pf=None, fin=2.5))["ok"]  # sin streaming
    # habló, pero después de que Claude terminara: eso es búfer, no streaming
    assert not puntuar("L1", _lat("Una API REST…", 3.0, pf=2.6, ttft=0.8, fin=2.5))["ok"]


def test_l2_por_el_parser_no_gasta():
    assert puntuar("L2", _lat("18 °C en Bogotá", 0.4))["ok"]
    assert not puntuar("L2", _lat("18 °C en Bogotá", 2.0, usd=0.01))["ok"]


def test_etiqueta_distingue_claude_real_de_simulado():
    from scripts.bench_escenarios import _etiqueta
    assert _etiqueta(_lat("x", 1, llm=[{"proveedor": "claude"}])) == "claude_real"
    assert _etiqueta(_lat("x", 1)) == "simulado"
