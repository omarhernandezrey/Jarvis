"""Fase 7: zona señalada (bbox, recorte, tarjeta) y visión continua (cambio, presupuesto)."""
from __future__ import annotations

import io
import random

import pytest
from PIL import Image

from jarvis_local.ui.robot import vision, vision_continua, zona
from jarvis_local.ui.robot.tarjeta_validar import MAX_IMAGEN, validar_tarjeta
from jarvis_local.ui.robot.vision import VisionClaude
from jarvis_local.ui.robot.vision_continua import VisionContinua, cargar_config
from jarvis_local.ui.robot.zona import Zona, extraer_zona, validar_bbox
from test.test_robot_runtime import montaje  # noqa: F401


def _png(color=(10, 20, 30), size=(1920, 1080), ruido=False) -> bytes:
    img = Image.new("RGB", size, color)
    if ruido:  # incompresible: obliga a bajar calidad/lado para caber en el tope
        rnd = random.Random(1)
        img.putdata([(rnd.randrange(256), rnd.randrange(256), rnd.randrange(256))
                     for _ in range(size[0] * size[1])])
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


# ── bbox ─────────────────────────────────────────────────────────────────────

def test_bbox_valido():
    assert validar_bbox([0.1, 0.2, 0.5, 0.6]) == Zona(0.1, 0.2, 0.5, 0.6)


def test_bbox_se_acota_si_se_pasa_un_poco():
    assert validar_bbox([-0.05, 0.0, 1.05, 0.5]) == Zona(0.0, 0.0, 1.0, 0.5)


@pytest.mark.parametrize("malo", [
    [0.1, 0.2, 0.5], [0.1, 0.2, 0.5, 0.6, 0.7], "0.1,0.2,0.5,0.6", None,
    [0.5, 0.2, 0.1, 0.6],            # x invertida
    [0.1, 0.2, 0.1, 0.6],            # ancho cero
    [0.1, 0.2, 0.105, 0.6],          # demasiado fina
    [100, 200, 500, 600],            # píxeles, no fracciones
    [0.1, 0.2, float("nan"), 0.6], [0.1, 0.2, float("inf"), 0.6],
    [True, 0.2, 0.5, 0.6], ["0.1", 0.2, 0.5, 0.6],
])
def test_bbox_invalido(malo):
    assert validar_bbox(malo) is None


def test_extraer_zona_quita_la_etiqueta():
    texto, z = extraer_zona("Hay un error rojo.\n[zona: 0.1, 0.2, 0.5, 0.6]")
    assert texto == "Hay un error rojo." and z == Zona(0.1, 0.2, 0.5, 0.6)


def test_extraer_zona_invalida_conserva_el_texto():
    texto, z = extraer_zona("Mira esto. [zona: 100,200,500,600]")
    assert texto == "Mira esto." and z is None
    assert extraer_zona("sin etiqueta") == ("sin etiqueta", None)
    assert extraer_zona("x [zona: __import__('os')]")[1] is None
    assert extraer_zona("x [zona: a,b,c,d]")[1] is None


# ── recorte y resalte ────────────────────────────────────────────────────────

def test_recorta_y_resalta_con_imagen_sintetica():
    url = zona.recortar_y_resaltar(_png(), Zona(0.25, 0.25, 0.5, 0.5))
    assert url.startswith("data:image/jpeg;base64,") and len(url) <= MAX_IMAGEN
    import base64
    img = Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1]))).convert("RGB")
    # Recorte ~ zona + margen, mucho menor que la captura; y hay rojo del marco.
    assert img.size[0] < 1920 * 0.4 and img.size[1] < 1080 * 0.4
    crudo = img.tobytes()
    rojo = sum(1 for i in range(0, len(crudo), 3)
               if crudo[i] > 200 and crudo[i + 1] < 120 and crudo[i + 2] < 120)
    assert rojo > 20


def test_el_recorte_respeta_el_tope_con_imagen_ruidosa():
    url = zona.recortar_y_resaltar(_png(ruido=True, size=(1200, 800)), Zona(0.0, 0.0, 1.0, 1.0))
    assert len(url) <= MAX_IMAGEN


def test_tarjeta_zona_es_una_tarjeta_imagen_valida():
    t = zona.tarjeta_zona(_png(), Zona(0.1, 0.1, 0.4, 0.4))
    assert t is not None and t["tipo"] == "imagen" and validar_tarjeta(t) == t


def test_tarjeta_zona_con_imagen_corrupta_es_none():
    assert zona.tarjeta_zona(b"no es una imagen", Zona(0.1, 0.1, 0.4, 0.4)) is None


def test_mirada_hacia_el_lado_de_la_zona():
    assert zona.mirada_hacia(Zona(0.8, 0.0, 1.0, 0.2)) == (0.8, -0.8)
    assert zona.mirada_hacia(Zona(0.4, 0.4, 0.6, 0.6)) == (0.0, 0.0)


# ── VisionClaude + gancho de zona ────────────────────────────────────────────

class _Cliente:
    def __init__(self, respuesta):
        self.respuesta, self.llamadas = respuesta, 0

    def preguntar_con_imagen(self, imagen, media, pregunta, sistema):
        self.llamadas += 1
        return self.respuesta


@pytest.fixture
def hook(monkeypatch):
    recibidos: list = []
    monkeypatch.setattr(vision, "_zona_hook", lambda z, d: recibidos.append((z, d)))
    return recibidos


def test_describir_devuelve_texto_limpio_y_avisa_la_zona(hook):
    v = VisionClaude(_Cliente("Un error.\n[zona: 0.1,0.2,0.5,0.6]"), lambda: _png())
    assert v.describir("¿qué error?") == "Un error."
    assert len(hook) == 1 and hook[0][0] == Zona(0.1, 0.2, 0.5, 0.6)


def test_bbox_malo_no_avisa_pero_responde(hook):
    v = VisionClaude(_Cliente("Un error. [zona: 9,9,9,9]"), lambda: _png())
    assert v.describir("x") == "Un error." and hook == []


def test_un_gancho_roto_no_tumba_la_lectura(monkeypatch):
    def roto(z, d):
        raise RuntimeError("boom")
    monkeypatch.setattr(vision, "_zona_hook", roto)
    assert VisionClaude(_Cliente("ok [zona: 0.1,0.1,0.5,0.5]"), lambda: _png()).describir("x") == "ok"


def test_el_sistema_pide_la_zona():
    assert "[zona:" in vision.SISTEMA


# ── visión continua ──────────────────────────────────────────────────────────

class _Vision:
    def __init__(self):
        self.llamadas = []

    def describir_datos(self, datos, pregunta, señalar=True):
        self.llamadas.append(señalar)
        return "algo cambió"


def _continua(capturas, excedido=lambda: "", vis=None, recibidas=None):
    it = iter(capturas)
    return VisionContinua(vis or _Vision(), lambda: next(it), intervalo=30,
                          presupuesto_excedido=excedido,
                          al_describir=(recibidas.append if recibidas is not None else None),
                          esperar=lambda _s: True)


def _mitades(izq, der) -> bytes:
    img = Image.new("RGB", (64, 64), izq)
    img.paste(Image.new("RGB", (32, 64), der), (32, 0))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_no_pregunta_a_claude_si_la_pantalla_no_cambio():
    a = _mitades((0, 0, 0), (255, 255, 255))
    vis, got = _Vision(), []
    c = _continua([a, a, a], vis=vis, recibidas=got)
    assert [c.tick(), c.tick(), c.tick()] == [True, False, False]  # la 1ª siempre se mira
    assert len(vis.llamadas) == 1 and got == ["algo cambió"]
    assert vis.llamadas == [False]  # la continua no señala zonas


def test_pregunta_de_nuevo_cuando_cambia():
    vis = _Vision()
    c = _continua([_mitades((0, 0, 0), (255, 255, 255)), _mitades((255, 255, 255), (0, 0, 0))],
                  vis=vis)
    assert c.tick() and c.tick() and len(vis.llamadas) == 2


def test_un_cambio_minimo_no_cuenta():
    base = Image.new("RGB", (64, 64), (0, 0, 0))
    base.paste(Image.new("RGB", (32, 64), (255, 255, 255)), (32, 0))
    leve = base.copy()
    leve.putpixel((1, 1), (255, 255, 255))
    datos = []
    for img in (base, leve):
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        datos.append(buf.getvalue())
    c = _continua(datos)
    assert c.tick() and not c.tick()


def test_presupuesto_agotado_detiene_sin_capturar():
    capturas = []

    def capturador():
        capturas.append(1)
        return _png()

    vis = _Vision()
    c = VisionContinua(vis, capturador, intervalo=30, presupuesto_excedido=lambda: "diario",
                       esperar=lambda _s: True)
    assert c.tick() is False
    assert capturas == [] and vis.llamadas == [] and c.detenida_por == "presupuesto"


def test_el_bucle_termina_al_agotarse_el_presupuesto():
    estados = iter(["", "", "diario"])
    vis = _Vision()
    c = VisionContinua(vis, lambda: _mitades((0, 0, 0), (255, 255, 255)), intervalo=5,
                       presupuesto_excedido=lambda: next(estados), esperar=lambda _s: False)
    c._bucle()  # noqa: SLF001 — sin hilo: termina solo
    assert c.detenida_por == "presupuesto" and len(vis.llamadas) == 1


def test_fallo_de_captura_o_de_claude_no_lanza():
    def mal():
        raise OSError("sin portal")
    assert _continua([], vis=_Vision()).tick() is False  # StopIteration del iterador vacío
    c = VisionContinua(_Vision(), mal, intervalo=5, presupuesto_excedido=lambda: "",
                       esperar=lambda _s: True)
    assert c.tick() is False

    class Roto:
        def describir_datos(self, *a, **k):
            raise RuntimeError("red")
    assert _continua([_png()], vis=Roto()).tick() is False


# ── config ───────────────────────────────────────────────────────────────────

def test_continua_desactivada_por_defecto():
    assert cargar_config(None)["continua"] is False
    assert cargar_config({})["continua"] is False
    assert cargar_config({"continua": "true"})["continua"] is False  # solo un true real


def test_intervalo_con_minimo_y_valores_raros():
    assert cargar_config({"continua": True, "continua_intervalo_s": 1})["intervalo"] == 5
    assert cargar_config({"continua_intervalo_s": "x"})["intervalo"] == vision_continua.INTERVALO_DEFECTO_S
    assert cargar_config({"continua_intervalo_s": 60})["intervalo"] == 60


def test_config_yaml_trae_continua_apagada():
    from jarvis_local.config import get_config
    cfg = get_config().get("vision") or {}
    assert cfg.get("continua") is False


# ── cableado del runtime (Fase 7) ────────────────────────────────────────────

def test_runtime_zona_senalada_emite_tarjeta_y_mirada(montaje, monkeypatch):  # noqa: F811
    rt, bridge, *_ = montaje
    monkeypatch.setattr(vision, "_zona_hook", None)
    mensajes, miradas = [], []
    bridge.mensaje.connect(lambda rol, texto: mensajes.append((rol, texto)))
    bridge.cursor.connect(lambda x, y: miradas.append((x, y)))
    rt.instalar_vision()
    try:
        assert vision._zona_hook is not None
        vision._zona_hook(Zona(0.8, 0.0, 1.0, 0.2), _png())
        assert miradas == [(0.8, -0.8)]
        assert mensajes and mensajes[0][0] == "tarjeta" and '"imagen"' in mensajes[0][1]
    finally:
        rt.cerrar()
    assert vision._zona_hook is None
    assert rt.vision_continua is None  # apagada por defecto
