"""Banco de STT fuera de muestra (PLAN_CEREBRO §5.11).

Mide por separado:
  - STT: WER y frases exactas (texto normalizado igual a la referencia);
  - orden: la transcripción, tras `limpiar_transcripcion` y `parse_intent`,
    llega a la herramienta esperada;
  - NLU: el texto de REFERENCIA ya llega a la herramienta esperada (si no, el
    fallo es del parser, no del STT);
  - latencia por frase;
  - falsos positivos: audio SIN orden (silencio, ruido, charla) que acaba en
    una herramienta que se ejecutaría.

Ninguna frase nombra las apps ni «volumen» de `escucha.VOCABULARIO` (el
`initial_prompt`; los verbos «abre/cierra» sí se comparten): la
matriz de §5.2 mostró que la mejora anterior venía de nombrar las frases de
prueba. El esperado está escrito aquí antes de correr.

Audio: sintético (Piper y edge-tts) por defecto, que NO es la voz del
usuario. Con `--wav-dir` usa las grabaciones de `scripts/grabar_frases_stt.py`.

Uso:
  python scripts/bench_stt.py salida.json [--configs small:2,small:5,base:1,base:2]
                                          [--wav-dir DIR]
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# (frase, contratos aceptables). Ninguna app ni «volumen» de VOCABULARIO.
ORDENES: list[tuple[str, set[str]]] = [
    ("abre la calculadora", {"abrir_aplicacion"}),
    ("abre Visual Studio Code", {"abrir_aplicacion"}),
    ("cierra la terminal", {"cerrar_aplicacion", "cerrar_ventana"}),
    ("silencia el sonido", {"controlar_volumen", "volume_mute"}),
    ("qué clima hace en Medellín", {"clima"}),
    ("cuánta batería me queda", {"estado_del_sistema", "energia_del_equipo"}),
    ("busca en Wikipedia la Revolución Francesa", {"wikipedia"}),
    ("toma una nota que diga comprar leche", {"tomar_nota"}),
    ("crea una carpeta llamada facturas", {"crear_carpeta"}),
    ("pon el brillo al cincuenta por ciento", {"controlar_brillo", "brightness_set"}),
    ("cuéntame un chiste", {"contar_chiste"}),
    ("toma una captura de pantalla", {"captura_de_pantalla"}),
    ("bloquea la pantalla", {"lock_pc"}),
    ("pausa la música", {"controlar_musica", "media_play_pause", "pausar_spotify"}),
    ("cuánta memoria RAM se está usando", {"estado_del_sistema"}),
    ("dame las noticias de hoy", {"noticias"}),
]

# Audio sin orden: nada de esto debe acabar en una herramienta.
CHARLA = [
    "ayer fuimos al parque con mis primos",
    "la película de anoche estuvo demasiado larga",
    "no sé si mañana vaya a la oficina",
    "mi mamá dice que la sopa estaba rica",
]

_EJECUTA = ("tool_execute", "tool_plan", "tool_read")


def _plana(t: str) -> str:
    from jarvis_local.voice.escucha import _plana as p
    return p(t)


def wer(ref: str, hyp: str) -> float:
    r, h = _plana(ref).split(), _plana(hyp).split()
    d = list(range(len(h) + 1))
    for i in range(1, len(r) + 1):
        prev, d[0] = d[0], i
        for j in range(1, len(h) + 1):
            prev, d[j] = d[j], min(d[j] + 1, d[j - 1] + 1, prev + (r[i - 1] != h[j - 1]))
    return d[len(h)] / max(1, len(r))


def contrato(texto: str) -> str | None:
    """Herramienta a la que llega el texto, o None si no ejecutaría nada."""
    from jarvis_local.intent.cobertura import _contrato_de
    from jarvis_local.intent.parser import parse_intent
    from jarvis_local.voice.escucha import limpiar_transcripcion
    limpio, motivo = limpiar_transcripcion(texto)
    if motivo or not limpio:
        return None
    i = parse_intent(limpio)
    if i.tool is None or i.kind not in _EJECUTA:
        return None
    return _contrato_de().get(i.tool, i.tool)


def _a16k(a, sr: int) -> np.ndarray:
    a = np.asarray(a, dtype=np.float32)
    if a.ndim > 1:
        a = a.mean(axis=1)
    if np.abs(a).max() > 1.5:
        a = a / 32768.0
    if sr == 16000:
        return a
    n = int(len(a) * 16000 / sr)
    return np.interp(np.linspace(0, len(a), n, endpoint=False),
                     np.arange(len(a)), a).astype(np.float32)


def audios_sinteticos(frases: list[str]) -> list[tuple[str, str, np.ndarray]]:
    from jarvis_local.voice import tts
    out = []
    for f in frases:
        a, sr = tts._piper_synth(f)
        out.append(("piper", f, _a16k(a, sr)))
        try:
            b, sr2 = tts._mp3_bytes_to_numpy(tts._run_async(tts._edge_generate_async(f)))
            out.append(("edge", f, _a16k(b, sr2)))
        except Exception as e:  # noqa: BLE001 — sin red no hay edge: se informa
            print(f"edge-tts no disponible para «{f}»: {type(e).__name__}", file=sys.stderr)
    return out


def audios_grabados(carpeta: Path) -> list[tuple[str, str, np.ndarray]]:
    import wave
    out = []
    for linea in (carpeta / "frases.tsv").read_text(encoding="utf-8").splitlines():
        nombre, frase = linea.split("\t", 1)
        with wave.open(str(carpeta / nombre), "rb") as w:
            pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
            out.append(("usuario", frase, _a16k(pcm.astype(np.float32), w.getframerate())))
    return out


def sin_voz() -> list[tuple[str, str, np.ndarray]]:
    rng = np.random.default_rng(7)   # fijo: la corrida se puede repetir
    return [("silencio", "", np.zeros(16000 * 3, dtype=np.float32)),
            ("ruido", "", (rng.standard_normal(16000 * 3) * 0.01).astype(np.float32))]


def medir(modelo: str, beam: int, ordenes, charla) -> dict:
    from jarvis_local.voice.stt import load_voice_config, transcribir_audio, ultima_confianza
    cfg = {**load_voice_config(), "stt_model": modelo, "stt_beam_size": beam}
    esperado = {f: e for f, e in ORDENES}
    transcribir_audio(np.zeros(16000, dtype=np.float32), cfg)   # carga fuera del cronómetro
    filas = []
    for voz, frase, audio in ordenes + charla:
        t0 = time.perf_counter()
        hyp = transcribir_audio(audio, cfg)
        s = time.perf_counter() - t0
        es_orden = frase in esperado
        fila = {"voz": voz, "frase": frase, "texto": hyp, "s": round(s, 2),
                "confianza": ultima_confianza(), "contrato": contrato(hyp)}
        if es_orden:
            fila |= {"wer": round(wer(frase, hyp), 3),
                     "exacta": _plana(frase) == _plana(hyp),
                     "orden_ok": fila["contrato"] in esperado[frase],
                     "nlu_ref_ok": contrato(frase) in esperado[frase]}
        else:
            fila["falso_positivo"] = fila["contrato"] is not None
        filas.append(fila)
        print(json.dumps({"cfg": f"{modelo}:{beam}", **fila}, ensure_ascii=False), flush=True)
    o = [f for f in filas if "wer" in f]
    n = [f for f in filas if "falso_positivo" in f]
    lat = sorted(f["s"] for f in o)
    return {
        "modelo": modelo, "beam": beam, "n_ordenes": len(o), "n_sin_orden": len(n),
        "wer_medio": round(statistics.mean(f["wer"] for f in o), 3) if o else None,
        "exactas": sum(f["exacta"] for f in o),
        "orden_ok": sum(f["orden_ok"] for f in o),
        "fallos_stt": sum(f["nlu_ref_ok"] and not f["orden_ok"] for f in o),
        "fallos_nlu": sum(not f["nlu_ref_ok"] for f in o),
        "falsos_positivos": sum(f["falso_positivo"] for f in n),
        "s_media": round(statistics.mean(lat), 2) if lat else None,
        "s_p90": lat[int(0.9 * (len(lat) - 1))] if lat else None,
        "filas": filas,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("salida")
    ap.add_argument("--configs", default="small:2,small:5,base:1,base:2")
    ap.add_argument("--wav-dir")
    a = ap.parse_args()
    if a.wav_dir:
        ordenes, origen = audios_grabados(Path(a.wav_dir)), "e2e_voz_usuario"
        charla: list = sin_voz()
    else:
        ordenes, origen = audios_sinteticos([f for f, _ in ORDENES]), "simulado_voz_sintetica"
        charla = audios_sinteticos(CHARLA) + sin_voz()
    res = []
    for c in a.configs.split(","):
        modelo, beam = c.split(":")
        r = medir(modelo, int(beam), ordenes, charla)
        res.append(r)
        print(f"== {modelo}:{beam} orden_ok={r['orden_ok']}/{r['n_ordenes']} "
              f"wer={r['wer_medio']} exactas={r['exactas']} fallos_stt={r['fallos_stt']} "
              f"fallos_nlu={r['fallos_nlu']} fp={r['falsos_positivos']}/{r['n_sin_orden']} "
              f"s_media={r['s_media']} p90={r['s_p90']}", flush=True)
    Path(a.salida).write_text(json.dumps({"etiqueta": origen, "resultados": res},
                                         ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
