"""Banco de STT fuera de muestra (scripts/bench_stt.py), sin modelo de voz."""
import wave

import numpy as np

from scripts.bench_stt import ORDENES, audios_grabados, contrato, wer
from scripts.grabar_frases_stt import guardar


def test_wer_ignora_tildes_mayusculas_y_signos():
    assert wer("Qué clima hace en Medellín", "¿que clima hace en medellin?") == 0
    assert wer("abre la calculadora", "abre calculadora") == 1 / 3
    assert wer("abre", "") == 1


def test_las_frases_estan_fuera_del_contexto_de_whisper():
    from jarvis_local.voice.escucha import VOCABULARIO, _plana
    claves = {"word", "whatsapp", "chrome", "spotify", "firefox", "nautilus",
              "libreoffice", "telegram", "notion", "volumen"}
    assert claves <= set(_plana(VOCABULARIO).split())   # si cambia, revisar el banco
    for frase, _ in ORDENES:
        assert not claves & set(_plana(frase).split()), frase


def test_lo_que_whisper_inventa_en_silencio_no_es_una_orden():
    assert contrato("Subtítulos realizados por la comunidad de Amara.org") is None
    assert contrato("") is None


def test_las_grabaciones_se_leen_igual_que_se_guardan(tmp_path):
    pcm = (np.sin(np.linspace(0, 200, 16000)) * 8000).astype(np.int16)
    guardar(tmp_path / "frase_01.wav", pcm)
    (tmp_path / "frases.tsv").write_text("frase_01.wav\tabre la calculadora\n", encoding="utf-8")
    [(voz, frase, audio)] = audios_grabados(tmp_path)
    assert (voz, frase) == ("usuario", "abre la calculadora")
    assert audio.dtype == np.float32 and len(audio) == 16000
    assert abs(float(audio.max()) - 8000 / 32768) < 1e-3
    with wave.open(str(tmp_path / "frase_01.wav")) as w:
        assert w.getframerate() == 16000 and w.getnchannels() == 1

