"""Graba tu voz diciendo las frases del banco de STT (PLAN_CEREBRO §5.11).

El banco `scripts/bench_stt.py` solo puede medir con voz sintética en esta
máquina. Con esto grabas tus propias muestras y lo repites con tu voz:

  python scripts/grabar_frases_stt.py ~/stt_mi_voz          # graba
  python scripts/bench_stt.py salida.json --wav-dir ~/stt_mi_voz

Por cada frase: Enter, la dices, y se graban N segundos (por defecto 4).
Escribe «r» y Enter para repetir la última, o «q» para terminar.
Los WAV se quedan en la carpeta que indiques y no salen de tu equipo.
"""
from __future__ import annotations

import argparse
import sys
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

SR = 16000


def grabar(segundos: float):
    import sounddevice as sd
    audio = sd.rec(int(segundos * SR), samplerate=SR, channels=1, dtype="int16")
    sd.wait()
    return audio.ravel()


def guardar(ruta: Path, pcm) -> None:
    with wave.open(str(ruta), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())


def main() -> int:
    from scripts.bench_stt import ORDENES
    ap = argparse.ArgumentParser()
    ap.add_argument("carpeta")
    ap.add_argument("--segundos", type=float, default=4.0)
    a = ap.parse_args()
    carpeta = Path(a.carpeta).expanduser()
    carpeta.mkdir(parents=True, exist_ok=True)
    filas: list[str] = []
    i = 0
    frases = [f for f, _ in ORDENES]
    while i < len(frases):
        frase = frases[i]
        r = input(f"[{i + 1}/{len(frases)}] Enter y di: «{frase}»  (q = salir) ").strip().lower()
        if r == "q":
            break
        if r == "r" and i > 0:
            i -= 1
            filas.pop()
            continue
        nombre = f"frase_{i + 1:02d}.wav"
        guardar(carpeta / nombre, grabar(a.segundos))
        filas.append(f"{nombre}\t{frase}")
        i += 1
    (carpeta / "frases.tsv").write_text("\n".join(filas) + "\n", encoding="utf-8")
    print(f"{len(filas)} frases en {carpeta}. Ahora: "
          f"python scripts/bench_stt.py salida.json --wav-dir {carpeta}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
