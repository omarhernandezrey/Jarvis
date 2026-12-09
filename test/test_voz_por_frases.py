"""P2: una respuesta larga se sintetiza por frases; suena la primera sin esperar al resto."""
from __future__ import annotations

import sys
import threading
import time
import types

import numpy as np

from jarvis_local.ui.hud.voice_service import VoiceService, _trocear

SR = 16000
LARGO = ("Estado del sistema, señor: todo en orden. La memoria está holgada y el disco casi vacío. "
         "La batería está al cien por ciento y cargando.")


def test_trocear_texto_corto_sale_entero_y_el_largo_en_frases():
    assert _trocear("Volumen al 50 por ciento, señor.") == ["Volumen al 50 por ciento, señor."]
    trozos = _trocear(LARGO)
    assert len(trozos) >= 3
    assert trozos[0] == "Estado del sistema, señor:"
    assert " ".join(trozos) == LARGO


def _montar(monkeypatch, resolver):
    from jarvis_local.ui.hud.viewmodel import ViewModel

    class CallbackStop(Exception):
        pass

    salido: list[np.ndarray] = []

    class Salida:
        def __init__(self, *, samplerate, channels, dtype, blocksize, callback):
            self._cb, self._bs = callback, blocksize

        def __enter__(self):
            self._parar = False

            def bombear():
                try:
                    while not self._parar:
                        out = np.zeros((self._bs, 1), dtype="float32")
                        self._cb(out, self._bs, None, None)
                        salido.append(out[:, 0].copy())
                        time.sleep(0.001)
                except CallbackStop:
                    salido.append(out[:, 0].copy())
            self._h = threading.Thread(target=bombear, daemon=True)
            self._h.start()
            return self

        def __exit__(self, *a):
            self._parar = True
            self._h.join(2)
            return False

    falso = types.SimpleNamespace(OutputStream=Salida, CallbackStop=CallbackStop,
                                  sleep=lambda ms: time.sleep(0.002))
    monkeypatch.setitem(sys.modules, "sounddevice", falso)
    v = VoiceService(ViewModel())
    monkeypatch.setattr(v, "_resolve_samples", resolver)
    return v, salido


def test_la_primera_frase_suena_sin_esperar_a_las_demas(qapp, monkeypatch):
    liberar = threading.Event()
    pedidos: list[str] = []

    def resolver(texto):
        pedidos.append(texto)
        if len(pedidos) > 1:
            liberar.wait(5)          # las frases siguientes tardan en sintetizarse
        valor = len(pedidos)
        return np.full(SR // 2, 0.1 * valor, dtype="float32"), SR

    v, salido = _montar(monkeypatch, resolver)
    hilo = threading.Thread(target=v._speak, args=(LARGO,))
    hilo.start()
    t0 = time.monotonic()
    while not v.speaking and time.monotonic() - t0 < 3:
        time.sleep(0.005)
    assert v.speaking, "debe sonar tras sintetizar solo la primera frase"
    assert pedidos[0] == "Estado del sistema, señor:"
    assert 0.0 <= v.progreso_habla < 1.0
    liberar.set()
    hilo.join(5)
    assert not hilo.is_alive()
    assert pedidos == _trocear(LARGO)                       # todas, en orden
    audio = np.concatenate(salido)
    valores = [round(float(x), 1) for x in audio[audio != 0][::SR // 2]]
    assert valores[0] == 0.1 and valores == sorted(valores)  # suenan en orden
    assert v.speaking is False and v.progreso_habla == 1.0


def test_si_una_frase_falla_lo_dicho_ya_sono_y_la_locucion_termina(qapp, monkeypatch):
    llamadas = []

    def resolver(texto):
        llamadas.append(texto)
        if len(llamadas) == 2:
            return None, 0
        return np.full(SR // 4, 0.2, dtype="float32"), SR

    v, salido = _montar(monkeypatch, resolver)
    hilo = threading.Thread(target=v._speak, args=(LARGO,))
    hilo.start()
    hilo.join(5)
    assert not hilo.is_alive() and v.speaking is False
    assert len(llamadas) == 2 and np.concatenate(salido).max() > 0


def test_stop_speech_corta_las_frases_pendientes(qapp, monkeypatch):
    def resolver(texto):
        return np.full(SR * 30, 0.1, dtype="float32"), SR

    v, salido = _montar(monkeypatch, resolver)
    hilo = threading.Thread(target=v._speak, args=(LARGO,))
    hilo.start()
    t0 = time.monotonic()
    while not v.speaking and time.monotonic() - t0 < 3:
        time.sleep(0.005)
    v.stop_speech()
    hilo.join(3)
    assert not hilo.is_alive() and v.speaking is False


def test_atenuar_baja_el_volumen_de_lo_que_suena(qapp, monkeypatch):
    """P10: con el usuario hablando encima la voz baja de inmediato (sin esperar al STT)."""
    v, salido = _montar(monkeypatch, lambda t: (np.full(SR, 0.4, dtype="float32"), SR))
    v.atenuar(True)
    hilo = threading.Thread(target=v._speak, args=("Hola, señor.",))
    hilo.start()
    hilo.join(5)
    pico = float(np.max(np.abs(np.concatenate(salido))))
    assert 0.09 < pico < 0.11            # 0.4 * 0.25
    v.atenuar(False)
    salido.clear()
    hilo = threading.Thread(target=v._speak, args=("Hola, señor.",))
    hilo.start()
    hilo.join(5)
    assert float(np.max(np.abs(np.concatenate(salido)))) == 0.4 or abs(
        float(np.max(np.abs(np.concatenate(salido)))) - 0.4) < 1e-6


def _reloj(monkeypatch):
    import jarvis_local.ui.hud.voice_service as vs
    ahora = [100.0]
    monkeypatch.setattr(vs.time, "monotonic", lambda: ahora[0])
    return ahora


def test_el_tope_no_corta_un_audio_largo_que_suena_a_ritmo_real(monkeypatch):
    """Revisión: el tope sumaba lo PENDIENTE al último trozo, así que bajaba al ritmo del
    reloj y un audio de 10 s se abandonaba hacia los 5,5 s."""
    from jarvis_local.ui.hud.voice_service import _ColaAudio
    ahora = _reloj(monkeypatch)
    cola = _ColaAudio()
    cola.agregar(np.zeros(10 * SR, dtype="float32"), 100)
    cola.cerrar()
    bloque = SR // 10                       # el callback consume 0,1 s cada 0,1 s
    for _ in range(99):
        cola.leer(bloque)
        ahora[0] += 0.1
        assert ahora[0] < cola.limite(SR), f"cortado a los {ahora[0] - 100:.1f} s"
    assert not cola.terminada
    cola.leer(bloque)
    assert cola.terminada


def test_el_tope_abandona_si_el_callback_deja_de_consumir(monkeypatch):
    from jarvis_local.ui.hud.voice_service import _ATASCO_S, _ColaAudio
    ahora = _reloj(monkeypatch)
    cola = _ColaAudio()
    cola.agregar(np.zeros(10 * SR, dtype="float32"), 100)
    cola.cerrar()
    cola.leer(SR)
    ahora[0] += _ATASCO_S + 0.1             # PortAudio dejó de llamar
    assert ahora[0] >= cola.limite(SR)


def test_el_tope_espera_al_siguiente_trozo_mientras_no_se_cierre(monkeypatch):
    from jarvis_local.ui.hud.voice_service import _ColaAudio
    ahora = _reloj(monkeypatch)
    cola = _ColaAudio()
    cola.agregar(np.zeros(SR // 2, dtype="float32"), 10)
    cola.leer(SR // 2)                      # todo sonó; la frase 2 aún se sintetiza
    ahora[0] += 10.0
    assert ahora[0] < cola.limite(SR)
    ahora[0] += 11.0
    assert ahora[0] >= cola.limite(SR)


def test_el_hilo_del_resto_se_detiene_al_terminar_la_locucion(qapp, monkeypatch):
    """Revisión: si la locución acaba sin corte (tope, excepción), `tts-resto` seguía
    sintetizando frases que nadie iba a oír y competía con la siguiente locución."""
    from jarvis_local.ui.hud.viewmodel import ViewModel
    from jarvis_local.ui.hud.voice_service import _ColaAudio
    svc = VoiceService(ViewModel())
    pedidas: list[str] = []
    fin = threading.Event()

    def resolver(texto):
        pedidas.append(texto)
        fin.set()                           # la locución termina durante la 1.ª frase
        return np.zeros(100, dtype="float32"), SR
    monkeypatch.setattr(svc, "_resolve_samples", resolver)
    svc._sintetizar_resto(["Uno.", "Dos.", "Tres."], "", SR, _ColaAudio(), svc._cortes, fin)
    assert pedidas == ["Uno."]
