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

Interrumpir a Jarvis (`voice.interrumpir`): mientras habla o piensa el micrófono sigue
abierto. Su propia voz llega al micro por los altavoces, así que (1) el umbral de voz se
sube al nivel medido de ese eco por un factor y (2) lo transcrito se descarta si se
parece al texto que Jarvis está diciendo. Solo cortan su nombre («Jarvis», con o sin
orden detrás) y una orden de parada dicha sola («para», «espera», «silencio»…). No hay
cancelación de eco (AEC): con los altavoces muy altos o pegados al micro puede no oírte.
"""
from __future__ import annotations

import contextlib
import enum
import logging
import queue
import re
import threading
import time
from collections import deque
from collections.abc import Callable
from difflib import SequenceMatcher
from typing import NamedTuple

import numpy as np
from PySide6.QtCore import QObject, Signal

from jarvis_local.voice.continuous import (
    _WAKE_VARIANTS,
    _normalize,
    extract_command_after_wake_word,
)

log = logging.getLogger(__name__)

SR = 16000
CORTE_RAPIDO_S = 1.5        # la decisión de cortar solo necesita el arranque de la frase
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
# Mientras Jarvis habla o piensa (`breve`): un «para» es corto y hay que cortar ya.
SILENCIO_BREVE_S = 0.3
TOPE_BREVE_S = 6.0
VOZ_MINIMA_BREVE_S = 0.2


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
        self._silencio_breve = min(self._silencio, int(SILENCIO_BREVE_S * self.sr))
        self._tope_breve = min(self._tope, int(TOPE_BREVE_S * self.sr))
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
    def alimentar(self, bloque, *, piso: float = 0.0, breve: bool = False,
                  aprender_ruido: bool = True) -> np.ndarray | None:
        """`piso`: umbral mínimo extra (el eco de la voz de Jarvis). `breve`: cierra la
        frase con menos silencio (modo interrupción). `aprender_ruido=False`: el bloque
        no cuenta para el suelo de ruido (es eco, no el ruido de la sala)."""
        b = np.asarray(bloque, dtype=np.float32).reshape(-1)
        n = len(b)
        if n == 0:
            return None
        nivel = _rms(b)
        umbral = max(self.umbral, piso)   # el de ANTES de este bloque
        con_voz = nivel > umbral

        if not self._hablando:
            if aprender_ruido:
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
                return self._cerrar_si_toca(breve)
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
        return self._cerrar_si_toca(breve)

    def _cerrar_si_toca(self, breve: bool = False) -> np.ndarray | None:
        silencio = self._silencio_breve if breve else self._silencio
        tope = self._tope_breve if breve else self._tope
        if self._silencio_seguido < silencio and self._muestras_frase < tope:
            return None
        voz_s = self._voz / float(self.sr)
        audio = np.concatenate(self._frase) if self._frase else None
        self.reiniciar()
        if audio is None or voz_s < (VOZ_MINIMA_BREVE_S if breve else VOZ_MINIMA_S):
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


def _palabras(texto: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", _normalize(texto or ""))


# ── órdenes de parada y eco ─────────────────────────────────────────────
_PARADAS = frozenset({"para", "parate", "espera", "esperate", "silencio", "callate",
                      "calla", "stop"})
_RELLENO_DE_PARADA = frozenset({"ya", "por", "favor", "un", "momento", "segundo", "ahora"})
_NOMBRES = frozenset(_WAKE_VARIANTS)
MAX_PALABRAS_PARADA = 5


def es_orden_de_parada(texto: str) -> bool:
    """True si la frase ENTERA es una orden de callar («para», «Jarvis, espera un
    momento», «cállate ya»). Nunca por subcadena: «para mañana recuérdame…» no lo es."""
    palabras = _palabras(texto)
    if not palabras or len(palabras) > MAX_PALABRAS_PARADA:
        return False
    nucleo = [p for p in palabras if p not in _NOMBRES and p not in _RELLENO_DE_PARADA]
    return len(nucleo) == 1 and nucleo[0] in _PARADAS


UMBRAL_DE_ECO = 0.6             # parecido a partir del cual lo oído es la voz de Jarvis
ECO_MARGEN_PALABRAS = 4         # holgura alrededor del tramo que iba diciendo
ECO_HOLGURA = 2                 # palabras de más en la ventana (Whisper se come alguna)
ECO_MAX_PALABRAS = 40
ECO_PARECIDO_DE_PALABRA = 0.75


def _misma_palabra(a: str, b: str) -> bool:
    """Igual, o casi (Whisper oye «diesiocho» por «dieciocho»). Las palabras cortas
    tienen que coincidir enteras: «para» no es «pasa»."""
    if a == b:
        return True
    if min(len(a), len(b)) < 4 or abs(len(a) - len(b)) > 2:
        return False
    return SequenceMatcher(None, a, b).ratio() >= ECO_PARECIDO_DE_PALABRA


def _palabras_en_orden(oido: list[str], dicho: list[str]) -> int:
    """Cuántas palabras de `oido` aparecen, en el mismo orden, en `dicho` (subsecuencia
    común más larga, con `_misma_palabra`)."""
    fila = [0] * (len(dicho) + 1)
    for a in oido:
        diagonal = 0
        for j, b in enumerate(dicho, start=1):
            arriba = fila[j]
            fila[j] = diagonal + 1 if _misma_palabra(a, b) else max(arriba, fila[j - 1])
            diagonal = arriba
    return fila[-1]


def parecido_con_eco(texto: str, hablado: str, progreso: float | None = None,
                     desde: float | None = None) -> float:
    """Fracción (0..1) de las palabras transcritas que Jarvis está diciendo, en orden.

    Lo transcrito es un fragmento; se compara con ventanas de tamaño parecido del texto
    hablado y se devuelve el mejor resultado. Se cuenta por PALABRAS y no por letras:
    «Jarvis, para» no es eco de «…lluvia para…» por mucho que se parezcan las letras.

    `desde` y `progreso` son la fracción (0..1) de la locución ya pronunciada al empezar
    y al acabar la frase oída: solo se mira ese tramo (con algo de holgura), porque el
    eco solo puede ser lo que Jarvis decía en ese rato. Así un «para» del usuario no se
    confunde con un «para» que Jarvis dijo veinte segundos antes. Sin `desde` se supone
    que la frase acaba de terminar; sin ninguno, se mira el texto entero.
    """
    oido = _palabras(texto)[:ECO_MAX_PALABRAS]
    dicho = _palabras(hablado)
    if not oido or not dicho:
        return 0.0
    n = len(oido)
    if progreso is not None:
        hasta = int(_num(progreso, 1.0, 0.0, 1.0) * len(dicho))
        inicio = hasta - n if desde is None else int(_num(desde, 0.0, 0.0, 1.0) * len(dicho))
        inicio = max(0, min(inicio, hasta) - ECO_MARGEN_PALABRAS)
        dicho = dicho[inicio:hasta + ECO_MARGEN_PALABRAS] or dicho
    tam = n + ECO_HOLGURA
    mejor = 0
    for i in range(max(1, len(dicho) - tam + 1)):
        mejor = max(mejor, _palabras_en_orden(oido, dicho[i:i + tam]))
        if mejor == n:
            break
    return mejor / float(n)


class Estado(enum.Enum):
    ESPERANDO = "esperando"         # solo actúa si oye «Jarvis»
    ATENTO = "atento"               # dijo solo «Jarvis»: la siguiente frase es la orden
    CONVERSACION = "conversacion"   # Jarvis acaba de responder: se puede seguir hablando


class Accion(enum.Enum):
    IGNORAR = "ignorar"
    ORDEN = "orden"
    ATENTO = "atento"               # contestar «te escucho»
    INTERRUMPIR = "interrumpir"     # callar a Jarvis; `texto` trae la orden, si la hubo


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

    def procesar_interrupcion(self, texto: str) -> Decision:
        """Frase oída MIENTRAS Jarvis habla o piensa. Solo cortan su nombre (con o sin
        orden) y una orden de parada dicha sola; lo demás se ignora sin tocar el estado
        (charla de fondo, la tele, restos de su propia voz)."""
        self._expirar()
        texto = (texto or "").strip()
        if not texto:
            return Decision(Accion.IGNORAR)
        cmd = extract_command_after_wake_word(texto)
        if cmd is None:
            if not es_orden_de_parada(texto):
                return Decision(Accion.IGNORAR)
            self._estado = Estado.ESPERANDO
            return Decision(Accion.INTERRUMPIR)
        if not cmd:
            self._abrir(Estado.ATENTO)                # «Jarvis»: calla y espera la orden
            return Decision(Accion.INTERRUMPIR)
        self._estado = Estado.ESPERANDO
        if es_orden_de_parada(cmd):
            return Decision(Accion.INTERRUMPIR)
        return Decision(Accion.INTERRUMPIR, _con_tildes(texto, cmd))


# ── escucha real ────────────────────────────────────────────────────────
GRACIA_TRAS_HABLAR_S = 0.5      # tras callar Jarvis, el eco aún suena en la sala
TICK_S = 0.1
BACKOFF_S = (2.0, 4.0, 8.0, 15.0, 30.0)
AVISO_REPETIDO_S = 120.0

# ── interrumpir a Jarvis ────────────────────────────────────────────────
FACTOR_SOBRE_EL_ECO = 2.0       # umbral mientras habla = nivel de su eco x este factor
PERCENTIL_DE_ECO = 90           # nivel «alto» del eco (no los huecos entre palabras)
VENTANA_ECO_BLOQUES = 64        # ~4 s de eco reciente
ECO_MINIMO_BLOQUES = 4          # con menos medidas se usa el piso inicial
PISO_DE_ECO_INICIAL = 0.05      # hasta haber medido el eco: solo una voz clara lo supera


def _bool(valor, defecto: bool) -> bool:
    if isinstance(valor, bool):
        return valor
    if isinstance(valor, str):
        return valor.strip().lower() in ("1", "true", "si", "sí", "yes", "on")
    return defecto


class _Contexto(NamedTuple):
    """Qué decía Jarvis mientras se captó una frase (para el filtro de eco)."""
    con_eco: bool = False
    hablado: str = ""
    desde: float | None = None      # fracción de la locución al empezar la frase oída
    progreso: float | None = None   # ...y al acabarla


_SIN_ECO = _Contexto()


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
    escucha.guardar_audio_si_pedido(audio, SR)
    crudo = transcribir_audio(audio, cfg)
    texto, _descarte = escucha.limpiar_transcripcion(crudo)
    return texto


def _anotar_calidad(texto: str, confianza: float | None) -> None:
    try:
        from jarvis_local.intent.entrada import anotar_voz
        anotar_voz(texto, confianza)
    except Exception:  # noqa: BLE001 — la anotación nunca tumba la escucha
        log.exception("manos libres: no se pudo anotar la confianza")


def _registrar_frase(texto: str, confianza: float | None, accion: str) -> None:
    """Una línea en logs/voz.jsonl por frase decidida (PLAN_CEREBRO D5):
    sin esto, un fallo de voz en manos libres no se puede reconstruir."""
    from jarvis_local.voice.escucha import registrar_escucha
    registrar_escucha({"origen": "manos_libres", "texto": texto[:500],
                       "confianza": confianza, "accion": accion})


def _confianza_real() -> float | None:
    from jarvis_local.voice.stt import ultima_confianza
    return ultima_confianza()


# avg_logprob por debajo de esto = Whisper adivinó: se pregunta en vez de actuar.
CONFIANZA_MINIMA = -1.0


def _stt_rapida_real(audio: np.ndarray, cfg: dict) -> str | None:
    from jarvis_local.voice import escucha
    from jarvis_local.voice.stt import transcribir_rapido
    audio, info = escucha.preparar_audio(audio, SR)
    if not info["hay_voz"]:
        return ""
    return transcribir_rapido(audio, cfg)


_LAXO_INICIO = 0.45     # ídem, para las dos primeras palabras
_LAXO_JARVIS = 0.6      # parecido mínimo (0..1) de una palabra con «jarvis» para pasar la compuerta


def _suena_a_jarvis(texto: str) -> bool:
    """Compuerta generosa: el modelo pequeño oye «yarbis» o «gravis»; el grande decide."""
    if extract_command_after_wake_word(texto) is not None or es_orden_de_parada(texto):
        return True
    # «Jarvis» va al principio: ahí se acepta un parecido menor («farbys», «fermis»).
    def _suena(i: int, p: str) -> bool:
        if len(p) < 4:
            return False
        ratio = SequenceMatcher(None, p, "jarvis").ratio()
        # Al principio vale un parecido menor, pero con la consonante labial central de «jarvis».
        return ratio >= _LAXO_JARVIS or (i < 2 and ratio >= _LAXO_INICIO and any(c in p for c in "vbfmpw"))
    return any(_suena(i, p) for i, p in enumerate(_palabras(texto)))


class EscuchaManosLibres(QObject):
    """Micrófono siempre abierto + segmentador + Whisper + decisor.

    Señales (se emiten desde hilos propios: conectar a slots de QObject):
      orden(str)   orden lista para el chat
      interrupcion(str)  te oyó mientras hablaba o pensaba: callar ya; el texto es la
                         orden que venía detrás («Jarvis, mejor dime el clima») o ""
      atento()     dijo solo «Jarvis»: contestar «te escucho»
      nivel(float) nivel de voz 0..1 para animar el reactor
      aviso(str)   problema accionable (micrófono) o pista al usuario
    """

    orden = Signal(str)
    interrupcion = Signal(str)
    atento = Signal()
    nivel = Signal(float)
    aviso = Signal(str)
    duda = Signal(str)      # Whisper oyó con baja confianza: Jarvis pregunta en voz alta

    def __init__(self, voice, chat_ocupado: Callable[[], bool], *,
                 cargar_config: Callable[[], dict] | None = None,
                 abrir_stream: Callable | None = None,
                 transcribir: Callable[[np.ndarray, dict], str] | None = None,
                 transcribir_rapido: Callable[[np.ndarray, dict], str | None] | None = None,
                 confianza: Callable[[], float | None] | None = None,
                 reloj: Callable[[], float] = time.monotonic,
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._voice = voice
        self._chat_ocupado = chat_ocupado
        self._cargar_config = cargar_config or _config_voz
        self._abrir_stream = abrir_stream or _stream_real
        self._transcribir = transcribir or _stt_real
        # Compuerta: con un transcriptor inyectado (tests) no hay modelo rápido salvo que se pase.
        self._rapida = transcribir_rapido if transcribir_rapido is not None else (
            _stt_rapida_real if transcribir is None else None)
        self._confianza = confianza or (_confianza_real if transcribir is None else (lambda: None))
        self._reloj = reloj

        cfg = self._cfg()
        self._seg = SegmentadorDeFrases.desde_config(cfg, SR)
        self._decisor = DecisorDeActivacion(
            seguimiento_s=_num(cfg.get("seguimiento_s"), 6.0, 0.0, 60.0), reloj=reloj)
        self._lock = threading.Lock()        # decisor + segmentador
        self._corriendo = threading.Event()
        self._cola: queue.Queue[tuple[np.ndarray, _Contexto]] = queue.Queue(maxsize=3)
        self._hilo_supervisor: threading.Thread | None = None
        self._hilo_stt: threading.Thread | None = None
        self._stream = None
        self._pausado = False
        self._callado_hasta = 0.0
        self._hay_nivel = False
        self._ultimo_aviso: tuple[str, float] = ("", 0.0)
        # Interrumpir a Jarvis: apagado si la config no lo pide (el micro se pausa
        # mientras habla, como siempre).
        self._interrumpir = _bool(cfg.get("interrumpir"), False)
        self._factor_eco = _num(cfg.get("interrumpir_factor"), FACTOR_SOBRE_EL_ECO, 1.0, 10.0)
        self._eco: deque[float] = deque(maxlen=VENTANA_ECO_BLOQUES)   # niveles de su voz
        self._sin_eco = 1 << 62             # muestras desde el último bloque con eco
        self._atento_a_corte = False
        self._progreso_al_abrir: float | None = None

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

    def _suena_jarvis(self) -> bool:
        """True mientras su voz (o su cola de eco en la sala) llega al micrófono."""
        ahora = self._reloj()
        if self._jarvis_habla():
            self._callado_hasta = ahora + GRACIA_TRAS_HABLAR_S
            return True
        return ahora < self._callado_hasta

    def _debe_pausar(self) -> bool:
        """True mientras no se debe procesar audio (y se tira lo que haya a medias).

        Con `interrumpir`, que Jarvis hable o piense ya no pausa: ese audio se procesa
        (umbral alto + filtro de eco) para poder cortarlo. Solo pausa el 🎤 pulsado."""
        suena = self._suena_jarvis()
        if self._interrumpir:
            return self._mic_ocupado_por_pulsar()
        return suena or self._ocupado() or self._mic_ocupado_por_pulsar()

    def _piso_de_eco(self) -> float:
        """Umbral de voz mientras Jarvis habla: el nivel medido de su eco x factor."""
        if len(self._eco) < ECO_MINIMO_BLOQUES:
            return max(PISO_DE_ECO_INICIAL, max(self._eco, default=0.0) * self._factor_eco)
        niveles = np.fromiter(self._eco, dtype=np.float64)
        return float(np.percentile(niveles, PERCENTIL_DE_ECO)) * self._factor_eco

    def _aprender_eco(self, audio: np.ndarray) -> None:
        """Una frase que resultó ser su propia voz: su nivel ES el del eco. Sin esto,
        si sube el volumen el umbral se queda corto y cada frase suya abre el micro."""
        a = np.asarray(audio, dtype=np.float32).reshape(-1)
        niveles = sorted((_rms(a[i:i + BLOQUE]) for i in range(0, len(a), BLOQUE)),
                         reverse=True)
        with self._lock:
            self._eco.extend(niveles[:VENTANA_ECO_BLOQUES // 2])

    def _progreso_de_voz(self) -> float | None:
        try:
            progreso = getattr(self._voice, "progreso_habla", None)
            return float(progreso) if isinstance(progreso, (int, float)) else None
        except Exception:
            return None

    def _contexto_de_voz(self, con_eco: bool) -> _Contexto:
        if not con_eco:
            return _SIN_ECO
        try:
            hablado = str(getattr(self._voice, "texto_hablado", "") or "")
        except Exception:
            hablado = ""
        hasta = self._progreso_de_voz()
        desde = self._progreso_al_abrir
        if desde is not None and hasta is not None and desde > hasta:
            desde = None             # empezó otra locución a mitad de la frase
        return _Contexto(True, hablado, desde, hasta)

    # ── hilo de PortAudio ───────────────────────────────────────────────
    def _callback(self, indata, frames, time_info, status) -> None:
        try:
            mono = np.asarray(indata)[:, 0].astype(np.float32) / 32768.0
            pausa = self._debe_pausar()
            # Con `interrumpir`: `eco` = su voz llega al micro; `corte` = además de eso,
            # está pensando. En ambos casos lo que se oiga solo puede interrumpirlo.
            eco = self._interrumpir and not pausa and self._reloj() < self._callado_hasta
            corte = eco or (self._interrumpir and not pausa and self._ocupado())
            contexto = None
            with self._lock:
                if pausa:
                    if not self._pausado:
                        self._pausado = True
                        if self._seg.hablando:
                            self._atenuar(False)    # la frase a medias se tira: sin corte
                        self._seg.reiniciar()
                    frase = None
                else:
                    if self._pausado:
                        # Jarvis calló: las ventanas abiertas se cuentan desde ahora.
                        self._pausado = False
                        self._decisor.reiniciar_ventana()
                    if self._atento_a_corte and not corte:
                        self._decisor.reiniciar_ventana()     # calló: cuentan desde ahora
                    self._atento_a_corte = corte
                    if eco:
                        self._sin_eco = 0
                        if not self._seg.hablando:    # una frase a medias no es «su eco»
                            self._eco.append(_rms(mono))
                    else:
                        self._sin_eco += len(mono)
                    abierta = self._seg.hablando
                    frase = self._seg.alimentar(
                        mono, piso=self._piso_de_eco() if eco else 0.0, breve=corte,
                        aprender_ruido=not eco)
                    if not abierta and (self._seg.hablando or frase is not None):
                        self._progreso_al_abrir = self._progreso_de_voz() if eco else None
                    if self._interrumpir:
                        # Barge-in: en cuanto el VAD abre frase con Jarvis hablando, su voz
                        # baja (no se espera a transcribir); si la frase se cierra sin
                        # corte, vuelve a su nivel en `procesar_frase` / aquí.
                        if not abierta and self._seg.hablando and eco:
                            self._atenuar(True)
                        elif abierta and not self._seg.hablando and frase is None:
                            self._atenuar(False)    # fue un golpe, no una frase
                    if frase is not None and self._interrumpir:
                        contexto = self._contexto_de_voz(self._sin_eco < len(frase))
                hablando = self._seg.hablando
            # Mientras suena su voz, el reactor late con ella (no con el micro).
            self._emitir_nivel(_rms(mono) if hablando and not pausa and not eco else 0.0)
            if frase is not None:
                try:
                    # La frase y su contexto viajan juntos: sin diccionario por id().
                    self._cola.put_nowait((frase, contexto if contexto is not None else _SIN_ECO))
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
        self._atenuar(False)    # ninguna frase abierta: nada que mantenga la voz baja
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
        self._atenuar(False)    # sin micro no hay frase que pueda cortar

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

    def procesar_frase(self, audio: np.ndarray | tuple[np.ndarray, _Contexto],
                       contexto: _Contexto | None = None) -> None:
        try:
            self._procesar_frase(audio, contexto)
        finally:
            self._restaurar_volumen()

    def _restaurar_volumen(self) -> None:
        """Frase resuelta sin corte: Jarvis vuelve a su nivel, salvo que el usuario ya
        esté hablando encima otra vez (frase abierta o en cola), que la mantiene baja."""
        with self._lock:
            otra = self._seg.hablando
        if not otra and self._cola.empty():
            self._atenuar(False)

    def _procesar_frase(self, audio: np.ndarray | tuple[np.ndarray, _Contexto],
                        contexto: _Contexto | None = None) -> None:
        """Transcribe una frase completa y aplica el decisor (hilo de STT).

        Acepta el elemento de la cola tal cual (`(audio, contexto)`) o el audio suelto."""
        if isinstance(audio, tuple):
            audio, contexto = audio
        if contexto is None:
            contexto = _SIN_ECO
        inicio = time.monotonic()
        cfg = self._cfg()
        if self._para_cortar(contexto):
            cfg = {**cfg, "stt_beam_size": 1}     # cortar pronto importa más que la tilde
        elif "stt_beam_manos_libres" in cfg:
            cfg = {**cfg, "stt_beam_size": cfg["stt_beam_manos_libres"]}
        pasa, rapido = self._compuerta(audio, cfg, self._para_cortar(contexto))
        if not pasa:
            return
        if rapido and self._para_cortar(contexto) and self._corte_rapido(
                audio, cfg, contexto, rapido, inicio):
            return
        if (rapido and not self._para_cortar(contexto)      # con corte el rápido va recortado
                and _bool(cfg.get("rapido_para_ordenes"), False)
                and _orden_determinista(rapido)):
            texto = rapido      # «Jarvis, …» clara: se responde ya, sin esperar al modelo grande
            confianza = None
        else:
            texto = self._transcribir(audio, cfg)
            confianza = self._confianza()
        if not texto:
            return
        if self._debe_pausar():
            log.info("manos libres: frase descartada, Jarvis ocupado: %r", texto[:80])
            return
        if contexto.con_eco:
            parecido = parecido_con_eco(texto, contexto.hablado, contexto.progreso,
                                        contexto.desde)
            if parecido > UMBRAL_DE_ECO:
                log.info("manos libres: eco de su propia voz (%.2f), se descarta: %r",
                         parecido, texto[:80])
                self._aprender_eco(audio)
                return
        cortar = self._para_cortar(contexto)      # tras Whisper: puede haber cambiado
        with self._lock:
            decision = (self._decisor.procesar_interrupcion(texto) if cortar
                        else self._decisor.procesar(texto))
        if (self._interrumpir and decision.accion is Accion.ORDEN
                and es_orden_de_parada(decision.texto)):
            decision = Decision(Accion.INTERRUMPIR)   # «Jarvis, para» con Jarvis callado
        log.info("manos libres: %r -> %s", texto[:120], decision.accion.value)
        _registrar_frase(texto, confianza, decision.accion.value)
        if decision.accion is Accion.ORDEN and self._dudosa(confianza, cfg):
            # Whisper adivinó: actuar sobre una mala transcripción («sierra» por
            # «cierra») es peor que preguntar. Se reabre la escucha sin «Jarvis».
            log.info("manos libres: confianza baja (%.2f), se pregunta: %r",
                     confianza, decision.texto[:80])
            with self._lock:
                self._decisor._abrir(Estado.ATENTO)
            self.duda.emit(f"No te entendí bien. ¿Dijiste «{decision.texto}»? Repítelo, por favor.")
        elif decision.accion is Accion.ORDEN:
            # La confianza viaja con la orden hasta Jarvis.chat (PLAN_CEREBRO
            # D2): entre «dudosa» (-0,5) y «adivinó» (-1,0) se actúa, pero
            # avisado de que la transcripción puede estar mal.
            _anotar_calidad(decision.texto, confianza)
            self.orden.emit(decision.texto)
        elif decision.accion is Accion.ATENTO:
            self.atento.emit()
        elif decision.accion is Accion.INTERRUMPIR:
            self._cortar_voz()
            self.interrupcion.emit(decision.texto)

    def _corte_rapido(self, audio: np.ndarray, cfg: dict, contexto: _Contexto,
                      rapido: str, inicio: float) -> bool:
        """Barge-in sin esperar al modelo grande: con el texto del modelo rápido ya se sabe
        si hay que callar. True si la frase quedó resuelta (eco descartado, pausa o corte);
        False si el rápido no da INTERRUMPIR (pudo oír mal) y sigue el flujo normal.
        El decisor se consulta UNA vez: su estado final es el de siempre."""
        if self._debe_pausar():
            log.info("manos libres: frase descartada, Jarvis ocupado: %r", rapido[:80])
            return True
        if contexto.con_eco:
            parecido = parecido_con_eco(rapido, contexto.hablado, contexto.progreso,
                                        contexto.desde)
            if parecido > UMBRAL_DE_ECO:
                log.info("manos libres: eco de su propia voz (%.2f), se descarta: %r",
                         parecido, rapido[:80])
                self._aprender_eco(audio)
                return True
        with self._lock:
            decision = self._decisor.procesar_interrupcion(rapido)
        if decision.accion is not Accion.INTERRUMPIR:
            return False        # el estado no cambió (IGNORAR): el grande decide
        self._cortar_voz()
        log.info("manos libres: corte rápido %r en %.2f s", rapido[:80],
                 time.monotonic() - inicio)
        orden = decision.texto
        if orden:       # tras un corte la orden sale siempre del modelo grande
            try:
                grande = self._transcribir(audio, cfg)
            except Exception:  # noqa: BLE001 — ya se calló; se entrega la orden del rápido
                log.exception("manos libres: falló el modelo grande tras el corte")
                grande = ""
            cmd = extract_command_after_wake_word(grande) if grande else None
            if cmd:
                orden = _con_tildes(grande, cmd)
            elif len(audio) > int(CORTE_RAPIDO_S * SR):
                # El texto rápido solo oyó los primeros 1,5 s: la orden puede ir
                # cortada («borra el archi…»). Se calla y no actúa; se repite.
                log.info("manos libres: orden rápida truncada %r: solo se corta", orden[:80])
                orden = ""
        self.interrupcion.emit(orden)
        return True

    @staticmethod
    def _dudosa(confianza: float | None, cfg: dict) -> bool:
        if confianza is None:
            return False
        return confianza < _num(cfg.get("stt_confianza_minima"), CONFIANZA_MINIMA, -5.0, 0.0)

    def _compuerta(self, audio: np.ndarray, cfg: dict,
                   para_cortar: bool = False) -> tuple[bool, str]:
        """False si la frase NO puede ser para Jarvis: así no se gasta el modelo grande en la
        charla de la sala (con 4 CPU eso atrasaba la cola y se perdían frases). Solo descarta
        con el decisor esperando «Jarvis»; con la ventana abierta (ATENTO) toda frase cuenta,
        pero si hay que cortar el modelo rápido igual se consulta para callar a Jarvis ya."""
        if self._rapida is None:
            return True, ""
        with self._lock:
            estado = self._decisor.estado
        if para_cortar:
            audio = audio[:int(CORTE_RAPIDO_S * SR)]    # el corte decide con el arranque
        if estado is Estado.ATENTO and para_cortar:
            return True, self._rapido_seguro(audio, cfg) or ""
        if estado is not Estado.ESPERANDO:
            return True, ""
        try:
            rapido = self._rapida(audio, cfg)
        except Exception:  # noqa: BLE001 — el modelo rápido roto no debe dejar sordo a Jarvis
            log.exception("manos libres: falló la compuerta rápida")
            return True, ""
        if rapido is None:
            return True, ""
        if _suena_a_jarvis(rapido):
            return True, rapido
        log.info("manos libres: sin «Jarvis», no se gasta el modelo grande: %r", rapido[:80])
        return False, ""

    def _rapido_seguro(self, audio: np.ndarray, cfg: dict) -> str | None:
        try:
            return self._rapida(audio, cfg)
        except Exception:  # noqa: BLE001 — el modelo rápido roto no debe dejar sordo a Jarvis
            log.exception("manos libres: falló el modelo rápido")
            return None

    def _para_cortar(self, contexto: _Contexto) -> bool:
        """True si la frase solo puede interrumpir (se oyó con Jarvis hablando o
        pensando): hace falta su nombre o una orden de parada."""
        return self._interrumpir and (
            contexto.con_eco or self._jarvis_habla() or self._ocupado())

    def _atenuar(self, activo: bool) -> None:
        try:
            f = getattr(self._voice, "atenuar", None)
            if callable(f):
                f(activo)
        except Exception:
            log.exception("manos libres: no se pudo atenuar la voz")

    def _cortar_voz(self) -> None:
        """Calla a Jarvis YA, desde este hilo (no espera a la cola de eventos de Qt)."""
        try:
            parar = getattr(self._voice, "stop_speech", None)
            if callable(parar):
                parar()
        except Exception:
            log.exception("manos libres: no se pudo cortar la voz")


def _orden_determinista(rapido: str) -> bool:
    """True si el texto rápido trae «Jarvis, <orden>» y la orden resuelve una herramienta
    (no es charla): solo entonces se actúa sin pasar por el modelo grande."""
    cmd = extract_command_after_wake_word(rapido)
    if not cmd:
        return False
    from jarvis_local.intent.parser import parse_intent
    try:
        return parse_intent(cmd).kind != "chat"
    except Exception:  # noqa: BLE001 — ante la duda, decide el modelo grande
        log.exception("manos libres: parse_intent falló con la orden rápida")
        return False


def _config_voz() -> dict:
    from jarvis_local.voice.stt import load_voice_config
    return load_voice_config()
