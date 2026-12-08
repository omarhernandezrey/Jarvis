"""Una PREGUNTA conceptual nunca dispara una acción: la razona el modelo.

Antes, «para qué sirve hibernar el computador» suspendía el equipo y «cómo
calculo el volumen de un cilindro de radio 3» ponía el volumen en 3 %.
"""
import pytest

from jarvis_local import jarvis as J
from jarvis_local.intent.parser import es_pregunta_conceptual, parse_intent

PREGUNTAS = [
    # energía: lo más grave (suspendía / apagaba / reiniciaba)
    "para qué sirve hibernar el computador",
    "cuánto consume suspender el pc toda la noche",
    "qué diferencia hay entre apagar y suspender el computador",
    "por qué se demora tanto en apagar el computador",
    "es malo apagar el computador todas las noches",
    "es malo reiniciar el computador todos los días",
    "por qué mi pc se reinicia solo",
    # volumen / audio
    "cómo calculo el volumen de un cilindro de radio 3 y altura 5",
    "es malo para los oídos escuchar música con el volumen al 100",
    "qué pasa si pongo el volumen en 0",
    "conviene poner el volumen en 50 para dormir",
    "qué significa silenciar un chat",
    # apps / red / archivos
    "explícame cómo abrir un puerto en el router",
    "explicame como abrir un restaurante paso a paso",
    "qué es mejor abrir spotify o youtube para estudiar",
    "por qué whatsapp web se desconecta tanto",
    "es seguro borrar la carpeta temp",
    # lecturas y aclaraciones fuera de lugar
    "si juan es más alto que pedro y pedro más alto que ana, quién es el más bajo",
    "cómo afecta el clima a la batería del celular",
    "qué brillo de pantalla es mejor para no cansar la vista",
    "cuánta batería gasta subir el brillo al máximo",
    "cómo se envía un correo con copia oculta",
    # con muletilla delante
    "oye jarvis, por qué se apaga solo el computador",
]


def _con_signos(frase: str) -> str:
    """«¿Es malo reiniciar…?»: como se escribe en el HUD o el teclado."""
    return f"¿{frase[0].upper()}{frase[1:]}?"


@pytest.mark.parametrize("frase", PREGUNTAS + [_con_signos(f) for f in PREGUNTAS] + [
    "¡Oye! ¿por qué se apaga el computador?",
    '"es malo apagar el pc"',
    "«para qué sirve hibernar el computador»",
])
def test_pregunta_conceptual_no_ejecuta(frase, monkeypatch):
    def _prohibido(*a, **k):
        raise AssertionError(f"ejecutó una herramienta ante una pregunta: {frase}")
    # Si la guarda se rompiera, el test no debe suspender ni apagar el equipo.
    for nombre in ("_execute_tool_write", "_execute_tool_read", "_create_tool_plan"):
        monkeypatch.setattr(J, nombre, _prohibido)
    r = parse_intent(frase)
    assert r.kind == "chat", (frase, r)
    assert J._parse_and_execute(frase, object()) is None


@pytest.mark.parametrize("frase,tool", [
    ("apaga el computador", "shutdown_pc"),
    ("suspende el computador", "suspend_pc"),
    ("reinicia el pc", "restart_pc"),
    ("pon el volumen en 30", "volume_set"),
    ("pon el volumen en 30, que está muy bajo", "volume_set"),
    ("abre chrome", "open_app"),
    ("silencia el audio", "volume_mute"),
    ("qué hora es", None),            # fast/parse, no se toca
    ("cuánto es 15 por ciento de 230000", "calculate"),
    ("explícame lo que hay en mi pantalla", "see_screen"),   # ya razona
    # con signos siguen siendo órdenes
    ("¡Apaga el computador!", "shutdown_pc"),
    ("¿Puedes apagar el computador?", "shutdown_pc"),
    ("Sí, ¡reinicia el pc!", "restart_pc"),
])
def test_las_ordenes_siguen_funcionando(frase, tool):
    r = parse_intent(frase)
    if tool is None:
        assert not es_pregunta_conceptual(frase)
    else:
        assert r.tool == tool, (frase, r)


@pytest.mark.parametrize("frase", [
    "si, abre chrome",
    "si señor apaga el computador",
    "abre chrome y explícame qué es",
])
def test_si_afirmativo_y_orden_con_explicacion_no_son_pregunta(frase):
    assert not es_pregunta_conceptual(frase)


@pytest.mark.parametrize("frase", [
    "di solo la capital de francia",
    "responde solo el resultado de 12 por 12",
    "responde solo con un número cuánto es 7 por 8",
])
def test_atajo_literal_no_repite_una_pregunta(frase):
    assert J._exact_response(frase) is None


def test_atajo_literal_sigue_repitiendo_texto():
    assert J._exact_response("di solo hola mundo") == "hola mundo"
    assert J._exact_response('responde solo "la capital de francia"') == "la capital de francia"
