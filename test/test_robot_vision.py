"""Visión de pantalla bajo demanda: VisionClaude, payload con imagen, parser y herramienta."""
from __future__ import annotations

import base64
import io

import pytest
from PIL import Image

from jarvis_local.intent.parser import parse_intent
from jarvis_local.ollama_client.claude import ClaudeClient, ClaudeError
from jarvis_local.safety.policy import ActionStatus
from jarvis_local.tools.catalog import by_name
from jarvis_local.ui.robot import vision
from jarvis_local.ui.robot.vision import (
    VisionClaude,
    VisionDesactivada,
    VisionNoDisponible,
    obtener_vision,
    preparar_imagen,
)


def _png(w: int, h: int) -> bytes:
    buf = io.BytesIO()
    Image.new("RGBA", (w, h), (10, 20, 30, 255)).save(buf, format="PNG")
    return buf.getvalue()


class ClienteFalso:
    def __init__(self, respuesta: str = "Veo una terminal.", error: Exception | None = None):
        self.respuesta, self.error, self.llamadas = respuesta, error, []

    def preguntar_con_imagen(self, imagen_b64, media_type, pregunta, sistema):
        self.llamadas.append((imagen_b64, media_type, pregunta, sistema))
        if self.error:
            raise self.error
        return self.respuesta


# ── preparar_imagen ──────────────────────────────────────────────────────────

def test_reescala_si_el_lado_largo_supera_1568():
    b64, media = preparar_imagen(_png(3136, 1000))
    img = Image.open(io.BytesIO(base64.b64decode(b64)))
    assert media == "image/jpeg" and img.format == "JPEG"
    assert max(img.size) <= 1568 and img.size[0] == 1568


def test_no_reescala_si_ya_cabe():
    b64, _ = preparar_imagen(_png(1366, 768))
    assert Image.open(io.BytesIO(base64.b64decode(b64))).size == (1366, 768)


# ── VisionClaude ─────────────────────────────────────────────────────────────

def test_describir_envia_imagen_y_pregunta_con_sistema():
    cliente = ClienteFalso()
    texto = VisionClaude(cliente, lambda: _png(100, 50)).describir("¿qué error es?")
    assert texto == "Veo una terminal."
    _, media, pregunta, sistema = cliente.llamadas[0]
    assert media == "image/jpeg" and pregunta == "¿qué error es?"
    assert "español" in sistema and "robot" in sistema


def test_pregunta_vacia_usa_la_por_defecto():
    cliente = ClienteFalso()
    VisionClaude(cliente, lambda: _png(10, 10)).describir("  ")
    assert cliente.llamadas[0][2] == vision.PREGUNTA_POR_DEFECTO


def test_fallo_del_portal_es_vision_no_disponible_accionable():
    def captura():
        raise OSError("el portal no respondio")
    with pytest.raises(VisionNoDisponible, match="portal"):
        VisionClaude(ClienteFalso(), captura).describir("hola")


@pytest.mark.parametrize("error,fragmento", [
    (ClaudeError("sin saldo", status=401, tipo="authentication_error"), "api_key"),
    (ClaudeError("Sin conexión con la API de Claude: x"), "Claude"),
])
def test_claude_error_es_vision_no_disponible(error, fragmento):
    with pytest.raises(VisionNoDisponible, match=fragmento):
        VisionClaude(ClienteFalso(error=error), lambda: _png(10, 10)).describir("x")


def test_respuesta_vacia_no_se_inventa():
    with pytest.raises(VisionNoDisponible):
        VisionClaude(ClienteFalso(respuesta="  "), lambda: _png(10, 10)).describir("x")


def test_captura_temporal_se_borra_aunque_falle_la_api(monkeypatch, tmp_path):
    rutas: list[str] = []

    def portal(dest, timeout_s=10):
        rutas.append(dest)
        with open(dest, "wb") as f:
            f.write(_png(20, 20))

    monkeypatch.setattr("jarvis_local.tools.desktop_actions._screenshot_via_portal", portal)
    cliente = ClienteFalso(error=ClaudeError("caído"))
    with pytest.raises(VisionNoDisponible):
        VisionClaude(cliente).describir("x")  # capturador real -> usa el portal falso
    import os
    assert rutas and not os.path.exists(rutas[0])
    assert not os.path.exists(os.path.dirname(rutas[0]))


# ── obtener_vision ───────────────────────────────────────────────────────────

def test_sin_key_es_vision_desactivada(monkeypatch):
    monkeypatch.setattr(ClaudeClient, "desde_config", classmethod(lambda cls: None))
    monkeypatch.setattr("jarvis_local.ollama_client.claude.leer_api_key", lambda: "")
    v = obtener_vision()
    assert isinstance(v, VisionDesactivada)
    with pytest.raises(VisionNoDisponible, match="anthropic.api_key"):
        v.describir("x")


def test_con_cliente_es_vision_claude(monkeypatch):
    monkeypatch.setattr(ClaudeClient, "desde_config",
                        classmethod(lambda cls: ClaudeClient("k", {})))
    assert isinstance(obtener_vision(), VisionClaude)


# ── ClaudeClient.preguntar_con_imagen ────────────────────────────────────────

def test_payload_con_bloque_image_pregunta_y_sin_temperature(monkeypatch):
    c = ClaudeClient("k", {"model": "claude-haiku-5-5"})
    capturado: dict = {}

    def pedir(payload):
        capturado.update(payload)
        return {"content": [{"type": "text", "text": " Una terminal "}]}

    monkeypatch.setattr(c, "_pedir", pedir)
    assert c.preguntar_con_imagen("QUJD", "image/jpeg", "¿qué ves?", "sys") == "Una terminal"
    assert capturado["max_tokens"] == 1024 and "temperature" not in capturado
    assert capturado["thinking"] == {"type": "disabled"} and capturado["system"] == "sys"
    img, txt = capturado["messages"][0]["content"]
    assert img == {"type": "image", "source": {"type": "base64",
                                               "media_type": "image/jpeg", "data": "QUJD"}}
    assert txt == {"type": "text", "text": "¿qué ves?"}


def test_modelo_de_vision_configurable_y_sin_thinking_en_sonnet(monkeypatch):
    c = ClaudeClient("k", {"model": "claude-haiku-5-5", "vision_model": "claude-sonnet-5-5"})
    capturado: dict = {}
    monkeypatch.setattr(c, "_pedir", lambda p: capturado.update(p) or {"content": []})
    c.preguntar_con_imagen("QQ==", "image/jpeg", "x")
    assert capturado["model"] == "claude-sonnet-5-5" and "thinking" not in capturado


# ── Parser ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("frase", [
    "qué ves en mi pantalla", "qué hay en la pantalla", "qué tengo en pantalla",
    "mira mi pantalla", "lee mi pantalla", "revisa lo que tengo en pantalla",
    "explícame lo que hay en mi pantalla", "qué estoy viendo",
])
def test_parser_reconoce_see_screen(frase):
    r = parse_intent(frase)
    assert r.tool == "see_screen" and r.arguments["pregunta"]
    # Es de solo lectura: el chat la despacha por _READ_TOOLS, no por _WRITE_TOOLS.
    assert r.kind == "tool_read"


def test_see_screen_resuelve_en_la_ruta_de_lectura_del_chat():
    from jarvis_local import jarvis as mod
    assert "see_screen" in mod._READ_TOOLS
    assert "see_screen" not in mod._WRITE_TOOLS


@pytest.mark.parametrize("frase,herramienta", [
    ("hazme una captura de pantalla", "screenshot"),
    ("hazme una captura", "screenshot"),
    ("pantallazo", "screenshot"),
    ("sube el brillo de la pantalla", "brightness_up"),
])
def test_parser_no_roba_otras_intenciones(frase, herramienta):
    assert parse_intent(frase).tool == herramienta


def test_pantalla_completa_no_es_see_screen():
    assert parse_intent("qué hay en la pantalla completa").tool != "see_screen"


# ── Herramienta del catálogo ─────────────────────────────────────────────────

class _VisionFalsa:
    def __init__(self, texto="", error=None):
        self.texto, self.error, self.pregunta = texto, error, None

    def describir(self, pregunta):
        self.pregunta = pregunta
        if self.error:
            raise self.error
        return self.texto


def test_herramienta_ver_pantalla_ok(monkeypatch):
    falsa = _VisionFalsa("Un editor con código.")
    monkeypatch.setattr(vision, "obtener_vision", lambda: falsa)
    plan = by_name("ver_pantalla").run(pregunta="¿qué es?")
    assert plan.status == ActionStatus.EXECUTED and plan.result == "Un editor con código."
    assert falsa.pregunta == "¿qué es?"


def test_herramienta_ver_pantalla_error_legible(monkeypatch):
    monkeypatch.setattr(vision, "obtener_vision",
                        lambda: _VisionFalsa(error=VisionNoDisponible("configura la key")))
    plan = by_name("ver_pantalla").run()
    assert plan.status == ActionStatus.ERROR and "configura la key" in plan.error
