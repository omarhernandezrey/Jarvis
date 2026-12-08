"""Fase 4: emoción por respuesta (etiqueta de Claude / reglas con Ollama), puente hacia el
robot, prosodia de la voz y voces elegibles. Nada sale a la red ni toca el config.yaml real."""
from __future__ import annotations

import asyncio
import json
import sys
import threading
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from PySide6.QtCore import QObject, Signal

from jarvis_local import emocion
from jarvis_local.emocion import FiltroEmocion, clasificar, de_respuesta, extraer, filtrar_stream
from jarvis_local.llm_client.claude import ClaudeClient
from jarvis_local.ui.robot import runtime as runtime_mod
from jarvis_local.ui.robot.puente import EMOCIONES, RobotBridge
from jarvis_local.ui.robot.runtime import RobotRuntime
from jarvis_local.voice import tts, voces

RAIZ = Path(__file__).resolve().parent.parent
CONTRATO = json.loads((RAIZ / "robot_web/src/lib/robot/contrato.json").read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def _sin_emocion_heredada():
    emocion.registrar(None)
    yield
    emocion.registrar(None)


# ── (a) etiqueta: parseo y limpieza ──────────────────────────────────────
def test_las_emociones_son_las_del_contrato():
    assert set(emocion.EMOCIONES) == set(CONTRATO["emociones"])
    assert set(EMOCIONES) == set(CONTRATO["emociones"])
    for nombre in emocion.EMOCIONES:
        assert nombre in emocion.instruccion()


def test_extraer_quita_la_etiqueta_y_devuelve_la_emocion():
    assert extraer("[emocion:felicidad] Hola, señor.") == ("Hola, señor.", "felicidad")
    assert extraer("Hola. [emocion:tristeza]") == ("Hola.", "tristeza")
    assert extraer("Uno [emocion:risa] dos") == ("Uno dos", "risa")
    assert extraer("[EMOCIÓN: Sueño ]\nBuenas noches") == ("Buenas noches", "sueno")


def test_extraer_acepta_alias_del_plan_y_viaja_el_nombre_del_contrato():
    # El plan escribe `[emocion:feliz]`; el contrato dice `felicidad`.
    assert extraer("[emocion:feliz] Listo") == ("Listo", "felicidad")
    assert extraer("[emocion:guiño] Hecho") == ("Hecho", "guino")
    assert emocion.normalizar("Confundido") == "confusion"
    assert emocion.normalizar("enfado") is None
    assert emocion.normalizar(7) is None


def test_extraer_etiqueta_desconocida_se_quita_pero_no_da_emocion():
    assert extraer("[emocion:furia] Vale") == ("Vale", None)
    # Gana la primera VÁLIDA y se quitan todas.
    assert extraer("[emocion:furia][emocion:risa] ja [emocion:tristeza]") == ("ja", "risa")


def test_extraer_no_toca_texto_sin_etiqueta():
    for texto in ("", "Hola", "Mira la nota [1] y la lista [a, b]", "codigo: x[0] = [emocion]",
                  "  con espacios  "):
        assert extraer(texto) == (texto, None)


def _por_trozos(trozos):
    f = FiltroEmocion()
    salida = [f.alimentar(t) for t in trozos]
    salida.append(f.cerrar())
    return "".join(salida), f.emocion, salida


@pytest.mark.parametrize("texto,limpio,emo", [
    ("[emocion:felicidad] Hola, señor. ¿Cómo va todo?", "Hola, señor. ¿Cómo va todo?", "felicidad"),
    ("[emocion:feliz]\n\nListo.", "Listo.", "felicidad"),
    ("Hola [emocion:risa] jaja", "Hola jaja", "risa"),
    ("Sin etiqueta, con [1] y [emo] y [emocion sin cerrar", "Sin etiqueta, con [1] y [emo] y [emocion sin cerrar", None),
    ("[emocion:furia] Vale", "Vale", None),
])
def test_streaming_partido_en_cualquier_punto(texto, limpio, emo):
    # Carácter a carácter.
    assert _por_trozos(list(texto))[:2] == (limpio, emo)
    # Partido en dos por CADA posición (incluye cortes dentro de la etiqueta).
    for i in range(len(texto) + 1):
        assert _por_trozos([texto[:i], texto[i:]])[:2] == (limpio, emo), i
    # De tres en tres.
    assert _por_trozos([texto[i:i + 3] for i in range(0, len(texto), 3)])[:2] == (limpio, emo)


def test_streaming_nunca_emite_un_trozo_de_etiqueta():
    texto = "[emocion:entusiasmo] ¡Excelente!"
    for i in range(len(texto) + 1):
        _total, _emo, salida = _por_trozos([texto[:i], texto[i:]])
        for parte in salida:
            assert "[" not in parte and "emocion" not in parte, (i, salida)


def test_streaming_corchete_normal_no_se_retrasa():
    f = FiltroEmocion()
    assert f.alimentar("Ver [1") == "Ver [1"          # `[1` ya no puede ser la etiqueta
    assert f.alimentar("] y [x]") == "] y [x]"
    assert f.alimentar("fin [") == "fin "              # un `[` final sí se retiene...
    assert f.alimentar("a") == "[a"                    # ...hasta ver que no lo es
    assert f.cerrar() == ""


def test_streaming_etiqueta_a_medias_al_cerrar_se_devuelve():
    f = FiltroEmocion()
    assert f.alimentar("Hola [emocion:fel") == "Hola "
    assert f.cerrar() == "[emocion:fel"
    assert f.emocion is None


def test_filtrar_stream_registra_la_emocion_tambien_si_se_corta():
    assert "".join(filtrar_stream(iter(["[emo", "cion:ri", "sa] ja", "ja"]))) == "jaja"
    assert emocion.tomar() == "risa"
    assert emocion.tomar() is None, "se consume: una respuesta, un gesto"

    gen = filtrar_stream(iter(["[emocion:tristeza] Lo", " siento", " mucho"]))
    assert next(gen) == "Lo"
    gen.close()                                        # el usuario canceló a mitad
    assert emocion.tomar() == "tristeza"


# ── (a) Ollama: clasificador por reglas ──────────────────────────────────
@pytest.mark.parametrize("texto,esperada", [
    ("Lo siento, no pude abrir el archivo.", "tristeza"),
    ("No entendí, ¿puedes repetir?", "confusion"),
    ("Jajaja, muy bueno.", "risa"),
    ("¡Excelente trabajo, señor!", "entusiasmo"),
    ("Guau, no me lo esperaba.", "sorpresa"),
    ("Buenas noches, que descanses.", "sueno"),
    ("Déjame pensar un momento.", "pensamiento"),
    ("Siempre es un placer ayudar.", "coqueteria"),
    ("Listo, ya está abierto.", "felicidad"),
    ("¿Qué proyecto quieres revisar?", "curiosidad"),
    ("Son las cinco y diez.", None),
    ("El listón está alto.", None),                     # `listo` dentro de otra palabra no cuenta
    ("", None),
])
def test_clasificador_por_reglas(texto, esperada):
    assert clasificar(texto) == esperada
    if esperada:
        assert esperada in CONTRATO["emociones"]


def test_de_respuesta_prioriza_etiqueta_sobre_reglas():
    emocion.registrar("sorpresa")
    assert de_respuesta("Lo siento, no pude.") == ("Lo siento, no pude.", "sorpresa", 1.0)
    # Sin etiqueta registrada: la que venga en el texto; si no, reglas (más suave).
    assert de_respuesta("[emocion:risa] Lo siento.") == ("Lo siento.", "risa", 1.0)
    assert de_respuesta("Lo siento, no pude.") == ("Lo siento, no pude.", "tristeza", 0.7)
    assert de_respuesta("Son las cinco.") == ("Son las cinco.", None, 0.0)


# ── (a) cliente de Claude ────────────────────────────────────────────────
def _respuesta(texto):
    resp = MagicMock(status_code=200)
    resp.json.return_value = {"content": [{"type": "text", "text": texto}], "stop_reason": "end_turn"}
    return resp


MENSAJES = [{"role": "system", "content": "Eres Jarvis."}, {"role": "user", "content": "hola"}]


def test_claude_pide_la_etiqueta_en_el_system_y_la_quita_de_la_respuesta():
    c = ClaudeClient("sk-ant-test", {"model": "claude-haiku-5-5", "emocion": True})
    with patch.object(c._session, "post", return_value=_respuesta("[emocion:entusiasmo] ¡Hola!")) as post:
        assert c.chat(MENSAJES) == "¡Hola!"
    system = post.call_args.kwargs["json"]["system"][0]
    assert system["text"] == "Eres Jarvis." + emocion.instruccion()
    assert system["cache_control"] == {"type": "ephemeral"}, "la instrucción es fija: se cachea"
    assert MENSAJES[0]["content"] == "Eres Jarvis.", "no se modifica la lista del llamador"
    assert emocion.tomar() == "entusiasmo"


def test_claude_sin_la_opcion_no_pide_etiqueta_pero_la_limpia_igual():
    c = ClaudeClient("sk-ant-test", {"model": "claude-haiku-5-5"})
    with patch.object(c._session, "post", return_value=_respuesta("[emocion:risa] ja")) as post:
        assert c.chat(MENSAJES) == "ja"
    assert post.call_args.kwargs["json"]["system"][0]["text"] == "Eres Jarvis."
    assert emocion.tomar() == "risa"


def test_claude_cada_llamada_borra_la_emocion_anterior():
    c = ClaudeClient("sk-ant-test", {"model": "claude-haiku-5-5", "emocion": True})
    emocion.registrar("tristeza")
    with patch.object(c._session, "post", return_value=_respuesta("Son las cinco.")):
        assert c.chat(MENSAJES) == "Son las cinco."
    assert emocion.tomar() is None


def test_claude_stream_sale_sin_etiqueta_aunque_llegue_partida():
    c = ClaudeClient("sk-ant-test", {"model": "claude-haiku-5-5", "emocion": True})
    with patch.object(c, "_stream", return_value=iter(["[emoc", "ion:feli", "cidad]", " Hola,", " señor"])):
        tokens = list(c.chat(MENSAJES, stream=True))
    assert "".join(tokens) == "Hola, señor"
    assert all("[" not in t and "emocion" not in t for t in tokens)
    assert emocion.tomar() == "felicidad"


def test_el_agente_con_herramientas_no_lleva_la_instruccion():
    c = ClaudeClient("sk-ant-test", {"model": "claude-haiku-5-5", "emocion": True})
    with patch.object(c._session, "post", return_value=_respuesta("ok")) as post:
        c.chat_with_tools(MENSAJES, [{"function": {"name": "a"}}])
    assert "EMOCIÓN" not in json.dumps(post.call_args.kwargs["json"], ensure_ascii=False)


# ── (b) puente Python -> escena ──────────────────────────────────────────
@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _capturar(senal):
    vistos: list = []
    senal.connect(lambda *a: vistos.append(a))
    return vistos


def test_puente_emite_cada_emocion_del_contrato(qapp):
    b = RobotBridge()
    vistos = _capturar(b.emocion)
    for nombre in CONTRATO["emociones"]:
        assert b.poner_emocion(nombre, 0.5) is True
    assert vistos == [(n, 0.5) for n in CONTRATO["emociones"]]
    vistos.clear()
    assert b.poner_emocion("risa") and b.poner_emocion("risa", 0) and b.poner_emocion("risa", 1)
    assert vistos == [("risa", 1.0), ("risa", 0.0), ("risa", 1.0)]


@pytest.mark.parametrize("nombre", ["feliz", "neutra", "Felicidad", "", "timidez", None, 3, b"risa"])
def test_puente_rechaza_nombres_fuera_del_contrato(qapp, nombre):
    b = RobotBridge()
    vistos = _capturar(b.emocion)
    assert b.poner_emocion(nombre, 1.0) is False
    assert vistos == []


@pytest.mark.parametrize("intensidad", [-0.01, 1.01, 5, float("nan"), float("inf"), "0.5", None, True, [1]])
def test_puente_rechaza_intensidad_fuera_de_rango_sin_acotarla(qapp, intensidad):
    b = RobotBridge()
    vistos = _capturar(b.emocion)
    assert b.poner_emocion("felicidad", intensidad) is False
    assert vistos == []


# ── (b) runtime: respuesta, avisos externos y avisos proactivos ──────────
class _Vm(QObject):
    stateChanged = Signal(str)


class _Chat(QObject):
    userTurn = Signal(str)
    assistantToken = Signal(str)
    assistantEnd = Signal(str, str, str)
    cerebroChanged = Signal(str)
    toolStarted = Signal(str)
    errorTurn = Signal(str)

    def __init__(self):
        super().__init__()
        self.enviados: list[str] = []
        self.busy = False

    def send(self, texto, calidad=None):
        self.calidades = [*getattr(self, "calidades", []), calidad]
        self.enviados.append(texto)

    def cancel(self):
        pass


class _Voz(QObject):
    audio = Signal(float, list)
    micStateChanged = Signal(str)
    boca = Signal(float, float)
    transcribed = Signal(str)
    notice = Signal(str)
    listenNotice = Signal(str)

    def __init__(self):
        super().__init__()
        self.micState = "inactive"
        self.llamadas: list = []
        self._emocion = ""

    def set_busy_check(self, _fn):
        pass

    def stop_speech(self):
        pass

    def poner_emocion(self, nombre):
        self._emocion = nombre

    def speak(self, texto):
        self.llamadas.append((texto, self._emocion))
        self._emocion = ""

    def shutdown(self):
        pass


class _ManosLibres(QObject):
    orden = Signal(str)
    atento = Signal()
    nivel = Signal(float)
    aviso = Signal(str)

    def __init__(self):
        super().__init__()
        self.terminadas = 0

    def respuesta_terminada(self):
        self.terminadas += 1

    def __getattr__(self, _nombre):          # el resto de la API no interesa aquí
        return lambda *a, **k: None


@pytest.fixture
def montaje(qapp):
    b, chat, voz, manos = RobotBridge(), _Chat(), _Voz(), _ManosLibres()
    ordenes: list[str] = []

    def orden_de_voz(texto):
        ordenes.append(texto)
        return "Listo, ahora hablo con la voz de Dalia." if "voz" in texto else None

    rt = RobotRuntime(b, _Vm(), chat, voz, alternar_chat=lambda: None, cerrar_chat=lambda: None,
                      voz_activada=lambda: True, manos_libres=manos, orden_de_voz=orden_de_voz)
    return rt, b, chat, voz, manos, ordenes


def test_respuesta_con_etiqueta_de_claude_gesto_texto_limpio_y_prosodia(montaje):
    _rt, b, chat, voz, _m, _o = montaje
    emociones, fines = _capturar(b.emocion), _capturar(b.finRespuesta)
    emocion.registrar("entusiasmo")                     # lo que deja el cliente de Claude
    chat.assistantEnd.emit("¡Tenemos el contrato!", "", "chat")
    assert fines == [("¡Tenemos el contrato!",)]
    assert emociones == [("entusiasmo", 1.0)]
    assert voz.llamadas == [("¡Tenemos el contrato!", "entusiasmo")]


def test_respuesta_con_etiqueta_en_el_texto_no_se_muestra_ni_se_habla(montaje):
    _rt, b, chat, voz, _m, _o = montaje
    emociones, fines = _capturar(b.emocion), _capturar(b.finRespuesta)
    chat.assistantEnd.emit("[emocion:feliz] Hola, señor.", "", "chat")
    assert fines == [("Hola, señor.",)]
    assert emociones == [("felicidad", 1.0)]
    assert voz.llamadas == [("Hola, señor.", "felicidad")]


def test_respuesta_de_ollama_usa_las_reglas_y_la_neutra_no_hace_gesto(montaje):
    _rt, b, chat, voz, _m, _o = montaje
    emociones = _capturar(b.emocion)
    chat.assistantEnd.emit("Lo siento, no pude encontrarlo.", "", "chat")
    chat.assistantEnd.emit("Son las cinco y diez.", "", "chat")
    assert emociones == [("tristeza", 0.7)]
    assert voz.llamadas == [("Lo siento, no pude encontrarlo.", "tristeza"), ("Son las cinco y diez.", "")]


def test_salida_de_herramienta_hace_gesto_pero_no_se_habla(montaje):
    _rt, b, chat, voz, _m, _o = montaje
    emociones = _capturar(b.emocion)
    chat.assistantEnd.emit("Listo, abrí Firefox.", "", "tool")
    assert emociones == [("felicidad", 0.7)]
    assert voz.llamadas == []


def test_aviso_externo_con_emocion_hace_gesto_y_prosodia(montaje):
    rt, b, _chat, voz, _m, _o = montaje
    emociones = _capturar(b.emocion)
    rt._decir_aviso("Terminó la compilación", "felicidad")  # noqa: SLF001
    rt._decir_aviso("Sin emoción", "")  # noqa: SLF001
    assert emociones == [("felicidad", 1.0)]
    assert voz.llamadas == [("Terminó la compilación", "felicidad"), ("Sin emoción", "")]
    # La señal pública que dejó la Fase 9 llega al puente, y un nombre raro se rechaza allí.
    rt.avisoEmocion.emit("sorpresa")
    rt.avisoEmocion.emit("inventada")
    assert emociones[1:] == [("sorpresa", 1.0)]


def test_aviso_proactivo_siempre_hace_gesto(montaje, monkeypatch):
    rt, b, _chat, voz, _m, _o = montaje
    from jarvis_local.tools import notify
    monkeypatch.setattr(notify, "send_notification", lambda *a, **k: None)
    emociones, mensajes = _capturar(b.emocion), _capturar(b.mensaje)
    rt._avisar_recordatorio("Reunión con el equipo en diez minutos")  # noqa: SLF001
    rt._avisar_recordatorio("Lo siento, falló el CI de main")  # noqa: SLF001
    rt._avisar_visual("Llevas dos horas sin pausa")  # noqa: SLF001
    assert emociones == [
        (runtime_mod.EMOCION_DE_AVISO, runtime_mod.INTENSIDAD_DE_AVISO),
        ("tristeza", runtime_mod.INTENSIDAD_DE_AVISO),
        (runtime_mod.EMOCION_DE_AVISO, runtime_mod.INTENSIDAD_DE_AVISO),
    ]
    assert [m[0] for m in mensajes] == ["aviso"] * 3
    assert voz.llamadas == [("Reunión con el equipo en diez minutos", "curiosidad"),
                            ("Lo siento, falló el CI de main", "tristeza")], "el visual no habla"


def test_servicio_proactivo_real_conectado_hace_gesto(montaje, monkeypatch):
    rt, b, _chat, voz, _m, _o = montaje
    from jarvis_local.proactivo import ServicioProactivo, cargar_config
    from jarvis_local.tools import reminders
    monkeypatch.setattr(reminders, "_notify_hook", None)
    srv = ServicioProactivo(hablar=lambda _t: None, visual=lambda _t: None,
                            config=cargar_config({"enabled": False}), reglas=[], ocupado=lambda: None)
    rt.instalar_proactivo(srv)
    emociones = _capturar(b.emocion)
    srv.hablar("Tienes una reunión en cinco minutos")
    assert emociones == [(runtime_mod.EMOCION_DE_AVISO, runtime_mod.INTENSIDAD_DE_AVISO)]
    assert voz.llamadas == [("Tienes una reunión en cinco minutos", "curiosidad")]


def test_voz_sin_poner_emocion_sigue_funcionando(qapp):
    class _VozVieja(_Voz):
        poner_emocion = None

    b, chat, voz = RobotBridge(), _Chat(), _VozVieja()
    rt = RobotRuntime(b, _Vm(), chat, voz, alternar_chat=lambda: None, cerrar_chat=lambda: None,
                      voz_activada=lambda: True, orden_de_voz=lambda _t: None)
    chat.assistantEnd.emit("Listo.", "", "chat")
    assert voz.llamadas == [("Listo.", "")]
    assert rt.voice is voz


# ── (d) "cambia tu voz": por texto y por manos libres, sin pasar por el modelo ──
def test_orden_de_voz_escrita_no_llega_al_modelo(montaje):
    _rt, b, chat, voz, _m, ordenes = montaje
    mensajes = _capturar(b.mensaje)
    b.enviar("cambia tu voz a dalia")
    assert ordenes == ["cambia tu voz a dalia"]
    assert chat.enviados == []
    assert mensajes == [("usuario", "cambia tu voz a dalia"),
                        ("jarvis", "Listo, ahora hablo con la voz de Dalia.")]
    assert voz.llamadas == [("Listo, ahora hablo con la voz de Dalia.", "felicidad")]


def test_orden_de_voz_por_manos_libres_reanuda_la_escucha(montaje):
    _rt, _b, chat, voz, manos, _o = montaje
    manos.orden.emit("cambia tu voz")
    assert chat.enviados == []
    assert manos.terminadas == 1
    assert len(voz.llamadas) == 1


def test_lo_que_no_es_orden_de_voz_va_al_chat_y_un_fallo_no_lo_impide(montaje):
    rt, b, chat, _voz, _m, _o = montaje
    b.enviar("qué hora es")
    assert chat.enviados == ["qué hora es"]

    def _rota(_texto):
        raise RuntimeError("boom")

    rt._orden_de_voz = _rota  # noqa: SLF001
    b.enviar("cambia tu voz")
    assert chat.enviados == ["qué hora es", "cambia tu voz"]


# ── (c) prosodia ─────────────────────────────────────────────────────────
def test_hay_prosodia_para_cada_emocion_del_contrato():
    assert set(tts.PROSODIA) == set(CONTRATO["emociones"])


def test_prosodia_neutra_es_la_de_siempre(monkeypatch):
    monkeypatch.setattr(tts, "_EDGE_RATE", "+10%")
    monkeypatch.setattr(tts, "_EDGE_VOLUME", "+0%")
    monkeypatch.setattr(tts, "_rate_wpm", 175)
    monkeypatch.setattr(tts, "_volume_float", 0.8)
    assert tts.prosodia_edge() == {"rate": "+10%", "volume": "+0%", "pitch": "+0Hz"}
    assert tts.prosodia_piper() == {"length_scale": 1.0, "volume": 0.8}
    with tts.con_emocion("inventada"):
        assert tts.prosodia_edge()["pitch"] == "+0Hz"
    with tts.con_emocion(None):
        assert tts.prosodia_edge()["rate"] == "+10%"


def test_prosodia_edge_se_suma_a_lo_configurado(monkeypatch):
    monkeypatch.setattr(tts, "_EDGE_RATE", "+10%")
    monkeypatch.setattr(tts, "_EDGE_VOLUME", "+0%")
    with tts.con_emocion("entusiasmo"):
        assert tts.prosodia_edge() == {"rate": "+22%", "volume": "+5%", "pitch": "+20Hz"}
    with tts.con_emocion("tristeza"):
        assert tts.prosodia_edge() == {"rate": "-4%", "volume": "-10%", "pitch": "-18Hz"}
    assert tts.prosodia_edge()["pitch"] == "+0Hz", "al salir vuelve a neutra"


def test_prosodia_piper_por_emocion(monkeypatch):
    monkeypatch.setattr(tts, "_rate_wpm", 175)
    monkeypatch.setattr(tts, "_volume_float", 1.0)
    with tts.con_emocion("sueno"):
        lento = tts.prosodia_piper()
    with tts.con_emocion("entusiasmo"):
        rapido = tts.prosodia_piper()
    assert lento == {"length_scale": pytest.approx(1.22), "volume": 1.0, "noise_scale": 0.45}
    assert rapido["length_scale"] < 1.0 < lento["length_scale"]
    assert rapido["noise_scale"] > lento["noise_scale"]


def test_piper_acepta_la_prosodia_de_cada_emocion():
    piper = pytest.importorskip("piper")
    for nombre in tts.PROSODIA:
        with tts.con_emocion(nombre):
            cfg = piper.SynthesisConfig(**tts.prosodia_piper())
        assert cfg.length_scale > 0 and 0 < cfg.noise_scale < 1.5


def test_edge_tts_acepta_la_prosodia_de_cada_emocion(monkeypatch):
    """`Communicate` valida rate/volume/pitch al construirse: un formato malo lanza."""
    edge_tts = pytest.importorskip("edge_tts")
    for base in ("+0%", "+35%", "-20%"):
        monkeypatch.setattr(tts, "_EDGE_RATE", base)
        for nombre in ("", *tts.PROSODIA):
            with tts.con_emocion(nombre):
                edge_tts.Communicate("hola", "es-MX-JorgeNeural", **tts.prosodia_edge())


def test_la_sintesis_edge_recibe_la_prosodia_de_la_emocion(monkeypatch):
    edge_tts = pytest.importorskip("edge_tts")
    vistos: list[dict] = []

    class _Communicate:
        def __init__(self, text, voice, **kw):
            vistos.append({"voice": voice, **kw})

        async def stream(self):
            yield {"type": "audio", "data": b"mp3"}

    monkeypatch.setattr(edge_tts, "Communicate", _Communicate)
    monkeypatch.setattr(tts, "_EDGE_RATE", "+0%")
    monkeypatch.setattr(tts, "_EDGE_VOLUME", "+0%")
    monkeypatch.setattr(tts, "_EDGE_VOICE", "es-MX-JorgeNeural")
    assert asyncio.run(tts._edge_generate_async("hola")) == b"mp3"  # noqa: SLF001
    with tts.con_emocion("sorpresa"):
        assert tts._run_async(tts._edge_generate_async("hola")) == b"mp3"  # noqa: SLF001
    assert vistos == [
        {"voice": "es-MX-JorgeNeural", "rate": "+0%", "volume": "+0%", "pitch": "+0Hz"},
        {"voice": "es-MX-JorgeNeural", "rate": "+8%", "volume": "+5%", "pitch": "+30Hz"},
    ]


def test_la_cache_de_audio_distingue_emociones_y_conserva_la_clave_neutra(monkeypatch):
    import hashlib
    monkeypatch.setattr(tts, "_EDGE_RATE", "+10%")
    monkeypatch.setattr(tts, "_EDGE_VOLUME", "+0%")
    monkeypatch.setattr(tts, "_EDGE_VOICE", "es-MX-JorgeNeural")
    neutra = tts._cache_path("hola")  # noqa: SLF001
    # Clave de antes de la Fase 4: el audio ya guardado sigue valiendo.
    vieja = hashlib.sha1(b"es-MX-JorgeNeural|+10%|+0%|hola").hexdigest() + ".mp3"
    assert neutra.name == vieja
    rutas = {neutra}
    for nombre in tts.PROSODIA:
        with tts.con_emocion(nombre):
            rutas.add(tts._cache_path("hola"))  # noqa: SLF001
    assert len(rutas) == len(tts.PROSODIA) + 1


def test_voice_service_lleva_la_emocion_al_hilo_que_sintetiza(qapp, monkeypatch):
    from jarvis_local.ui.hud.viewmodel import ViewModel
    from jarvis_local.ui.hud.voice_service import VoiceService

    monkeypatch.setitem(sys.modules, "sounddevice", types.ModuleType("sounddevice"))
    monkeypatch.setattr(tts, "_EDGE_RATE", "+0%")
    v = VoiceService(ViewModel())
    vistos: list = []

    def _resolver(texto):
        vistos.append((texto, threading.current_thread().name, tts.prosodia_edge()["pitch"]))
        return None, 0

    monkeypatch.setattr(v, "_resolve_samples", _resolver)
    v.poner_emocion("tristeza")
    v.speak("lo siento")
    v.speak("ya neutra")                               # la emoción se gastó en la anterior
    for hilo in [h for h in threading.enumerate() if h.name == "tts"]:
        hilo.join(timeout=5)
    assert sorted(vistos) == [("lo siento", "tts", "-18Hz"), ("ya neutra", "tts", "+0Hz")]
    assert tts.prosodia_edge()["pitch"] == "+0Hz", "el hilo de Qt no queda con emoción"


# ── (d) voces elegibles ──────────────────────────────────────────────────
class _Tts:
    """Doble de `tts` para `manejar_texto`: no toca el módulo real ni el config del repo."""

    def __init__(self, actual="jorge", error=None):
        self.actual, self.error, self.elegidas = actual, error, []

    def voz_actual(self):
        return self.actual

    def elegir_voz(self, nombre, *, guardar=True, ruta_config=None):
        clave = voces.normalizar_voz(nombre)
        if clave is None:
            raise voces.VozDesconocida(f"No tengo la voz «{nombre}».")
        self.actual = clave
        self.elegidas.append((clave, ruta_config))
        if self.error:
            raise self.error
        return clave


def test_catalogo_de_voces_valido():
    assert voces.VOZ_POR_DEFECTO in voces.VOCES and len(voces.VOCES) >= 4
    for nombre, (edge, descripcion) in voces.VOCES.items():
        assert nombre == nombre.lower() and nombre.isalpha()
        assert tts._is_valid_edge_voice(edge) and edge.startswith("es-")  # noqa: SLF001
        assert descripcion
        assert voces.nombre_de_voz_edge(edge) == nombre
    assert voces.normalizar_voz(" Salomé ") == "salome"
    for malo in ("/home/alguien/voz.onnx", "../voz", "es-MX-JorgeNeural", "", None, 3):
        assert voces.normalizar_voz(malo) is None
    with pytest.raises(voces.VozDesconocida):
        voces.voz_edge("darth vader")


CONFIG_DE_PRUEBA = """# comentario de cabecera
voice:
  tts_voice: es-MX-JorgeNeural   # voz de Edge
  voz: jorge   # nombre corto
  tts_rate: 190
claude:
  emocion: true
  voz: no-tocar
"""


def test_guardar_voz_cambia_solo_su_linea(tmp_path):
    ruta = tmp_path / "config.yaml"
    ruta.write_text(CONFIG_DE_PRUEBA, encoding="utf-8")
    voces.guardar_voz("Dalia", ruta)
    assert ruta.read_text(encoding="utf-8") == CONFIG_DE_PRUEBA.replace(
        "  voz: jorge   # nombre corto", "  voz: dalia")
    import yaml
    datos = yaml.safe_load(ruta.read_text(encoding="utf-8"))
    assert datos["voice"] == {"tts_voice": "es-MX-JorgeNeural", "voz": "dalia", "tts_rate": 190}
    assert datos["claude"]["voz"] == "no-tocar"
    assert list(tmp_path.iterdir()) == [ruta], "sin temporales olvidados"


def test_guardar_voz_la_anade_si_falta_y_rechaza_lo_que_no_es_del_catalogo(tmp_path):
    import yaml
    ruta = tmp_path / "config.yaml"
    ruta.write_text("voice:\n  tts_rate: 190\nclaude:\n  emocion: true\n", encoding="utf-8")
    voces.guardar_voz("gonzalo", ruta)
    assert yaml.safe_load(ruta.read_text(encoding="utf-8")) == {
        "voice": {"voz": "gonzalo", "tts_rate": 190}, "claude": {"emocion": True}}

    sin_bloque = tmp_path / "otro.yaml"
    sin_bloque.write_text("claude:\n  emocion: true", encoding="utf-8")
    voces.guardar_voz("elvira", sin_bloque)
    assert yaml.safe_load(sin_bloque.read_text(encoding="utf-8"))["voice"] == {"voz": "elvira"}

    antes = ruta.read_text(encoding="utf-8")
    for malo in ("/home/alguien/mi_voz.wav", "voz: x\nclaude: {}", "inventada"):
        with pytest.raises(voces.VozDesconocida):
            voces.guardar_voz(malo, ruta)
    assert ruta.read_text(encoding="utf-8") == antes


def test_elegir_voz_cambia_en_caliente_y_persiste(tmp_path, monkeypatch):
    ruta = tmp_path / "config.yaml"
    ruta.write_text("voice:\n  voz: jorge\n", encoding="utf-8")
    monkeypatch.setattr(tts, "_EDGE_VOICE", "es-MX-JorgeNeural")
    assert tts.voz_actual() == "jorge"
    assert tts.elegir_voz("Salomé", ruta_config=ruta) == "salome"
    assert tts._EDGE_VOICE == "es-CO-SalomeNeural"  # noqa: SLF001
    assert tts.get_voice_state()["voz"] == "salome"
    assert ruta.read_text(encoding="utf-8") == "voice:\n  voz: salome\n"
    with pytest.raises(voces.VozDesconocida):
        tts.elegir_voz("/tmp/voz.onnx", ruta_config=ruta)
    assert tts._EDGE_VOICE == "es-CO-SalomeNeural"  # noqa: SLF001
    assert ruta.read_text(encoding="utf-8") == "voice:\n  voz: salome\n"


def test_cambia_tu_voz_en_lenguaje_natural(tmp_path):
    ruta = tmp_path / "config.yaml"
    t = _Tts("jorge")
    assert "Dalia" in voces.manejar_texto("Cambia tu voz a Dalia", tts=t, ruta_config=ruta)
    assert "Gonzalo" in voces.manejar_texto("pon la voz de gonzalo, por favor", tts=t, ruta_config=ruta)
    assert "Tomás" in voces.manejar_texto("cambia tu voz", tts=t, ruta_config=ruta)      # la siguiente
    assert "Dalia" in voces.manejar_texto("quiero una voz de mujer", tts=t, ruta_config=ruta)
    assert "Jorge" in voces.manejar_texto("usa una voz de hombre", tts=t, ruta_config=ruta)
    assert t.elegidas == [("dalia", ruta), ("gonzalo", ruta), ("tomas", ruta), ("dalia", ruta), ("jorge", ruta)]


def test_voz_que_no_existe_lista_las_que_hay_y_no_cambia_nada():
    t = _Tts("jorge")
    respuesta = voces.manejar_texto("cambia tu voz a darth", tts=t)
    assert "darth" in respuesta and "Dalia" in respuesta
    assert t.elegidas == []
    lista = voces.manejar_texto("¿Qué voces tienes?", tts=t)
    assert all(desc in lista for _edge, desc in voces.VOCES.values())


@pytest.mark.parametrize("texto", [
    "sube la voz", "baja el volumen de tu voz", "pon la voz más rápida", "qué hora es",
    "cuéntame de la voz humana", "", "abre el navegador",
])
def test_lo_que_no_es_cambio_de_voz_se_deja_pasar(texto):
    t = _Tts("jorge")
    assert voces.manejar_texto(texto, tts=t) is None
    assert t.elegidas == []


def test_si_no_se_puede_guardar_se_dice_la_verdad():
    t = _Tts("jorge", error=PermissionError(13, "Permiso denegado"))
    respuesta = voces.manejar_texto("cambia tu voz a elvira", tts=t)
    assert "no pude guardarla" in respuesta and "Permiso denegado" in respuesta


def test_clonar_voz_es_un_limite_documentado_con_error_accionable():
    with pytest.raises(voces.ClonacionNoDisponible) as e:
        voces.clonar_voz("/tmp/muestra.wav")
    for clave in ("XTTS", "OpenVoice", "GPU"):
        assert clave in str(e.value)
    t = _Tts("jorge")
    for texto in ("clona mi voz", "quiero que imites la voz de mi papá", "habla con mi voz clonada"):
        assert voces.manejar_texto(texto, tts=t) == voces.MENSAJE_CLONACION
    assert t.elegidas == []


def test_config_del_repo_tiene_voz_del_catalogo_y_sin_rutas():
    import yaml
    datos = yaml.safe_load((RAIZ / "config.yaml").read_text(encoding="utf-8"))
    assert datos["voice"]["voz"] in voces.VOCES
    assert "/" not in str(datos["voice"]["voz"])
    assert datos["claude"]["emocion"] is True
