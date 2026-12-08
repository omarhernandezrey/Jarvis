"""Compuerta rápida de «Jarvis»: la charla de la sala no gasta el modelo grande (con 4 CPU
atrasaba la cola y se perdían frases), pero nada de lo dirigido a Jarvis se pierde."""
from __future__ import annotations

import numpy as np
import pytest

from jarvis_local.voice.manos_libres import EscuchaManosLibres, _suena_a_jarvis

AUDIO = np.zeros(16000, dtype=np.float32)


class _Voz:
    speaking = False

    def stop_speech(self):
        pass


def _escucha(rapido, grande, cfg=None):
    esc = EscuchaManosLibres(_Voz(), lambda: False, reloj=lambda: 100.0,
                             cargar_config=lambda: {"seguimiento_s": 6, **(cfg or {})},
                             abrir_stream=lambda cb, d: None,
                             transcribir=grande, transcribir_rapido=rapido)
    ordenes: list[str] = []
    esc.orden.connect(ordenes.append)
    return esc, ordenes


def test_charla_de_fondo_no_llega_al_modelo_grande():
    grande: list[int] = []
    esc, ordenes = _escucha(lambda a, c: "la piedra se pone rara", lambda a, c: grande.append(1) or "x")
    esc.procesar_frase(AUDIO)
    assert grande == [] and ordenes == []


def test_con_jarvis_pasa_y_el_grande_decide_el_texto():
    esc, ordenes = _escucha(lambda a, c: "jarvis que hora es",
                            lambda a, c: "Jarvis, ¿qué hora es?")
    esc.procesar_frase(AUDIO)
    assert ordenes == ["¿qué hora es?"]


@pytest.mark.parametrize("oido", ["yarbis abre el navegador", "oye gravis dime el clima", "farbys abre el navegador", "fermis, abre el navegador", "para", "silencio"])
def test_compuerta_generosa_con_lo_que_suena_a_jarvis_o_a_parada(oido):
    assert _suena_a_jarvis(oido)


@pytest.mark.parametrize("oido", ["la piedra se pone rara", "buenas tardes a todos", "jabón de coco"])
def test_compuerta_rechaza_charla(oido):
    assert not _suena_a_jarvis(oido)


def test_con_la_ventana_abierta_toda_frase_cuenta_sin_consultar_el_rapido():
    consultas: list[int] = []
    esc, ordenes = _escucha(lambda a, c: consultas.append(1) or "nada", lambda a, c: "y mañana")
    esc.respuesta_terminada()          # Jarvis acaba de responder: conversación abierta
    esc.procesar_frase(AUDIO)
    assert consultas == [] and ordenes == ["y mañana"]


@pytest.mark.parametrize("rapido", [lambda a, c: None, lambda a, c: 1 / 0])
def test_modelo_rapido_ausente_o_roto_no_deja_sordo_a_jarvis(rapido):
    esc, ordenes = _escucha(rapido, lambda a, c: "Jarvis, abre el navegador")
    esc.procesar_frase(AUDIO)
    assert ordenes == ["abre el navegador"]


def test_las_ordenes_usan_el_beam_de_manos_libres():
    vistos: list[int] = []
    esc, _ = _escucha(lambda a, c: "jarvis", lambda a, c: vistos.append(c["stt_beam_size"]) or "Jarvis, hola",
                      cfg={"stt_beam_manos_libres": 2, "stt_beam_size": 5})
    esc.procesar_frase(AUDIO)
    assert vistos == [2]


def test_orden_clara_usa_el_texto_rapido_sin_llamar_al_grande():
    grande: list[int] = []
    esc, ordenes = _escucha(lambda a, c: "Jarvis, sube el volumen", lambda a, c: grande.append(1) or "x",
                            cfg={"rapido_para_ordenes": True})
    esc.procesar_frase(AUDIO)
    assert grande == [] and ordenes == ["sube el volumen"]


def test_sonido_parecido_a_jarvis_sigue_yendo_al_grande_aunque_este_activo_lo_rapido():
    esc, ordenes = _escucha(lambda a, c: "yarbis abre el navegador", lambda a, c: "Jarvis, abre el navegador",
                            cfg={"rapido_para_ordenes": True})
    esc.procesar_frase(AUDIO)
    assert ordenes == ["abre el navegador"]


def test_orden_de_chat_va_al_grande_aunque_rapido_para_ordenes():
    esc, ordenes = _escucha(lambda a, c: "Jarvis, sobre el volumen",
                            lambda a, c: "Jarvis, sube el volumen",
                            cfg={"rapido_para_ordenes": True})
    esc.procesar_frase(AUDIO)
    assert ordenes == ["sube el volumen"]
