"""Barge-in: se calla con el texto del modelo rápido, sin esperar al Whisper grande."""
from __future__ import annotations

import numpy as np
import pytest

from jarvis_local.voice.manos_libres import (
    SR,
    Accion,
    Decision,
    EscuchaManosLibres,
    Estado,
    _Contexto,
)

HABLADO = ("El clima de hoy en Bogotá es soleado, con dieciocho grados y poca "
           "probabilidad de lluvia para la tarde. Mañana se espera un día nublado.")


class _Voz:
    def __init__(self, eventos):
        self.speaking = True
        self.eventos = eventos

    def stop_speech(self):
        self.speaking = False
        self.eventos.append("corte")


class Montaje:
    def __init__(self, rapido: str | None, grande: str, **cfg):
        self.eventos: list[str] = []
        self.rapido, self.grande = rapido, grande
        self.voz = _Voz(self.eventos)
        self.escucha = EscuchaManosLibres(
            self.voz, lambda: False,
            cargar_config=lambda: {"interrumpir": True, **cfg},
            abrir_stream=lambda cb, d: None,
            transcribir=self._grande, transcribir_rapido=self._rapido)
        self.cortes: list[str] = []
        self.ordenes: list[str] = []
        self.escucha.interrupcion.connect(self.cortes.append)
        self.escucha.orden.connect(self.ordenes.append)

    def _rapido(self, audio, cfg):
        self.eventos.append("rapido")
        return self.rapido

    def _grande(self, audio, cfg):
        self.eventos.append("grande")
        return self.grande

    def frase(self, ctx: _Contexto | None = None, segundos: float = 1.0):
        audio = np.zeros(int(SR * segundos), dtype=np.float32)
        self.escucha.procesar_frase((audio, ctx or _Contexto(con_eco=True, hablado=HABLADO,
                                                            desde=0.0, progreso=0.5)))


@pytest.fixture
def qa(qapp):
    return qapp


def test_corta_antes_de_llamar_al_grande(qa):
    m = Montaje("Jarvis, para", "Jarvis, para")
    m.frase()
    assert m.eventos == ["rapido", "corte"]      # el grande ni se llama (no hay orden)
    assert m.cortes == [""] and m.ordenes == []
    assert m.escucha._decisor.estado is Estado.ESPERANDO


def test_solo_jarvis_corta_sin_grande_y_queda_atento(qa):
    m = Montaje("Jarvis", "Jarvis")
    m.frase()
    assert m.eventos == ["rapido", "corte"] and m.cortes == [""]
    assert m.escucha._decisor.estado is Estado.ATENTO


def test_orden_corta_ya_y_luego_afina_con_el_grande(qa):
    m = Montaje("Jarvis, abre crom", "Jarvis, abre Chrome")
    m.frase()
    assert m.eventos == ["rapido", "corte", "grande"]    # callar ANTES del Whisper grande
    assert m.cortes == ["abre Chrome"] and m.ordenes == []
    assert m.escucha._decisor.estado is Estado.ESPERANDO


def test_orden_usa_la_del_rapido_si_el_grande_no_es_coherente(qa):
    m = Montaje("Jarvis, abre chrome", "ruido sin nombre")
    m.frase()
    assert m.eventos == ["rapido", "corte", "grande"]
    assert m.cortes == ["abre chrome"]


def test_orden_rapida_truncada_no_se_ejecuta_si_el_grande_falla(qa):
    """Con una frase de más de 1,5 s el rápido solo oyó el arranque: su orden puede
    ir cortada. Si el grande no da una orden, se calla y no actúa."""
    m = Montaje("Jarvis, borra el archi", "ruido sin nombre")
    m.frase(segundos=3.0)
    assert m.eventos == ["rapido", "corte", "grande"]
    assert m.cortes == [""] and m.ordenes == []


def test_eco_de_su_propia_voz_no_corta(qa):
    m = Montaje("Jarvis hoy en Bogotá es soleado con dieciocho grados", "x")
    m.frase()
    assert m.eventos == ["rapido"] and m.cortes == [] and m.voz.speaking is True


def test_rapido_sin_nombre_no_llega_ni_al_grande(qa):
    m = Montaje("pásame la sal", "pásame la sal")
    m.frase()
    assert m.eventos == ["rapido"] and m.cortes == [] and m.voz.speaking is True


def test_rapido_que_no_interrumpe_sigue_el_flujo_del_grande(qa, monkeypatch):
    # El rápido suena a «Jarvis» pero el decisor no corta con él: decide el grande.
    m = Montaje("jarvis", "Jarvis, para")
    original = m.escucha._decisor.procesar_interrupcion
    monkeypatch.setattr(m.escucha._decisor, "procesar_interrupcion",
                        lambda t: Decision(Accion.IGNORAR) if t == "jarvis" else original(t))
    m.frase()
    assert m.eventos == ["rapido", "grande", "corte"] and m.cortes == [""]


def test_sin_modelo_rapido_flujo_actual(qa):
    m = Montaje(None, "Jarvis, para")
    m.frase()
    assert m.eventos == ["rapido", "grande", "corte"] and m.cortes == [""]


def _atento(m: Montaje) -> None:
    with m.escucha._lock:
        m.escucha._decisor._abrir(Estado.ATENTO)


def test_atento_con_jarvis_hablando_corta_sin_llamar_al_grande(qa):
    m = Montaje("para", "para")
    _atento(m)
    m.frase()
    assert m.eventos == ["rapido", "corte"] and m.cortes == [""]
    assert m.escucha._decisor.estado is Estado.ESPERANDO


def test_atento_sin_jarvis_hablando_no_consulta_el_rapido(qa):
    m = Montaje("para", "y mañana")
    _atento(m)
    m.voz.speaking = False
    m.frase(_Contexto(con_eco=False, hablado="", desde=0.0, progreso=0.0))
    assert m.eventos == ["grande"] and m.ordenes == ["y mañana"]


def test_atento_eco_no_corta(qa):
    m = Montaje("hoy en Bogotá es soleado con dieciocho grados", "x")
    _atento(m)
    m.frase()
    assert m.eventos == ["rapido"] and m.cortes == [] and m.voz.speaking is True


def test_con_corte_el_rapido_recibe_solo_el_arranque_de_la_frase(qa):
    from jarvis_local.voice.manos_libres import CORTE_RAPIDO_S
    vistos: list[int] = []
    m = Montaje("Jarvis, para", "Jarvis, para")
    m._rapido = lambda audio, cfg: vistos.append(len(audio)) or "Jarvis, para"
    m.escucha._rapida = m._rapido
    m.escucha.procesar_frase((np.zeros(SR * 4, dtype=np.float32),
                              _Contexto(con_eco=True, hablado=HABLADO, desde=0.0, progreso=0.5)))
    assert vistos == [int(CORTE_RAPIDO_S * SR)]


def test_sin_corte_el_rapido_recibe_la_frase_entera(qa):
    vistos: list[int] = []
    m = Montaje("jarvis", "Jarvis, hola")
    m.escucha._rapida = lambda audio, cfg: vistos.append(len(audio)) or "jarvis"
    m.voz.speaking = False
    m.escucha.procesar_frase((np.zeros(SR * 4, dtype=np.float32),
                              _Contexto(con_eco=False, hablado="", desde=0.0, progreso=0.0)))
    assert vistos == [SR * 4]


def test_transcribir_rapido_sin_marcas_de_tiempo(monkeypatch):
    from jarvis_local.voice import stt
    kw: dict = {}

    class _Modelo:
        def transcribe(self, audio, **k):
            kw.update(k)
            return [], None

    monkeypatch.setattr(stt, "_modelo_rapido", lambda n, c: _Modelo())
    assert stt.transcribir_rapido(np.zeros(SR, dtype=np.float32),
                                  {"stt_model_rapido": "base"}) == ""
    assert kw["without_timestamps"] is True and kw["beam_size"] == 1


def test_tras_el_corte_la_orden_sale_del_grande_aunque_rapido_para_ordenes(qa):
    m = Montaje("Jarvis, sube el volumen", "Jarvis, sube el volumen ahora",
                rapido_para_ordenes=True)
    m.frase()
    assert m.eventos == ["rapido", "corte", "grande"]
    assert m.cortes == ["sube el volumen ahora"]
