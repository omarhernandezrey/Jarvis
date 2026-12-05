"""Escucha manos libres: Jarvis oye el micrófono todo el rato y actúa al oír su nombre.

A diferencia del `ContinuousVoiceController` de la CLI (fragmentos fijos de 2 s que
parten las frases por la mitad: «Jar-» | «vis qué hora es»), aquí se escucha por FRASES
COMPLETAS: un segmentador corta el flujo continuo cuando el usuario calla, y solo
entonces se transcribe con Whisper (con el beam de la config: prima la precisión).

Tres piezas, de la más pura a la más sucia:

- `SegmentadorDeFrases`: lógica pura (audio -> frases). El tiempo se cuenta en muestras.
- `DecisorDeActivacion`: lógica pura (texto -> ignorar / orden / «te escucho»), con el
  reloj inyectable.
- `EscuchaManosLibres`: el micrófono, los hilos y las pausas. Todo lo externo (stream,
  STT) es inyectable, así que se prueba sin micrófono ni Whisper.
"""
from __future__ import annotations

import contextlib
import enum
import logging
import queue
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import NamedTuple

import numpy as np
from PySide6.QtCore import QObject, Signal

from jarvis_local.voice.continuous import _normalize, extract_command_after_wake_word

log = logging.getLogger(__name__)

SR = 16000
BLOQUE = 1024

# ── segmentador ─────────────────────────────────────────────────────────
UMBRAL_MINIMO = 0.0008          # por debajo de esto nunca es voz (micro silenciado)
FACTOR_SOBRE_EL_RUIDO = 3.0
PERCENTIL_DE_RUIDO = 20         # suelo = nivel bajo de la ventana móvil
VENTANA_RUIDO_S = 5.0
INICIO_VOZ_S = 0.15             # voz sostenida para dar la frase por empezada
PRE_ROLL_S = 0.4                # audio previo al inicio: no comerse la «J»
SILENCIO_FIN_S = 0.7
TOPE_FRASE_S = 15.0
VOZ_MINIMA_S = 0.3              # menos voz que esto es un golpe, no una frase


def _num(valor, defecto: float, minimo: float, maximo: float) -> float:
    try:
        n = float(valor)
    except (TypeError, ValueError):
        return defecto
    if n != n:
        return defecto
    return min(maximo, max(minimo, n))


def _rms(bloque: np.ndarray) -> float:
    if len(bloque) == 0:
        return 0.0
    return float(np.sqrt(np.mean(bloque * bloque)))


class SegmentadorDeFrases:
    """Corta un flujo continuo de audio (bloques float32 mono) en frases completas.

    El suelo de ruido es un percentil bajo de una ventana móvil de unos segundos y NO
    se actualiza mientras se habla (una frase larga no sube el umbral hasta quedarse
    callada). `alimentar` devuelve el audio de la frase si este bloque la cierra.
    """

    def __init__(self, sample_rate: int = SR, *, umbral_minimo: float = UMBRAL_MINIMO,
                 silencio_s: float = SILENCIO_FIN_S, tope_s: float = TOPE_FRASE_S) -> None:
        self.sr = int(_num(sample_rate, SR, 8000, 96000))
        self._umbral_minimo = _num(umbral_minimo, UMBRAL_MINIMO, 1e-5, 0.5)
        self._silencio = int(_num(silencio_s, SILENCIO_FIN_S, 0.2, 5.0) * self.sr)
        self._tope = int(_num(tope_s, TOPE_FRASE_S, 2.0, 60.0) * self.sr)
        self._inicio = int(INICIO_VOZ_S * self.sr)
        self._pre_roll = int(PRE_ROLL_S * self.sr)
        self._ruido: deque[tuple[float, int]] = deque()   # (nivel, muestras)
        self._ruido_muestras = 0
        self.reiniciar()

    @classmethod
    def desde_config(cls, cfg: dict | None, sample_rate: int = SR):
        cfg = cfg or {}
        silencio_ms = _num(cfg.get("stt_silence_ms"), SILENCIO_FIN_S * 1000, 300, 5000)
        return cls(sample_rate, umbral_minimo=cfg.get("stt_vad_min_threshold", UMBRAL_MINIMO),
                   silencio_s=silencio_ms / 1000.0)

    def reiniciar(self) -> None:
        """Descarta la frase a medias (pausa del micrófono). Conserva el suelo de ruido."""
        self._previo: deque[np.ndarray] = deque()          # anillo de bloques recientes
        self._previo_muestras = 0
        self._frase: list[np.ndarray] = []
        self._hablando = False
        self._seguida = 0           # muestras de voz seguidas aún sin confirmar
        self._silencio_seguido = 0
        self._voz = 0               # muestras con voz dentro de la frase
        self._muestras_frase = 0

    # ── estado visible ──────────────────────────────────────────────────
    @property
    def hablando(self) -> bool:
        return self._hablando

    @property
    def suelo(self) -> float:
        if not self._ruido:
            return 0.0
        niveles = np.fromiter((n for n, _ in self._ruido), dtype=np.float64)
        return float(np.percentile(niveles, PERCENTIL_DE_RUIDO))

    @property
    def umbral(self) -> float:
        return max(self._umbral_minimo, self.suelo * FACTOR_SOBRE_EL_RUIDO)

    def _anotar_ruido(self, nivel: float, n: int) -> None:
        self._ruido.append((nivel, n))
        self._ruido_muestras += n
        limite = int(VENTANA_RUIDO_S * self.sr)
        while self._ruido_muestras > limite and len(self._ruido) > 1:
            _, viejo = self._ruido.popleft()
            self._ruido_muestras -= viejo

    # ── núcleo ──────────────────────────────────────────────────────────
    def alimentar(self, bloque) -> np.ndarray | None:
        b = np.asarray(bloque, dtype=np.float32).reshape(-1)
        n = len(b)
        if n == 0:
            return None
        nivel = _rms(b)
        umbral = self.umbral          # el de ANTES de este bloque
        con_voz = nivel > umbral

        if not self._hablando:
            self._anotar_ruido(nivel, n)
            self._previo.append(b)
            self._previo_muestras += n
            self._seguida = self._seguida + n if con_voz else 0
            if self._seguida >= self._inicio:
                # El anillo guarda el pre-roll más el arranque ya oído.
                self._hablando = True
                self._frase = list(self._previo)
                self._muestras_frase = self._previo_muestras
                self._voz = self._seguida
                self._silencio_seguido = 0
                self._previo.clear()
                self._previo_muestras = 0
                return self._cerrar_si_toca()
            tope = self._pre_roll + self._inicio + BLOQUE
            while self._previo_muestras > tope and len(self._previo) > 1:
                self._previo_muestras -= len(self._previo.popleft())
            return None

        self._frase.append(b)
        self._muestras_frase += n
        if con_voz:
            self._voz += n
            self._silencio_seguido = 0
        else:
            self._silencio_seguido += n
        return self._cerrar_si_toca()

    def _cerrar_si_toca(self) -> np.ndarray | None:
        if self._silencio_seguido < self._silencio and self._muestras_frase < self._tope:
            return None
        voz_s = self._voz / float(self.sr)
        audio = np.concatenate(self._frase) if self._frase else None
        self.reiniciar()
        if audio is None or voz_s < VOZ_MINIMA_S:
            return None
        return audio


# ── decisor ─────────────────────────────────────────────────────────────
def _con_tildes(texto: str, cmd: str) -> str:
    """`extract_command_after_wake_word` devuelve el comando sin tildes; se recupera el
    original (las últimas N palabras de la frase) para que el chat reciba «qué», no «que»."""
    n = len(cmd.split())
    palabras = texto.split()
    if 0 < n <= len(palabras):
        original = " ".join(palabras[-n:])
        if _normalize(original) == cmd:
            return original
    return cmd


class Estado(enum.Enum):
    ESPERANDO = "esperando"         # solo actúa si oye «Jarvis»
    ATENTO = "atento"               # dijo solo «Jarvis»: la siguiente frase es la orden
    CONVERSACION = "conversacion"   # Jarvis acaba de responder: se puede seguir hablando


class Accion(enum.Enum):
    IGNORAR = "ignorar"
    ORDEN = "orden"
    ATENTO = "atento"               # contestar «te escucho»


class Decision(NamedTuple):
    accion: Accion
    texto: str = ""


class DecisorDeActivacion:
    """Decide qué hacer con cada frase transcrita. Sin audio ni hilos: reloj inyectable."""

    def __init__(self, *, atento_s: float = 8.0, seguimiento_s: float = 6.0,
                 reloj: Callable[[], float] = time.monotonic) -> None:
        self._atento_s = _num(atento_s, 8.0, 1.0, 60.0)
        self._seguimiento_s = _num(seguimiento_s, 6.0, 0.0, 60.0)
        self._reloj = reloj
        self._estado = Estado.ESPERANDO
        self._vence = 0.0

    @property
    def estado(self) -> Estado:
        self._expirar()
        return self._estado

    def _expirar(self) -> None:
        if self._estado is not Estado.ESPERANDO and self._reloj() >= self._vence:
            self._estado = Estado.ESPERANDO

    def _abrir(self, estado: Estado) -> None:
        self._estado = estado
        self._vence = self._reloj() + (
            self._atento_s if estado is Estado.ATENTO else self._seguimiento_s)

    def respuesta_terminada(self) -> None:
        """Jarvis acaba de responder: abre la ventana de conversación (si está activa)."""
        if self._seguimiento_s > 0:
            self._abrir(Estado.CONVERSACION)

    def reiniciar_ventana(self) -> None:
        """La ventana se cuenta desde que Jarvis calla (no mientras habla)."""
        self._expirar()
        if self._estado is not Estado.ESPERANDO:
            self._abrir(self._estado)

    def procesar(self, texto: str) -> Decision:
        self._expirar()
        texto = (texto or "").strip()
        if not texto:
            return Decision(Accion.IGNORAR)
        cmd = extract_command_after_wake_word(texto)
        previo, self._estado = self._estado, Estado.ESPERANDO

        if cmd is None:
            if previo is Estado.ESPERANDO:
                return Decision(Accion.IGNORAR)
            return Decision(Accion.ORDEN, texto)      # ventana abierta: sin «Jarvis»
        if cmd:
            return Decision(Accion.ORDEN, _con_tildes(texto, cmd))
        # Solo «Jarvis».
        self._abrir(Estado.ATENTO)
        if previo is Estado.ATENTO:
            return Decision(Accion.IGNORAR)           # ya estaba atento: no repetir
        return Decision(Accion.ATENTO)


# ── escucha real ────────────────────────────────────────────────────────
GRACIA_TRAS_HABLAR_S = 0.5      # tras callar Jarvis, el eco aún suena en la sala
TICK_S = 0.1
BACKOFF_S = (2.0, 4.0, 8.0, 15.0, 30.0)
AVISO_REPETIDO_S = 120.0


def _stream_real(callback, dispositivo):
    import sounddevice as sd
    return sd.InputStream(samplerate=SR, channels=1, dtype="int16", blocksize=BLOQUE,
                          callback=callback, device=dispositivo)


def _stt_real(audio: np.ndarray, cfg: dict) -> str:
    from jarvis_local.voice import escucha
    from jarvis_local.voice.stt import transcribir_audio
    audio, info = escucha.preparar_audio(audio, SR)
    if not info["hay_voz"]:
        return ""
    crudo = transcribir_audio(audio, cfg)
    texto, _descarte = escucha.limpiar_transcripcion(crudo)
    return texto


class EscuchaManosLibres(QObject):
    """Micrófono siempre abierto + segmentador + Whisper + decisor.

    Señales (se emiten desde hilos propios: conectar a slots de QObject):
      orden(str)   orden lista para el chat
      atento()     dijo solo «Jarvis»: contestar «te escucho»
      nivel(float) nivel de voz 0..1 para animar el reactor
      aviso(str)   problema accionable (micrófono) o pista al usuario
    """

    orden = Signal(str)
    atento = Signal()
    nivel = Signal(float)
    aviso = Signal(str)

    def __init__(self, voice, chat_ocupado: Callable[[], bool], *,
                 cargar_config: Callable[[], dict] | None = None,
                 abrir_stream: Callable | None = None,
                 transcribir: Callable[[np.ndarray, dict], str] | None = None,
                 reloj: Callable[[], float] = time.monotonic,
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._voice = voice
        self._chat_ocupado = chat_ocupado
        self._cargar_config = cargar_config or _config_voz
        self._abrir_stream = abrir_stream or _stream_real
        self._transcribir = transcribir or _stt_real
        self._reloj = reloj

        cfg = self._cfg()
        self._seg = SegmentadorDeFrases.desde_config(cfg, SR)
        self._decisor = DecisorDeActivacion(
            seguimiento_s=_num(cfg.get("seguimiento_s"), 6.0, 0.0, 60.0), reloj=reloj)
        self._lock = threading.Lock()        # decisor + segmentador
        self._corriendo = threading.Event()
        self._cola: queue.Queue[np.ndarray] = queue.Queue(maxsize=3)
        self._hilo_supervisor: threading.Thread | None = None
        self._hilo_stt: threading.Thread | None = None
        self._stream = None
        self._pausado = False
        self._callado_hasta = 0.0
        self._hay_nivel = False
        self._ultimo_aviso: tuple[str, float] = ("", 0.0)

    # ── API ─────────────────────────────────────────────────────────────
    @property
    def activa(self) -> bool:
        return self._corriendo.is_set()

    def iniciar(self) -> None:
        if self._corriendo.is_set():
            return
        self._corriendo.set()
        self._hilo_stt = threading.Thread(target=self._bucle_stt, name="manos-libres-stt",
                                          daemon=True)
        self._hilo_supervisor = threading.Thread(target=self._bucle_supervisor,
                                                 name="manos-libres", daemon=True)
        self._hilo_stt.start()
        self._hilo_supervisor.start()

    def detener(self) -> None:
        self._corriendo.clear()
        with contextlib.suppress(queue.Full):
            self._cola.put_nowait(None)      # type: ignore[arg-type]  # despierta al STT
        for h in (self._hilo_supervisor, self._hilo_stt):
            if h is not None and h is not threading.current_thread():
                h.join(timeout=3.0)
        self._cerrar_stream()

    def respuesta_terminada(self) -> None:
        with self._lock:
            self._decisor.respuesta_terminada()

    # ── utilidades ──────────────────────────────────────────────────────
    def _cfg(self) -> dict:
        try:
            cfg = self._cargar_config()
            return cfg if isinstance(cfg, dict) else {}
        except Exception:
            log.exception("manos libres: no se pudo leer la config de voz")
            return {}

    def _avisar(self, msg: str) -> None:
        texto, cuando = self._ultimo_aviso
        ahora = self._reloj()
        if texto == msg and ahora - cuando < AVISO_REPETIDO_S:
            return
        self._ultimo_aviso = (msg, ahora)
        self.aviso.emit(msg)

    def _mic_ocupado_por_pulsar(self) -> bool:
        try:
            return getattr(self._voice, "micState", "inactive") != "inactive"
        except Exception:
            return False

    def _jarvis_habla(self) -> bool:
        try:
            return bool(getattr(self._voice, "speaking", False))
        except Exception:
            return False

    def _ocupado(self) -> bool:
        try:
            return bool(self._chat_ocupado())
        except Exception:
            return False

    def _debe_pausar(self) -> bool:
        """True mientras no se debe procesar audio (y se tira lo que haya a medias)."""
        ahora = self._reloj()
        if self._jarvis_habla():
            self._callado_hasta = ahora + GRACIA_TRAS_HABLAR_S
            return True
        return ahora < self._callado_hasta or self._ocupado() or self._mic_ocupado_por_pulsar()

    # ── hilo de PortAudio ───────────────────────────────────────────────
    def _callback(self, indata, frames, time_info, status) -> None:
        try:
            mono = np.asarray(indata)[:, 0].astype(np.float32) / 32768.0
            pausa = self._debe_pausar()
            with self._lock:
                if pausa:
                    if not self._pausado:
                        self._pausado = True
                        self._seg.reiniciar()
                    frase = None
                else:
                    if self._pausado:
                        # Jarvis calló: las ventanas abiertas se cuentan desde ahora.
                        self._pausado = False
                        self._decisor.reiniciar_ventana()
                    frase = self._seg.alimentar(mono)
                hablando = self._seg.hablando
            self._emitir_nivel(_rms(mono) if hablando and not pausa else 0.0)
            if frase is not None:
                try:
                    self._cola.put_nowait(frase)
                except queue.Full:
                    log.warning("manos libres: STT atrasado, se descarta una frase")
        except Exception:
            log.exception("manos libres: fallo en el callback de audio")

    def _emitir_nivel(self, rms: float) -> None:
        if rms <= 0.0 and not self._hay_nivel:
            return
        self._hay_nivel = rms > 0.0
        self.nivel.emit(min(1.0, rms * 6.0))

    # ── hilo supervisor: abre/cierra el stream ──────────────────────────
    def _bucle_supervisor(self) -> None:
        fallos = 0
        proximo = 0.0
        while self._corriendo.is_set():
            try:
                if self._mic_ocupado_por_pulsar():
                    # El 🎤 va a abrir su propio stream: no competir por el micro.
                    self._cerrar_stream()
                elif self._stream is None and time.monotonic() >= proximo:
                    if self._abrir():
                        fallos = 0
                    else:
                        proximo = time.monotonic() + BACKOFF_S[min(fallos, len(BACKOFF_S) - 1)]
                        fallos += 1
            except Exception:
                log.exception("manos libres: fallo en el supervisor")
            self._corriendo.wait(TICK_S)
        self._cerrar_stream()

    def _abrir(self) -> bool:
        cfg = self._cfg()
        try:
            from jarvis_local.ui.hud.voice_service import VoiceService
            dispositivo = VoiceService._dispositivo(cfg)  # noqa: SLF001 — misma regla que el 🎤
        except Exception:
            dispositivo = None
        try:
            stream = self._abrir_stream(self._callback, dispositivo)
            stream.start()
        except Exception as e:  # noqa: BLE001
            log.warning("manos libres: no se pudo abrir el micrófono: %s", e)
            self._avisar("No pude abrir el micrófono para escucharte sin pulsar. Revisa que "
                         "esté conectado y que ninguna otra aplicación lo tenga bloqueado; "
                         "reintento solo.")
            return False
        self._stream = stream
        with self._lock:
            self._seg.reiniciar()
        return True

    def _cerrar_stream(self) -> None:
        stream, self._stream = self._stream, None
        if stream is None:
            return
        try:
            stream.stop()
            stream.close()
        except Exception:  # noqa: BLE001
            pass
        self._emitir_nivel(0.0)

    # ── hilo de transcripción ───────────────────────────────────────────
    def _bucle_stt(self) -> None:
        while self._corriendo.is_set():
            try:
                audio = self._cola.get(timeout=0.5)
            except queue.Empty:
                continue
            if audio is None or not self._corriendo.is_set():
                continue
            try:
                self.procesar_frase(audio)
            except Exception as e:  # noqa: BLE001 — Whisper roto: avisar, seguir vivo
                log.exception("manos libres: fallo transcribiendo")
                self._avisar(f"No pude transcribir lo que dijiste: {e}")

    def procesar_frase(self, audio: np.ndarray) -> None:
        """Transcribe una frase completa y aplica el decisor (hilo de STT)."""
        texto = self._transcribir(audio, self._cfg())
        if not texto:
            return
        if self._debe_pausar():
            log.info("manos libres: frase descartada, Jarvis ocupado: %r", texto[:80])
            return
        with self._lock:
            decision = self._decisor.procesar(texto)
        log.info("manos libres: %r -> %s", texto[:120], decision.accion.value)
        if decision.accion is Accion.ORDEN:
            self.orden.emit(decision.texto)
        elif decision.accion is Accion.ATENTO:
            self.atento.emit()


def _config_voz() -> dict:
    from jarvis_local.voice.stt import load_voice_config
    return load_voice_config()
