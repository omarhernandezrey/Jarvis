"""Escucha: cuándo terminó de hablar el usuario, cómo se prepara el audio y qué
transcripciones no son de fiar.

Módulo puro (solo numpy): no abre el micrófono ni carga Whisper, así que se
prueba con audio sintético. Lo usa el servicio de voz del HUD
(`jarvis_local/ui/hud/voice_service.py`).

Todo el audio que entra aquí es mono, `float32` en el rango [-1, 1].
"""
from __future__ import annotations

import json
import re
import time
import unicodedata

import numpy as np

# ── resultados del detector ─────────────────────────────────────────────
SIGUE = "sigue"
FIN_DE_FRASE = "fin_de_frase"   # habló y luego calló el tiempo configurado
SIN_VOZ = "sin_voz"             # pasó el plazo y no se oyó a nadie
TOPE = "tope"                   # se alcanzó la duración máxima

# Por debajo de esto no se considera voz ni con un suelo de ruido nulo (un
# micrófono silenciado entrega ceros exactos).
UMBRAL_MINIMO = 0.0008
# La voz debe superar el suelo de ruido por este factor.
FACTOR_SOBRE_EL_RUIDO = 3.0
# El suelo de ruido es este percentil de los niveles oídos en la grabación.
PERCENTIL_DE_RUIDO = 5
# Voz seguida necesaria para dar por empezada la frase (descarta un golpe o
# un clic del propio botón).
VOZ_MINIMA_S = 0.15

SILENCIO_MS_POR_DEFECTO = 1200
SIN_VOZ_S_POR_DEFECTO = 6.0
TOPE_S_POR_DEFECTO = 30.0


def _numero(valor, defecto: float, minimo: float, maximo: float) -> float:
    try:
        n = float(valor)
    except (TypeError, ValueError):
        return defecto
    if n != n:                      # NaN
        return defecto
    return min(maximo, max(minimo, n))


def rms(bloque) -> float:
    if bloque is None or len(bloque) == 0:
        return 0.0
    b = np.asarray(bloque, dtype=np.float32)
    return float(np.sqrt(np.mean(b * b)))


class DetectorFinDeFrase:
    """Decide, bloque a bloque, si el usuario ya terminó de hablar.

    El tiempo se cuenta en MUESTRAS recibidas, no con el reloj: el resultado
    depende solo del audio (y los tests son deterministas).

    El suelo de ruido sale de los bloques más silenciosos de la propia
    grabación (un percentil bajo, no el mínimo: un bloque suelto de ceros no
    lo hunde), así que se adapta al ambiente sin depender de una calibración
    guardada, y no sube mientras se habla: una frase larga no acaba tratada
    como silencio.

    Voz y silencio se RECUENTAN en cada bloque sobre todo lo oído, con el
    suelo actual: si el usuario habla nada más pulsar, los primeros bloques
    marcan un suelo alto (aún no se ha oído silencio) y solo se reconocen como
    voz, con efecto retroactivo, cuando llega la primera pausa.
    """

    def __init__(self, sample_rate: int = 16000,
                 silencio_ms: float = SILENCIO_MS_POR_DEFECTO,
                 sin_voz_s: float = SIN_VOZ_S_POR_DEFECTO,
                 tope_s: float = TOPE_S_POR_DEFECTO,
                 umbral_minimo: float = UMBRAL_MINIMO) -> None:
        self.sample_rate = int(_numero(sample_rate, 16000, 8000, 96000))
        self._silencio = _numero(silencio_ms, SILENCIO_MS_POR_DEFECTO, 300, 5000) / 1000.0
        self._sin_voz = _numero(sin_voz_s, SIN_VOZ_S_POR_DEFECTO, 2, 30)
        self._tope = _numero(tope_s, TOPE_S_POR_DEFECTO, 3, 120)
        self._umbral_minimo = _numero(umbral_minimo, UMBRAL_MINIMO, 1e-5, 0.5)
        self._niveles: list[float] = []
        self._segundos: list[float] = []
        self._muestras = 0
        self._silencio_seguido = 0.0
        self.hubo_voz = False
        self.nivel = 0.0
        self.pico = 0.0
        self.resultado = SIGUE

    @classmethod
    def desde_config(cls, cfg: dict | None, sample_rate: int = 16000):
        cfg = cfg or {}
        return cls(sample_rate=sample_rate,
                   silencio_ms=cfg.get("stt_silence_ms"),
                   sin_voz_s=cfg.get("stt_no_speech_s"),
                   tope_s=cfg.get("stt_max_duration"),
                   umbral_minimo=cfg.get("stt_vad_min_threshold"))

    @property
    def duracion(self) -> float:
        return self._muestras / float(self.sample_rate)

    @property
    def suelo(self) -> float:
        if not self._niveles:
            return 0.0
        return float(np.percentile(self._niveles, PERCENTIL_DE_RUIDO))

    @property
    def umbral(self) -> float:
        return max(self._umbral_minimo, self.suelo * FACTOR_SOBRE_EL_RUIDO)

    def alimentar(self, bloque) -> str:
        """Añade un bloque y devuelve SIGUE, FIN_DE_FRASE, SIN_VOZ o TOPE.

        Una vez que termina, sigue devolviendo el mismo resultado."""
        if self.resultado != SIGUE:
            return self.resultado
        n = len(bloque)
        if n == 0:
            return SIGUE
        seg = n / float(self.sample_rate)
        self._muestras += n
        ahora = self.duracion
        nivel = rms(bloque)
        self.nivel = nivel
        self.pico = max(self.pico, float(np.max(np.abs(bloque))))

        self._niveles.append(nivel)
        self._segundos.append(seg)
        self._recontar()

        if self.hubo_voz and self._silencio_seguido >= self._silencio:
            self.resultado = FIN_DE_FRASE
        elif not self.hubo_voz and ahora >= self._sin_voz:
            self.resultado = SIN_VOZ
        elif ahora >= self._tope:
            self.resultado = TOPE
        return self.resultado


    def _recontar(self) -> None:
        """Voz oída y silencio final, medidos contra el umbral de AHORA."""
        umbral = self.umbral
        seguida = 0.0
        silencio = 0.0
        for nivel, seg in zip(self._niveles, self._segundos, strict=True):
            if nivel > umbral:
                seguida += seg
                silencio = 0.0          # el silencio cuenta desde el último sonido
                if seguida >= VOZ_MINIMA_S:
                    self.hubo_voz = True
            else:
                seguida = 0.0
                silencio += seg
        self._silencio_seguido = silencio


# ── preparación del audio ───────────────────────────────────────────────

PICO_OBJETIVO = 0.7
GANANCIA_MAXIMA = 20.0          # +26 dB: más allá solo se amplifica ruido
_TRAMO_S = 0.03
_MARGEN_S = 0.3


def preparar_audio(audio, sample_rate: int = 16000):
    """Deja el audio listo para Whisper. Devuelve `(audio, info)`.

    - Quita el desplazamiento de continua (los micrófonos integrados lo traen).
    - Recorta el silencio del principio y del final, con un margen.
    - Sube el volumen hasta un pico cómodo, con un tope de ganancia: un
      micrófono lejano entrega la voz muy baja y Whisper la descarta.

    `info`: `pico` y `rms` de entrada, `ganancia` aplicada, `segundos` finales
    y `hay_voz` (False si todo el audio es prácticamente silencio).
    """
    a = np.asarray(audio, dtype=np.float32).flatten()
    info = {"pico": 0.0, "rms": 0.0, "ganancia": 1.0,
            "segundos": round(len(a) / float(sample_rate), 2), "hay_voz": False}
    if len(a) == 0:
        return a, info
    a = a - float(np.mean(a))
    pico = float(np.max(np.abs(a)))
    info["pico"] = round(pico, 5)
    info["rms"] = round(rms(a), 5)
    if pico < UMBRAL_MINIMO:
        return a, info

    tramo = max(1, int(sample_rate * _TRAMO_S))
    n_tramos = len(a) // tramo
    if n_tramos >= 4:
        niveles = np.sqrt(np.mean(
            a[:n_tramos * tramo].reshape(n_tramos, tramo) ** 2, axis=1))
        suelo = float(np.percentile(niveles, 10))
        umbral = max(UMBRAL_MINIMO, suelo * FACTOR_SOBRE_EL_RUIDO)
        con_voz = np.nonzero(niveles > umbral)[0]
        if len(con_voz) == 0:
            return a, info
        margen = int(sample_rate * _MARGEN_S)
        ini = max(0, int(con_voz[0]) * tramo - margen)
        fin = min(len(a), (int(con_voz[-1]) + 1) * tramo + margen)
        a = a[ini:fin]
        pico = float(np.max(np.abs(a)))

    info["hay_voz"] = True
    ganancia = min(GANANCIA_MAXIMA, PICO_OBJETIVO / pico) if pico > 0 else 1.0
    if ganancia > 1.0:
        a = a * np.float32(ganancia)
        info["ganancia"] = round(float(ganancia), 2)
    info["segundos"] = round(len(a) / float(sample_rate), 2)
    return np.clip(a, -1.0, 1.0).astype(np.float32), info


# ── transcripción ───────────────────────────────────────────────────────

# Contexto que se le da a Whisper: nombres y órdenes habituales, para que
# «Jarvis» no salga como «Yarbis» ni «Chrome» como «cron».
# PLAN_CEREBRO D3 (medido, docs/PLAN_CEREBRO.md §5.2): el contexto anterior
# («¿Cómo está el clima…? Sube el volumen…») sin ninguna app de oficina
# hacía que Whisper oyera «abre Word» como «¿cómo está el volumen?». Con los
# nombres de las apps, small acierta más frases de la misión, PERO el
# contexto contiene esas mismas frases: con órdenes que no nombra (abre
# Excel, cierra Chrome…) empata con el anterior (matriz 2, §5.2). D3 sigue
# parcial: falta armarlo desde el índice de apps instaladas.
VOCABULARIO = ("Jarvis, abre Word, WhatsApp, Chrome, Spotify, Firefox, Nautilus, "
               "LibreOffice, Telegram, Notion. Cierra Word. Sube o baja el volumen.")

# Frases que Whisper inventa cuando solo hay silencio o ruido (vienen de los
# subtítulos con los que se entrenó). Comparación sin tildes ni signos.
_INVENTADAS = (
    "subtitulos realizados por la comunidad de amara org",
    "subtitulos por la comunidad de amara org",
    "subtitulos creados por la comunidad de amara org",
    "subtitulado por la comunidad de amara org",
    "subtitulos en espanol",
    "gracias por ver el video",
    "gracias por ver",
    "muchas gracias por ver el video",
    "suscribete",
    "suscribete al canal",
    "no olvides suscribirte",
    "hasta la proxima",
    "musica",
    "aplausos",
)

MOTIVO_VACIA = "vacia"
MOTIVO_INVENTADA = "frase inventada por el reconocedor"


def _plana(texto: str) -> str:
    t = unicodedata.normalize("NFKD", texto.lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9ñ ]+", " ", t)).strip()


_INVENTADAS_PLANAS = frozenset(_INVENTADAS) | {_plana(VOCABULARIO)}


def limpiar_transcripcion(texto: str | None) -> tuple[str, str]:
    """Devuelve `(texto, motivo_de_descarte)`; el motivo es "" si vale."""
    limpio = re.sub(r"\s+", " ", texto or "").strip()
    plano = _plana(limpio)
    if len(plano) < 2:
        return "", MOTIVO_VACIA
    if plano in _INVENTADAS_PLANAS:
        return "", MOTIVO_INVENTADA
    return limpio, ""


# ── registro de lo que se oyó ───────────────────────────────────────────

_TAMANO_MAXIMO_REGISTRO = 1_000_000


def ruta_registro():
    from jarvis_local import config
    return config.BASE_DIR / "logs" / "voz.jsonl"


MAX_AUDIOS_GUARDADOS = 50


def guardar_audio_si_pedido(audio, sr: int) -> str | None:
    """Guarda la frase en `logs/voz_audio/*.wav` SOLO si el usuario lo pidió
    con `JARVIS_GUARDAR_AUDIO=1` (PLAN_CEREBRO D5): sin la grabación, un
    «Word» oído como «volumen» no se puede reproducir ni medir. Es voz del
    usuario: por defecto no se guarda nada, y se conservan solo las
    últimas `MAX_AUDIOS_GUARDADOS`. Nunca lanza. Devuelve el nombre o None."""
    import os
    if os.environ.get("JARVIS_GUARDAR_AUDIO", "").strip() != "1":
        return None
    try:
        import wave

        import numpy as np
        carpeta = ruta_registro().parent / "voz_audio"
        carpeta.mkdir(parents=True, exist_ok=True)
        nombre = time.strftime("%Y%m%d-%H%M%S") + f"-{int(time.time_ns() % 1_000_000):06d}.wav"
        pcm = (np.clip(np.asarray(audio, dtype="float32"), -1.0, 1.0) * 32767).astype("<i2")
        with wave.open(str(carpeta / nombre), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(int(sr))
            w.writeframes(pcm.tobytes())
        viejos = sorted(carpeta.glob("*.wav"))[:-MAX_AUDIOS_GUARDADOS]
        for v in viejos:
            v.unlink(missing_ok=True)
        return nombre
    except Exception:  # noqa: BLE001 — ver docstring
        return None


def registrar_escucha(datos: dict) -> None:
    """Añade una línea a `logs/voz.jsonl` con lo que pasó en un intento de
    escucha. Nunca guarda audio. Nunca lanza: el registro no tumba la voz."""
    try:
        ruta = ruta_registro()
        ruta.parent.mkdir(parents=True, exist_ok=True)
        if ruta.exists() and ruta.stat().st_size > _TAMANO_MAXIMO_REGISTRO:
            ruta.replace(ruta.with_name("voz.1.jsonl"))
        linea = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), **datos}
        with open(ruta, "a", encoding="utf-8") as f:
            f.write(json.dumps(linea, ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001 — ver docstring
        pass
