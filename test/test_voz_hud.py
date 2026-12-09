"""La voz desde el HUD: un clic, Jarvis corta solo al callar y transcribe; el
botón enseña en qué anda. Micrófono, Whisper y disco simulados: nada de
hardware, nada de red."""
import json
import sys
import time
import types

import numpy as np
import pytest

from jarvis_local.ui.hud.viewmodel import ViewModel
from jarvis_local.ui.hud.voice_service import VoiceService
from jarvis_local.voice import escucha
from jarvis_local.voice import stt as stt_mod

SR = 16000
BLOQUE = 1024


class _MicFalso:
    """Sustituto de `sounddevice.InputStream`: guarda el callback para que el
    test le pase el audio que quiera, bloque a bloque."""
    ultimo = None
    fallar = False

    def __init__(self, **kw):
        if _MicFalso.fallar:
            raise OSError("sin dispositivo de entrada")
        self.kw = kw
        self.cb = kw["callback"]
        self.abierto = False
        self.cerrado = False
        _MicFalso.ultimo = self

    def start(self):
        self.abierto = True

    def stop(self):
        self.abierto = False

    def close(self):
        self.cerrado = True

    def hablar(self, audio):
        pcm = (np.clip(audio, -1, 1) * 32767).astype("int16")
        for i in range(0, len(pcm) - BLOQUE + 1, BLOQUE):
            if self.cerrado:
                return
            self.cb(pcm[i:i + BLOQUE].reshape(-1, 1), BLOQUE, None, None)


def _ruido(seg, amp=0.001):
    return (np.random.default_rng(3).standard_normal(int(SR * seg)) * amp).astype(np.float32)


def _voz(seg, amp=0.05):
    t = np.arange(int(SR * seg)) / SR
    env = 0.55 + 0.45 * np.sin(2 * np.pi * 4 * t)
    return (np.sin(2 * np.pi * 180 * t) * env * amp + _ruido(seg)).astype(np.float32)


def _bombear(qapp, hasta, tope_s=20.0):
    t0 = time.monotonic()
    while not hasta() and time.monotonic() - t0 < tope_s:
        qapp.processEvents()
        time.sleep(0.005)
    for _ in range(5):
        qapp.processEvents()
    return hasta()


@pytest.fixture
def voz(qapp, monkeypatch, tmp_path):
    """VoiceService con micrófono falso, Whisper falso y registro en tmp."""
    _MicFalso.ultimo = None
    _MicFalso.fallar = False
    monkeypatch.setitem(sys.modules, "sounddevice",
                        types.SimpleNamespace(InputStream=_MicFalso))
    monkeypatch.setattr(stt_mod, "load_voice_config", lambda: {})
    oido = {"audios": [], "texto": "abre Chrome"}

    def _whisper_falso(audio, cfg=None):
        oido["audios"].append(np.array(audio))
        return oido["texto"]

    monkeypatch.setattr(stt_mod, "transcribir_audio", _whisper_falso)
    registro = tmp_path / "voz.jsonl"
    monkeypatch.setattr(escucha, "ruta_registro", lambda: registro)

    v = VoiceService(ViewModel())
    v.textos, v.avisos, v.errores, v.estados = [], [], [], []
    v.transcribed.connect(v.textos.append)
    v.listenNotice.connect(v.avisos.append)
    v.notice.connect(v.errores.append)
    v.micStateChanged.connect(v.estados.append)
    v.oido = oido
    v.leer_registro = lambda: [json.loads(x) for x in
                               registro.read_text(encoding="utf-8").splitlines()]
    yield v
    v.shutdown()
    hilo = v._hilo_stt
    if hilo is not None:
        hilo.join(10)           # que no escriba en el registro real al salir


def _inactivo(v):
    return lambda: v.micState == "inactive"


# ── un clic y corta solo ────────────────────────────────────────────────

def test_al_callar_el_usuario_jarvis_corta_y_transcribe_sin_segundo_clic(qapp, voz):
    """Los síntomas «no reacciona» y «me corta la frase»: antes había que
    acertar con un segundo clic; ahora basta con dejar de hablar."""
    voz.start_recording()
    assert voz.micState == "listening"
    mic = _MicFalso.ultimo
    mic.hablar(np.concatenate([_ruido(0.5), _voz(2.0), _ruido(3.0)]))

    assert _bombear(qapp, lambda: voz.textos), "no transcribió al callar"
    assert _bombear(qapp, _inactivo(voz))
    assert voz.textos == ["abre Chrome"]
    assert voz.estados == ["listening", "transcribing", "inactive"]
    assert mic.cerrado, "el micrófono quedó abierto"
    assert voz.avisos == [] and voz.errores == []
    (linea,) = voz.leer_registro()
    assert linea["fin"] == "fin_de_frase" and linea["texto"] == "abre Chrome"
    assert linea["transcripcion_s"] >= 0 and linea["escucha_s"] > 3


def test_a_whisper_le_llega_la_voz_recortada_y_con_volumen(qapp, voz):
    voz.start_recording()
    _MicFalso.ultimo.hablar(np.concatenate([_ruido(2.0, 0.0002), _voz(2.0, 0.04),
                                            _ruido(3.0, 0.0002)]))
    assert _bombear(qapp, lambda: voz.textos)
    (audio,) = voz.oido["audios"]
    assert float(np.max(np.abs(audio))) > 0.5          # entró con pico ~0.04
    assert 2.0 <= len(audio) / SR <= 3.0               # sin los silencios


def test_el_segundo_clic_termina_antes_y_tambien_transcribe(qapp, voz):
    voz.start_recording()
    _MicFalso.ultimo.hablar(np.concatenate([_ruido(0.3), _voz(1.5)]))
    assert voz.micState == "listening"                 # aún no hubo silencio
    voz.stop_recording()
    assert voz.micState == "transcribing"
    assert _bombear(qapp, lambda: voz.textos)
    assert voz.leer_registro()[0]["fin"] == "clic"


def test_cancelar_descarta_la_grabacion_sin_transcribir(qapp, voz):
    voz.start_recording()
    mic = _MicFalso.ultimo
    mic.hablar(np.concatenate([_ruido(0.3), _voz(1.5)]))
    voz.cancel_recording()
    _bombear(qapp, lambda: False, tope_s=0.3)
    assert voz.micState == "inactive" and mic.cerrado
    assert voz.oido["audios"] == [] and voz.textos == [] and voz.avisos == []
    assert voz.leer_registro()[0]["fin"] == "cancelado"


def test_si_nadie_habla_avisa_en_vez_de_quedarse_grabando(qapp, voz):
    voz.start_recording()
    _MicFalso.ultimo.hablar(_ruido(8.0, 0.002))
    assert _bombear(qapp, lambda: voz.avisos)
    assert _bombear(qapp, _inactivo(voz))
    assert "No te oí" in voz.avisos[0]
    assert voz.oido["audios"] == [], "se gastó Whisper en puro ruido"
    assert voz.textos == [] and voz.errores == []
    assert voz.leer_registro()[0]["descarte"] == "sin voz"


def test_una_frase_inventada_por_whisper_no_se_envia(qapp, voz):
    voz.oido["texto"] = "Subtítulos realizados por la comunidad de Amara.org"
    voz.start_recording()
    _MicFalso.ultimo.hablar(np.concatenate([_ruido(0.3), _voz(1.0), _ruido(2.0)]))
    assert _bombear(qapp, lambda: voz.avisos)
    assert voz.textos == []
    assert "No entendí" in voz.avisos[0]
    assert "Amara" in voz.leer_registro()[0]["crudo"]


def test_un_clic_doble_no_manda_nada(qapp, voz):
    voz.start_recording()
    _MicFalso.ultimo.hablar(_voz(0.2))
    voz.stop_recording()
    assert _bombear(qapp, lambda: voz.avisos)
    assert voz.textos == [] and voz.oido["audios"] == []


def test_si_whisper_falla_se_avisa_como_error_y_el_boton_se_recupera(qapp, voz, monkeypatch):
    def _roto(audio, cfg=None):
        raise RuntimeError("modelo no encontrado")
    monkeypatch.setattr(stt_mod, "transcribir_audio", _roto)
    voz.start_recording()
    _MicFalso.ultimo.hablar(np.concatenate([_ruido(0.3), _voz(1.0), _ruido(2.0)]))
    assert _bombear(qapp, lambda: voz.errores)
    assert _bombear(qapp, _inactivo(voz)), "quedó pegado en «transcribiendo»"
    assert "modelo no encontrado" in voz.errores[0]
    assert "RuntimeError" in voz.leer_registro()[0]["error"]


def test_mientras_transcribe_no_se_abre_otra_grabacion(qapp, voz, monkeypatch):
    import threading
    soltar = threading.Event()

    def _lento(audio, cfg=None):
        soltar.wait(3)
        return "hola"
    monkeypatch.setattr(stt_mod, "transcribir_audio", _lento)
    voz.start_recording()
    primero = _MicFalso.ultimo
    primero.hablar(np.concatenate([_ruido(0.3), _voz(1.0), _ruido(2.0)]))
    assert _bombear(qapp, lambda: voz.micState == "transcribing")
    voz.start_recording()
    assert _MicFalso.ultimo is primero
    soltar.set()
    assert _bombear(qapp, lambda: voz.textos == ["hola"])


def test_abrir_el_microfono_calla_a_jarvis(qapp, voz):
    """Si no, el micrófono graba la propia voz de Jarvis."""
    voz._speaking = True
    voz._stop_speech.clear()
    voz.start_recording()
    assert voz._stop_speech.is_set()


def test_microfono_que_no_abre_avisa_en_cada_intento(qapp, voz):
    _MicFalso.fallar = True
    voz.start_recording()
    voz.start_recording()
    assert voz.micState == "denied"
    assert voz.estados == ["denied", "denied"]
    assert len(voz.avisos) == 2 and "micrófono" in voz.avisos[0]
    _MicFalso.fallar = False
    voz.start_recording()                              # reintento que sí abre
    assert voz.micState == "listening"


def test_se_puede_elegir_el_microfono_en_la_configuracion(qapp, voz, monkeypatch):
    monkeypatch.setattr(stt_mod, "load_voice_config", lambda: {"stt_input_device": "USB"})
    voz.start_recording()
    assert _MicFalso.ultimo.kw["device"] == "USB"
    voz.cancel_recording()
    monkeypatch.setattr(stt_mod, "load_voice_config", lambda: {"stt_input_device": ["x"]})
    voz.start_recording()
    assert _MicFalso.ultimo.kw["device"] is None       # valor inválido: el del sistema


def test_cerrar_la_ventana_suelta_el_microfono_sin_transcribir(qapp, voz):
    voz.start_recording()
    mic = _MicFalso.ultimo
    mic.hablar(np.concatenate([_ruido(0.3), _voz(1.0)]))
    voz.shutdown()
    assert mic.cerrado and voz.micState == "inactive"
    assert voz.oido["audios"] == []


def test_cancelar_mientras_entiende_descarta_el_resultado(qapp, voz, monkeypatch):
    """Si Whisper se queda atascado, Esc devuelve el botón; y lo que llegue
    después no se envía."""
    import threading
    soltar = threading.Event()

    def _lento(audio, cfg=None):
        soltar.wait(10)
        return "orden que ya no quiero"
    monkeypatch.setattr(stt_mod, "transcribir_audio", _lento)
    voz.start_recording()
    _MicFalso.ultimo.hablar(np.concatenate([_ruido(0.3), _voz(1.0), _ruido(2.0)]))
    assert _bombear(qapp, lambda: voz.micState == "transcribing")
    voz.cancel_recording()
    assert voz.micState == "inactive"
    soltar.set()
    voz._hilo_stt.join(10)
    _bombear(qapp, lambda: False, tope_s=0.2)
    assert voz.textos == [] and voz.avisos == [] and voz.errores == []
    assert voz.micState == "inactive"


def test_un_fallo_del_registro_no_deja_el_boton_en_entendiendo(qapp, voz, monkeypatch):
    def _roto(datos):
        raise OSError("disco lleno")
    monkeypatch.setattr(voz, "_registrar", _roto)
    voz.start_recording()
    _MicFalso.ultimo.hablar(np.concatenate([_ruido(0.3), _voz(1.0), _ruido(2.0)]))
    assert _bombear(qapp, lambda: voz.textos)
    assert _bombear(qapp, _inactivo(voz)), "quedó pegado en «transcribiendo»"


def test_con_el_chat_ocupado_no_se_dicta_una_orden_que_se_perderia(qapp, voz):
    ocupado = {"si": True}
    voz.set_busy_check(lambda: ocupado["si"])
    voz.start_recording()
    assert voz.micState == "inactive" and _MicFalso.ultimo is None
    assert voz.estados == ["inactive"], "el botón debe volver a su sitio"
    assert "Espera" in voz.avisos[0]

    # el chat se ocupa DURANTE el dictado: se avisa, no se envía a la nada
    ocupado["si"] = False
    voz.start_recording()
    _MicFalso.ultimo.hablar(np.concatenate([_ruido(0.3), _voz(1.0)]))
    ocupado["si"] = True
    voz.stop_recording()
    assert _bombear(qapp, lambda: len(voz.avisos) == 2)
    assert voz.textos == [] and "Repítela" in voz.avisos[1]


def test_jarvis_no_habla_encima_mientras_el_usuario_dicta(qapp, voz, monkeypatch):
    hablo = []
    monkeypatch.setattr(voz, "_speak", lambda text: hablo.append(text))
    voz.start_recording()
    voz.speak("respuesta que llegó tarde")
    voz.cancel_recording()
    voz.speak("ahora sí")
    assert _bombear(qapp, lambda: hablo)
    assert hablo == ["ahora sí"]


# ── transcripción: respeta la configuración ─────────────────────────────

def test_transcribir_audio_respeta_idioma_y_beam_y_da_contexto(monkeypatch):
    llamadas = {}

    class _Modelo:
        def transcribe(self, audio, **kw):
            llamadas.update(kw)
            return [types.SimpleNamespace(text=" abre "), types.SimpleNamespace(text="Chrome ")], None

    pedido = {}

    def _modelo(nombre, tipo):
        pedido.update(nombre=nombre, tipo=tipo)
        return _Modelo()

    monkeypatch.setattr(stt_mod, "_get_whisper_model", _modelo)
    cfg = {"stt_model": "small", "stt_compute_type": "int8",
           "stt_language": "en", "stt_beam_size": 2}
    assert stt_mod.transcribir_audio(np.zeros(SR, dtype=np.float32), cfg) == "abre Chrome"
    assert pedido == {"nombre": "small", "tipo": "int8"}
    assert llamadas["language"] == "en" and llamadas["beam_size"] == 2
    assert llamadas["initial_prompt"] == escucha.VOCABULARIO
    assert llamadas["condition_on_previous_text"] is False
    assert llamadas["vad_filter"] is True

    stt_mod.transcribir_audio(np.zeros(SR, dtype=np.float32), {"stt_beam_size": "x"})
    assert llamadas["beam_size"] == 5 and llamadas["language"] == "es"


def test_precargar_modelo_nunca_lanza(monkeypatch):
    monkeypatch.setattr(stt_mod, "load_voice_config", lambda: {})
    monkeypatch.setattr(stt_mod, "_get_whisper_model", lambda n, c: object())
    assert stt_mod.precargar_modelo() is True

    def _sin_modelo(n, c):
        raise OSError("sin red para descargarlo")
    monkeypatch.setattr(stt_mod, "_get_whisper_model", _sin_modelo)
    assert stt_mod.precargar_modelo() is False


def test_precargar_calienta_el_modelo_una_sola_vez(monkeypatch):
    """La primera inferencia (ctranslate2 + VAD) se paga en la precarga, no en la primera
    frase; repetir la precarga no repite el calentamiento."""
    llamadas = []

    class _Modelo:
        def transcribe(self, audio, **kw):
            llamadas.append((len(audio), kw["vad_filter"]))
            return iter([]), None

    modelo = _Modelo()
    monkeypatch.setattr(stt_mod, "load_voice_config",
                        lambda: {"stt_model": "m-test", "stt_compute_type": "int8"})
    monkeypatch.setattr(stt_mod, "_get_whisper_model", lambda n, c: modelo)
    stt_mod._calentados.clear()
    assert stt_mod.precargar_modelo() is True
    assert llamadas == [(16000, False), (16000, True)]   # codificador y luego VAD
    assert stt_mod.precargar_modelo() is True
    assert len(llamadas) == 2


def test_precargar_sigue_si_el_calentamiento_falla(monkeypatch):
    class _Roto:
        def transcribe(self, *a, **k):
            raise RuntimeError("ctranslate2 se quejó")

    monkeypatch.setattr(stt_mod, "load_voice_config", lambda: {"stt_model": "m-roto"})
    monkeypatch.setattr(stt_mod, "_get_whisper_model", lambda n, c: _Roto())
    stt_mod._calentados.clear()
    assert stt_mod.precargar_modelo() is True


# ── PLAN_CEREBRO D2: la confianza de Whisper acompaña al texto ──────────


def test_la_transcripcion_anota_su_confianza_para_el_chat(qapp, voz, monkeypatch):
    from jarvis_local.intent import entrada

    entrada._pendientes.clear()
    monkeypatch.setattr(stt_mod, "ultima_confianza", lambda: -0.9)
    voz.start_recording()
    _MicFalso.ultimo.hablar(np.concatenate([_ruido(0.5), _voz(2.0), _ruido(3.0)]))
    assert _bombear(qapp, lambda: voz.textos), "no transcribió"
    assert _bombear(qapp, _inactivo(voz))
    cal = entrada.tomar_calidad_voz("abre Chrome")
    assert cal.origen == "voz" and cal.confianza == -0.9 and cal.dudosa
    (linea,) = voz.leer_registro()
    assert linea["confianza"] == -0.9
