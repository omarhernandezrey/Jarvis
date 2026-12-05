"""Escucha del HUD: cuándo termina la frase, cómo se prepara el audio y qué
transcripciones se descartan. Todo con audio sintético: sin micrófono, sin
Whisper y sin red."""
import json

import numpy as np
import pytest

from jarvis_local.voice import escucha
from jarvis_local.voice.escucha import (
    FIN_DE_FRASE,
    SIGUE,
    SIN_VOZ,
    TOPE,
    DetectorFinDeFrase,
    limpiar_transcripcion,
    preparar_audio,
)

SR = 16000
BLOQUE = 1024


def _ruido(segundos: float, amplitud: float = 0.001, semilla: int = 1):
    rng = np.random.default_rng(semilla)
    return (rng.standard_normal(int(SR * segundos)) * amplitud).astype(np.float32)


def _voz(segundos: float, amplitud: float = 0.05, semilla: int = 2):
    """Algo parecido a hablar: un tono con la envolvente de las sílabas, sobre
    el ruido de fondo."""
    n = int(SR * segundos)
    t = np.arange(n) / SR
    silabas = 0.55 + 0.45 * np.sin(2 * np.pi * 4 * t)
    tono = np.sin(2 * np.pi * 180 * t) * silabas * amplitud
    return (tono + _ruido(segundos, semilla=semilla)).astype(np.float32)


def _alimentar(detector, audio):
    """Pasa el audio por bloques, como el micrófono; devuelve (resultado,
    segundo en que terminó)."""
    for i in range(0, len(audio) - BLOQUE + 1, BLOQUE):
        r = detector.alimentar(audio[i:i + BLOQUE])
        if r != SIGUE:
            return r, (i + BLOQUE) / SR
    return SIGUE, len(audio) / SR


# ── cuándo termina la frase ─────────────────────────────────────────────

def test_corta_solo_cuando_el_usuario_calla():
    audio = np.concatenate([_ruido(0.5), _voz(2.0), _ruido(3.0)])
    resultado, cuando = _alimentar(DetectorFinDeFrase(SR), audio)
    assert resultado == FIN_DE_FRASE
    # habló hasta el segundo 2,5 y el silencio exigido es 1,2 s
    assert 3.6 <= cuando <= 4.0, cuando


def test_una_pausa_corta_entre_palabras_no_corta_la_frase():
    """El síntoma «me corta la frase»: pensar medio segundo no es terminar."""
    audio = np.concatenate([_ruido(0.4), _voz(1.5), _ruido(0.8),
                            _voz(1.5, semilla=5), _ruido(3.0)])
    resultado, cuando = _alimentar(DetectorFinDeFrase(SR), audio)
    assert resultado == FIN_DE_FRASE
    assert cuando > 4.2 + 1.1, f"cortó en la pausa (segundo {cuando})"


def test_una_frase_larga_sin_pausas_no_se_trata_como_silencio():
    """El suelo de ruido no sube mientras se habla: 12 s seguidos de voz no
    acaban cortados a mitad."""
    audio = np.concatenate([_ruido(0.4), _voz(12.0), _ruido(2.0)])
    resultado, cuando = _alimentar(DetectorFinDeFrase(SR), audio)
    assert resultado == FIN_DE_FRASE
    assert cuando > 12.4 + 1.1, cuando


def test_voz_baja_de_microfono_lejano_tambien_cuenta():
    """Micrófono integrado: la voz llega 10 veces más baja y aun así se oye."""
    audio = np.concatenate([_ruido(0.5, 0.0002), _voz(2.0, 0.005), _ruido(3.0, 0.0002)])
    d = DetectorFinDeFrase(SR)
    resultado, _ = _alimentar(d, audio)
    assert d.hubo_voz
    assert resultado == FIN_DE_FRASE


@pytest.mark.parametrize("segundos", [0.6, 0.9, 1.2, 3.0])
def test_hablar_nada_mas_pulsar_tambien_cuenta(segundos):
    """Sin silencio previo el suelo de ruido arranca alto (solo se ha oído
    voz); al llegar la pausa, lo ya oído se reconoce como voz. Antes una
    orden corta dicha al instante acababa en «No te oí» tras 6 s."""
    d = DetectorFinDeFrase(SR)
    resultado, cuando = _alimentar(d, np.concatenate([_voz(segundos), _ruido(4.0)]))
    assert resultado == FIN_DE_FRASE and d.hubo_voz
    assert segundos + 1.1 <= cuando <= segundos + 1.6, cuando


def test_solo_ruido_avisa_que_no_oyo_a_nadie():
    """El síntoma «no reacciona»: si nadie habla, no se queda grabando."""
    d = DetectorFinDeFrase(SR)
    resultado, cuando = _alimentar(d, _ruido(10.0, 0.003))
    assert resultado == SIN_VOZ
    assert not d.hubo_voz
    assert 6.0 <= cuando <= 6.2, cuando


def test_microfono_en_silencio_absoluto_es_sin_voz():
    resultado, _ = _alimentar(DetectorFinDeFrase(SR), np.zeros(SR * 8, dtype=np.float32))
    assert resultado == SIN_VOZ


def test_un_golpe_suelto_no_cuenta_como_voz():
    audio = _ruido(8.0)
    audio[SR:SR + 800] = 0.5                      # 50 ms: un clic, no una palabra
    d = DetectorFinDeFrase(SR)
    resultado, _ = _alimentar(d, audio)
    assert resultado == SIN_VOZ and not d.hubo_voz


def test_hay_un_tope_de_duracion():
    resultado, cuando = _alimentar(DetectorFinDeFrase(SR, tope_s=5),
                                   np.concatenate([_ruido(0.3), _voz(10.0)]))
    assert resultado == TOPE
    assert 5.0 <= cuando <= 5.2, cuando


def test_el_resultado_no_cambia_despues_de_terminar():
    d = DetectorFinDeFrase(SR)
    _alimentar(d, np.concatenate([_ruido(0.5), _voz(1.0), _ruido(2.0)]))
    assert d.resultado == FIN_DE_FRASE
    assert d.alimentar(_voz(0.1)[:BLOQUE]) == FIN_DE_FRASE


def test_respeta_el_silencio_configurado():
    audio = np.concatenate([_ruido(0.5), _voz(1.0), _ruido(4.0)])
    _, rapido = _alimentar(DetectorFinDeFrase.desde_config({"stt_silence_ms": 600}), audio)
    _, lento = _alimentar(DetectorFinDeFrase.desde_config({"stt_silence_ms": 2000}), audio)
    assert lento - rapido == pytest.approx(1.4, abs=0.15)


@pytest.mark.parametrize("cfg", [
    {"stt_silence_ms": "mucho"}, {"stt_silence_ms": -5}, {"stt_max_duration": None},
    {"stt_silence_ms": float("nan")}, {"stt_no_speech_s": 10 ** 9}, None,
])
def test_una_configuracion_invalida_no_rompe_la_escucha(cfg):
    d = DetectorFinDeFrase.desde_config(cfg)
    resultado, cuando = _alimentar(d, np.concatenate([_ruido(0.5), _voz(1.0), _ruido(6.0)]))
    assert resultado == FIN_DE_FRASE
    assert cuando < 7.5


# ── preparación del audio ───────────────────────────────────────────────

def test_la_voz_baja_se_sube_antes_de_transcribir():
    """El síntoma «entiende otras palabras»: a Whisper no se le pasa la voz
    a un 5 % del volumen."""
    entrada = np.concatenate([_ruido(1.0, 0.0002), _voz(2.0, 0.05), _ruido(1.0, 0.0002)])
    salida, info = preparar_audio(entrada, SR)
    assert info["hay_voz"]
    assert info["ganancia"] > 5
    assert 0.6 <= float(np.max(np.abs(salida))) <= 1.0
    assert salida.dtype == np.float32


def test_recorta_el_silencio_de_los_extremos_dejando_margen():
    entrada = np.concatenate([_ruido(3.0, 0.0002), _voz(2.0), _ruido(3.0, 0.0002)])
    salida, info = preparar_audio(entrada, SR)
    assert 2.0 <= info["segundos"] <= 2.9
    assert len(salida) == pytest.approx(info["segundos"] * SR, abs=SR * 0.01)


def test_el_ruido_solo_no_se_amplifica_sin_limite():
    salida, info = preparar_audio(_ruido(3.0, 0.00005), SR)
    assert not info["hay_voz"]
    assert info["ganancia"] == 1.0
    assert float(np.max(np.abs(salida))) < 0.001


def test_la_ganancia_tiene_tope():
    entrada = np.concatenate([_ruido(1.0, 0.00002), _voz(1.0, 0.002), _ruido(1.0, 0.00002)])
    _, info = preparar_audio(entrada, SR)
    assert info["ganancia"] == escucha.GANANCIA_MAXIMA


def test_quita_el_desplazamiento_de_continua():
    salida, _ = preparar_audio(_voz(1.0) + 0.2, SR)
    assert abs(float(np.mean(salida))) < 0.02


def test_audio_vacio_y_audio_que_ya_esta_alto():
    salida, info = preparar_audio(np.zeros(0, dtype=np.float32), SR)
    assert len(salida) == 0 and not info["hay_voz"]
    alto = _voz(1.0, 0.9)
    salida, info = preparar_audio(alto, SR)
    assert info["ganancia"] == 1.0            # nunca se baja ni se satura
    assert float(np.max(np.abs(salida))) <= 1.0


# ── transcripciones que no son de fiar ──────────────────────────────────

@pytest.mark.parametrize("inventada", [
    "Subtítulos realizados por la comunidad de Amara.org",
    " ¡Gracias por ver el vídeo! ",
    "gracias por ver",
    "[Música]",
    "¡Suscríbete!",
    escucha.VOCABULARIO,                    # el propio contexto devuelto como eco
])
def test_descarta_lo_que_whisper_inventa_en_silencio(inventada):
    texto, motivo = limpiar_transcripcion(inventada)
    assert texto == "" and motivo == escucha.MOTIVO_INVENTADA


@pytest.mark.parametrize("vacia", ["", "   ", None, "...", "¿?", "a"])
def test_descarta_lo_vacio(vacia):
    assert limpiar_transcripcion(vacia) == ("", escucha.MOTIVO_VACIA)


@pytest.mark.parametrize("frase", [
    "abre Chrome", "gracias por ver el vídeo que te mandé, ábrelo otra vez",
    "pon música", "¿qué hora es?", "sí",
])
def test_una_orden_real_pasa_intacta(frase):
    assert limpiar_transcripcion(f"  {frase} ") == (frase, "")


# ── registro ────────────────────────────────────────────────────────────

def test_el_registro_guarda_una_linea_por_intento_y_nunca_audio(tmp_path, monkeypatch):
    ruta = tmp_path / "logs" / "voz.jsonl"
    monkeypatch.setattr(escucha, "ruta_registro", lambda: ruta)
    escucha.registrar_escucha({"fin": "fin_de_frase", "texto": "abre Chrome", "rms": 0.01})
    escucha.registrar_escucha({"fin": "sin_voz", "descarte": "sin voz"})
    lineas = [json.loads(x) for x in ruta.read_text(encoding="utf-8").splitlines()]
    assert [x["fin"] for x in lineas] == ["fin_de_frase", "sin_voz"]
    assert lineas[0]["texto"] == "abre Chrome" and "ts" in lineas[0]
    assert ruta.stat().st_size < 400


def test_el_registro_rota_y_un_fallo_de_disco_no_tumba_la_voz(tmp_path, monkeypatch):
    ruta = tmp_path / "voz.jsonl"
    monkeypatch.setattr(escucha, "ruta_registro", lambda: ruta)
    monkeypatch.setattr(escucha, "_TAMANO_MAXIMO_REGISTRO", 50)
    ruta.write_text("x" * 100, encoding="utf-8")
    escucha.registrar_escucha({"fin": "clic"})
    assert (tmp_path / "voz.1.jsonl").exists()
    assert len(ruta.read_text(encoding="utf-8").splitlines()) == 1

    def _roto():
        raise OSError("disco lleno")
    monkeypatch.setattr(escucha, "ruta_registro", _roto)
    escucha.registrar_escucha({"fin": "clic"})          # no lanza
