"""
Tests de la capa de respuestas instantaneas (capa 1 de la cascada).

Regresion importante: las formulas de cortesia se comparaban con re.search
sobre el mensaje entero, asi que cualquier peticion que CONTUVIERA un saludo
se respondia como saludo y nunca bajaba al agente. Casos reales que fallaban:
  "que tal anda mi maquina de recursos"  -> "que tal" -> saludo
  "buenas, abre chrome"                  -> "buenas"  -> saludo
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jarvis_local.fast_response import fast_respond

# ---------- La cortesia sigue siendo instantanea ----------

def test_saludos_responden_al_instante():
    for frase in ("hola", "hola jarvis", "buenas tardes", "buenos dias senor",
                  "hey jarvis", "que tal", "que tal jarvis", "saludos"):
        assert fast_respond(frase) is not None, frase


def test_gracias_y_despedidas():
    for frase in ("gracias", "muchas gracias jarvis", "adios",
                  "chao jarvis", "hasta luego"):
        assert fast_respond(frase) is not None, frase


def test_estado_de_jarvis():
    for frase in ("como estas", "todo bien", "como estas jarvis"):
        assert fast_respond(frase) is not None, frase


def test_hora_y_fecha():
    assert fast_respond("que hora es") is not None
    assert fast_respond("que dia es hoy") is not None


# ---------- Una peticion con saludo NO es un saludo ----------

def test_peticion_con_cortesia_no_se_traga():
    """El bug original: estas frases devolvian el saludo y no hacian nada."""
    casos = [
        "que tal anda mi maquina de recursos",   # -> estado del sistema
        "buenas, abre chrome",                   # -> abrir app
        "hola jarvis, cual es el clima en Bogota",
        "gracias, ahora busca trabajo de disenador",
        "como esta la memoria ram de mi pc",     # NO es "como estas"
        "que tal si me cuentas un chiste",
        "hola, necesito que tomes una captura",
    ]
    for frase in casos:
        assert fast_respond(frase) is None, (
            f"'{frase}' se respondio como cortesia y nunca llegaria al agente")


def test_estado_del_pc_no_es_estado_de_jarvis():
    """'como estas' (JARVIS) vs 'como esta la ram' (el computador)."""
    assert fast_respond("como estas") is not None
    assert fast_respond("como esta el uso de cpu") is None


def test_mensaje_normal_va_al_llm():
    assert fast_respond("de que color es el cielo") is None
    assert fast_respond("") is None


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
    print("OK: Todos los tests de respuestas instantaneas pasaron.")


# ---------- B1: el saludo respeta lo que dijo el usuario y, si no, el reloj ----

import jarvis_local.fast_response as _fr  # noqa: E402


class _FakeNow:
    def __init__(self, hour):
        self._h = hour

    def __call__(self):
        import datetime as _dt
        return _dt.datetime(2026, 9, 3, self._h, 30, 0)


def _at_hour(monkeypatch, hour):
    monkeypatch.setattr(_fr, "datetime", type("D", (), {"now": staticmethod(_FakeNow(hour))}))


def test_saludo_explicito_gana_al_reloj(monkeypatch):
    # A las 09:30, "buenas noches" debe responder DE NOCHE (lo dijo el usuario).
    _at_hour(monkeypatch, 9)
    assert "noches" in fast_respond("buenas noches").lower()
    assert "tardes" in fast_respond("buenas tardes").lower()
    assert "días" in fast_respond("buenos días").lower()


def test_saludo_generico_usa_el_reloj(monkeypatch):
    _at_hour(monkeypatch, 8)
    assert "días" in fast_respond("hola").lower()
    _at_hour(monkeypatch, 15)
    assert "tardes" in fast_respond("hola jarvis").lower()
    _at_hour(monkeypatch, 23)
    assert "noches" in fast_respond("hey").lower()


# --- Hora tolerante a la transcripción de Whisper ---
import pytest as _pytest  # noqa: E402


@_pytest.mark.parametrize("frase", [
    "que ahora son", "¿Qué ahora son?", "qué hora son", "que horas es",
    "que horas son", "qué hora tienes", "me dices la hora", "que hora es",
    "dime la hora por favor",
])
def test_hora_tolera_variantes_de_whisper(frase):
    from jarvis_local.fast_response import fast_respond
    r = fast_respond(frase)
    assert r is not None and r.startswith("Son las "), (frase, r)


@_pytest.mark.parametrize("frase", [
    "ahora son las tres y quiero cafe", "a que hora abre el banco",
    "cuantas horas faltan", "que hora es en tokio",
    "a que hora es la reunion",
])
def test_hora_no_captura_frases_con_otro_contenido(frase):
    from jarvis_local.fast_response import fast_respond
    r = fast_respond(frase)
    assert r is None or not r.startswith("Son las "), (frase, r)


@_pytest.mark.parametrize("frase", [
    "hola", "buenos dias", "buenas tardes", "buenas noches", "que hora es",
    "que dia es hoy", "quien eres", "que puedes hacer", "gracias", "adios",
    "como estas",
])
def test_respuestas_rapidas_llevan_tildes(frase):
    """Las respuestas que ve/escucha el usuario van con ortografía correcta."""
    for _ in range(12):  # _sr() alterna señor / señor Omar
        r = fast_respond(frase)
        assert r, frase
        for malo in ("senor", " linea", "En que", "Como puedo", "ordenes",
                     "Estare", "miercoles", "sabado"):
            assert malo not in r, (frase, malo, r)
