"""Voz — captura de micrófono (con espectro real para el visualizador) y salida
hablada (con envolvente de energía real).

No reimplementa el núcleo de voz: la transcripción usa
`jarvis_local.voice.stt` y el audio hablado usa la generación/decodificación de
`jarvis_local.voice.tts`. Sólo la reproducción final se hace con un
`OutputStream` con callback para poder medir la envolvente que alimenta el
estado SPEAKING.

Estados de micrófono (reales, no asumidos): `inactive`, `listening`,
`transcribing`, `denied`. La escucha termina sola cuando el usuario calla
(`jarvis_local.voice.escucha`); `stop_recording` la termina antes y
`cancel_recording` la descarta.
"""
from __future__ import annotations

import contextlib
import threading
import time

from PySide6.QtCore import Property, QObject, Signal, Slot

from jarvis_local.voice.boca import forma_boca
from jarvis_local.voice.hablado import a_hablado

_SR = 16000
_BLOCK = 1024
_BINS = 64
# Por debajo de esta longitud (caracteres) una locución se sintetiza de una vez.
_GANANCIA_ATENUADA = 0.25   # volumen mientras el usuario habla encima (aún sin confirmar)
_MIN_PARA_TROCEAR = 80
_ATASCO_S = 2.0           # sin consumo del callback este tiempo con audio pendiente: se abandona


class VoiceService(QObject):
    # inactive | listening | transcribing | denied
    micStateChanged = Signal(str)
    transcribed = Signal(str)                  # texto reconocido, listo para chat
    notice = Signal(str)                       # aviso al usuario (fallo/soft)
    listenNotice = Signal(str)                 # aviso suave de la ESCUCHA (no es un error)
    audio = Signal(float, list)                # -> Vm.push_audio (nivel, espectro)
    boca = Signal(float, float)                # (apertura, redondez) de lo que SUENA (solo TTS, no el micrófono)
    wantState = Signal(str)
    speakingChanged = Signal(bool)
    # True al encolar una locución (la voz AÚN no suena: se está sintetizando) y False cuando
    # empieza a sonar o se descarta/falla. El robot lo usa para no caer a reposo en el hueco.
    synthesizingChanged = Signal(bool)
    _finDeFrase = Signal(str)                  # hilo de audio -> hilo de Qt
    _transcripcionLista = Signal()

    def __init__(self, view_model, parent=None) -> None:
        super().__init__(parent)
        self._vm = view_model
        self._mic_state = "inactive"
        self._stream = None
        self._frames: list = []
        self._lock = threading.Lock()
        self._speaking = False
        self._stop_speech = threading.Event()
        # Interrumpir a Jarvis: qué está diciendo y por dónde va (filtro de eco de la
        # escucha manos libres), y un contador de cortes para que un `speak()` que
        # llega justo tras `stop_speech()` no «resucite» la locución cortada.
        self._texto_hablado = ""
        self._progreso_habla = 0.0
        self._cortes = 0
        self._atenuado = False      # barge-in: voz detectada, aún sin confirmar el corte
        self._detector = None
        self._motivo_fin = ""
        self._hubo_texto = False
        self._gen = 0                # cambia al cancelar: invalida la transcripción en curso
        self._hilo_stt = None
        self._ocupado = None         # callable: ¿hay un turno de chat en marcha?
        self._sint_n = 0             # locuciones encoladas que aún no suenan
        self._sint_lock = threading.Lock()
        self._sint_hilo = threading.local()   # ¿la locución de ESTE hilo ya soltó su turno?

        self.audio.connect(view_model.push_audio)
        self.wantState.connect(view_model.set_state)
        # El detector corre en el hilo de PortAudio; parar el stream desde su
        # propio callback lo bloquea, así que el corte se hace en el hilo de Qt.
        self._finDeFrase.connect(self._on_fin_de_frase)
        self._transcripcionLista.connect(self._on_transcripcion_lista)

    # ── propiedades para QML ────────────────────────────────────────────
    def _get_mic_state(self):
        return self._mic_state

    micState = Property(str, _get_mic_state, notify=micStateChanged)

    def _get_speaking(self):
        return self._speaking

    speaking = Property(bool, _get_speaking, notify=speakingChanged)

    @property
    def texto_hablado(self) -> str:
        """Texto de la locución en curso (o de la última)."""
        return self._texto_hablado

    @property
    def progreso_habla(self) -> float:
        """Fracción 0..1 ya reproducida de la locución en curso."""
        return self._progreso_habla

    def _set_mic_state(self, s: str) -> None:
        if s != self._mic_state:
            self._mic_state = s
            self.micStateChanged.emit(s)

    def _negar(self) -> None:
        """No se pudo abrir el micrófono. Se avisa SIEMPRE, también si ya
        estaba negado: cada clic del usuario merece una respuesta."""
        self._mic_state = "denied"
        self.micStateChanged.emit("denied")
        self.listenNotice.emit(
            "No pude abrir el micrófono. Revisa que esté conectado y que "
            "ninguna otra aplicación lo tenga bloqueado.")

    # ── captura ────────────────────────────────────────────────────────
    @staticmethod
    def _dispositivo(cfg: dict):
        """Micrófono elegido en `voice.stt_input_device` (índice o parte del
        nombre); None = el del sistema."""
        d = cfg.get("stt_input_device")
        if isinstance(d, bool) or d in (None, ""):
            return None
        return d if isinstance(d, (int, str)) else None

    def set_busy_check(self, ocupado) -> None:
        """`ocupado()` dice si el chat está atendiendo un turno: mientras
        tanto no se dicta, porque esa orden se perdería sin avisar."""
        self._ocupado = ocupado

    def _chat_ocupado(self) -> bool:
        try:
            return bool(self._ocupado and self._ocupado())
        except Exception:
            return False

    @Slot()
    def start_recording(self) -> None:
        if self._mic_state in ("listening", "transcribing"):
            return
        if self._chat_ocupado():
            self.micStateChanged.emit(self._mic_state)   # devuelve el botón a su sitio
            self.listenNotice.emit("Espera a que termine la respuesta y vuelve a pulsar.")
            return
        # Si Jarvis está hablando, callarlo: si no, el micrófono lo graba a él.
        if self._speaking:
            self.stop_speech()
        try:
            import numpy as np
            import sounddevice as sd

            from jarvis_local.voice.escucha import SIGUE, DetectorFinDeFrase
            from jarvis_local.voice.stt import load_voice_config
        except Exception:
            self._negar()
            return

        try:
            cfg = load_voice_config()
        except Exception:
            cfg = {}
        detector = DetectorFinDeFrase.desde_config(cfg, sample_rate=_SR)
        self._detector = detector
        self._motivo_fin = ""
        win = np.hanning(_BLOCK).astype("float32")

        def _cb(indata, frames, time_info, status):  # hilo de PortAudio
            with self._lock:
                self._frames.append(indata.copy())
            mono = indata[:, 0].astype("float32") / 32768.0
            ya_terminado = detector.resultado != SIGUE
            resultado = detector.alimentar(mono)
            if resultado != SIGUE and not ya_terminado:
                self._finDeFrase.emit(resultado)
            level = min(1.0, detector.nivel * 6.0)
            if len(mono) >= _BLOCK:
                mag = np.abs(np.fft.rfft(mono[:_BLOCK] * win))
                usable = mag[:256]                      # ~0-4 kHz (banda de voz)
                binned = usable.reshape(_BINS, -1).mean(axis=1)
                peak = float(binned.max()) or 1.0
                spec = np.clip(binned / (peak * 0.7), 0.0, 1.0)
                spec = np.sqrt(spec)                    # realza lo bajo
                self.audio.emit(level, spec.tolist())
            else:
                self.audio.emit(level, [])

        try:
            with self._lock:
                self._frames = []
            self._stream = sd.InputStream(
                samplerate=_SR, channels=1, dtype="int16",
                blocksize=_BLOCK, callback=_cb,
                device=self._dispositivo(cfg))
            self._stream.start()
        except Exception:
            self._stream = None
            self._negar()
            return

        self._set_mic_state("listening")
        self.wantState.emit("listening")

    def _cerrar_stream(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass
        self.audio.emit(0.0, [])

    @Slot(str)
    def _on_fin_de_frase(self, motivo: str) -> None:
        if self._mic_state != "listening":
            return                       # ya se cortó a mano o se canceló
        self._motivo_fin = motivo
        self.stop_recording()

    @Slot()
    def stop_recording(self) -> None:
        """Termina de escuchar y transcribe lo grabado."""
        if self._mic_state != "listening":
            return
        self._cerrar_stream()
        self._set_mic_state("transcribing")
        self.wantState.emit("thinking")
        self._hilo_stt = threading.Thread(target=self._transcribe, args=(self._gen,),
                                          name="stt", daemon=True)
        self._hilo_stt.start()

    @Slot()
    def cancel_recording(self) -> None:
        """Deja de escuchar y tira lo grabado: no se transcribe ni se envía.
        Si ya se estaba transcribiendo, ese resultado se descarta al llegar."""
        if self._mic_state not in ("listening", "transcribing"):
            return
        self._gen += 1
        self._cerrar_stream()
        with self._lock:
            self._frames = []
        self._set_mic_state("inactive")
        if self._vm.state in ("listening", "thinking"):
            self.wantState.emit("idle")
        self._registrar({"fin": "cancelado"})

    @Slot()
    def shutdown(self) -> None:
        """Cierre de la ventana: suelta el micrófono sin transcribir."""
        self.cancel_recording()
        self.stop_speech()

    @Slot()
    def _on_transcripcion_lista(self) -> None:
        if self._mic_state == "transcribing":
            self._set_mic_state("inactive")
        # Con texto, el turno de chat ya es dueño del estado (está pensando).
        if not self._hubo_texto and self._vm.state in ("thinking", "listening"):
            self.wantState.emit("idle")

    def _registrar(self, datos: dict) -> None:
        from jarvis_local.voice.escucha import registrar_escucha
        d = self._detector
        base = {}
        if d is not None:
            base = {"escucha_s": round(d.duracion, 2),
                    "suelo": round(d.suelo, 5), "pico_mic": round(d.pico, 5)}
        registrar_escucha({**base, **datos})

    def _transcribe(self, gen: int | None = None) -> None:
        gen = self._gen if gen is None else gen
        motivo = self._motivo_fin or "clic"
        self._hubo_texto = False
        datos: dict = {"fin": motivo}

        def vigente() -> bool:           # False si se canceló o se cerró la ventana
            return gen == self._gen

        def avisar(msg: str) -> None:
            if vigente():
                self.listenNotice.emit(msg)
        try:
            import numpy as np

            from jarvis_local.voice import escucha
            with self._lock:
                frames = self._frames
                self._frames = []
            if not frames:
                datos["descarte"] = "sin audio"
                avisar("No llegó audio del micrófono.")
                return
            audio = np.concatenate(frames, axis=0).flatten().astype("float32") / 32768.0
            audio, info = escucha.preparar_audio(audio, _SR)
            datos.update(pico=info["pico"], rms=info["rms"],
                         ganancia=info["ganancia"], voz_s=info["segundos"])
            if motivo == escucha.SIN_VOZ or not info["hay_voz"]:
                datos["descarte"] = "sin voz"
                avisar("No te oí: el micrófono casi no captó sonido. "
                       "Acércate o revisa que no esté silenciado.")
                return
            if len(audio) < _SR // 2:                   # < 0,5 s: clic doble
                datos["descarte"] = "demasiado corta"
                avisar("Fue muy corto: pulsa, habla y espera.")
                return
            from jarvis_local.voice.stt import load_voice_config, transcribir_audio
            wav = escucha.guardar_audio_si_pedido(audio, _SR)
            if wav:
                datos["audio"] = wav
            t0 = time.monotonic()
            crudo = transcribir_audio(audio, load_voice_config())
            datos["transcripcion_s"] = round(time.monotonic() - t0, 2)
            text, descarte = escucha.limpiar_transcripcion(crudo)
            if descarte:
                datos["descarte"] = descarte
                datos["crudo"] = crudo[:200]
                avisar("No entendí lo que dijiste. Inténtalo otra vez.")
                return
            datos["texto"] = text[:500]
            from jarvis_local.voice.stt import ultima_confianza
            confianza = ultima_confianza()
            datos["confianza"] = confianza
            if not vigente():
                datos["descarte"] = "cancelada"
                return
            if self._chat_ocupado():
                datos["descarte"] = "chat ocupado"
                avisar("Jarvis estaba ocupado y no tomó esa orden. Repítela.")
                return
            self._hubo_texto = True
            from jarvis_local.intent.entrada import anotar_voz
            anotar_voz(text, confianza)      # viaja hasta Jarvis.chat (D2)
            self.transcribed.emit(text)
        except Exception as e:                          # STT roto: NO callar
            datos["error"] = f"{type(e).__name__}: {e}"[:300]
            if vigente():
                self.notice.emit(f"voz no disponible: {e}")
        finally:
            # el registro nunca deja el botón pegado en «entendiendo»
            with contextlib.suppress(Exception):
                self._registrar(datos)
            if vigente():
                self._transcripcionLista.emit()

    # ── salida hablada con envolvente real ─────────────────────────────
    def poner_emocion(self, nombre: str | None) -> None:
        """Emoción (prosodia) de la PRÓXIMA frase que se hable; se gasta al usarla.
        Va aparte de `speak(text)` para no cambiar su firma (es un Slot(str))."""
        self._emocion_siguiente = nombre if isinstance(nombre, str) else ""

    @Slot(str)
    def speak(self, text: str) -> None:
        emocion = getattr(self, "_emocion_siguiente", "")
        self._emocion_siguiente = ""
        if not text or self._mic_state == "listening":
            return                   # el usuario está dictando: no hablarle encima
        self._stop_speech.clear()
        # Sin emoción, `_speak(text)` se llama igual que siempre (un solo argumento).
        args = (text, emocion) if emocion else (text,)
        self._tomar_sintesis()
        try:
            threading.Thread(target=self._speak_hilo, args=args, name="tts", daemon=True).start()
        except Exception:
            self._soltar_una()
            raise

    def _tomar_sintesis(self) -> None:
        with self._sint_lock:
            self._sint_n += 1
            primera = self._sint_n == 1
        if primera:
            self.synthesizingChanged.emit(True)

    def _soltar_una(self) -> None:
        with self._sint_lock:
            if self._sint_n <= 0:
                return
            self._sint_n -= 1
            ultima = self._sint_n == 0
        if ultima:
            self.synthesizingChanged.emit(False)

    def _soltar_sintesis(self) -> None:
        """La locución de este hilo ya suena o se descartó: libera su turno (una sola vez)."""
        if getattr(self._sint_hilo, "pendiente", False):
            self._sint_hilo.pendiente = False
            self._soltar_una()

    def _speak_hilo(self, *args) -> None:
        self._sint_hilo.pendiente = True
        try:
            self._speak(*args)
        finally:
            self._soltar_sintesis()       # fallo, corte o texto vacío: nunca queda «pendiente»

    @Slot()
    def stop_speech(self) -> None:
        self._cortes += 1
        self._stop_speech.set()

    def atenuar(self, activo: bool) -> None:
        """Baja el volumen de lo que suena (barge-in): el VAD oyó al usuario pero aún no
        se sabe si es una orden de parar. `False` lo devuelve a su nivel. Seguro desde
        cualquier hilo (es una asignación)."""
        self._atenuado = bool(activo)

    def _resolve_samples(self, text: str) -> tuple:
        """Decide CON QUE VOZ se habla y devuelve (muestras, samplerate), o
        (None, 0) si no hay ninguna disponible.

        Esta decisión vive aparte de la reproducción a propósito: necesita
        probarse en una máquina sin tarjeta de sonido (un runner de CI, un
        contenedor), donde `import sounddevice` falla antes de llegar aquí.
        Mezclarlas hacía que la prueba del respaldo dependiera del hardware.
        """
        try:
            from jarvis_local.voice import tts

            mp3 = tts._cache_get(text)
            from_cache = bool(mp3)
            if not mp3:
                for _ in range(2):
                    mp3 = tts._run_async(tts._edge_generate_async(text))
                    if mp3:
                        break
            # La capa 1 (edge-tts) puede fallar por red, por un 403 de
            # Microsoft a la versión instalada, o devolviendo un MP3 corrupto.
            # Los dos casos acaban igual: sin muestras que reproducir.
            samples, sr = (None, 0)
            if mp3:
                samples, sr = tts._mp3_bytes_to_numpy(mp3)
                if samples is not None and sr > 0 and not from_cache:
                    tts._cache_put(text, mp3)

            if samples is None or sr <= 0:
                # Capa 2: voz neural LOCAL. Aquí no se puede llamar a
                # tts.speak() (reproduce por su cuenta y el HUD necesita las
                # muestras crudas para la envolvente del orbe), así que se
                # pide solo la síntesis y sigue el mismo camino de audio.
                samples, sr = tts._piper_synth(text)
                if samples is not None and sr > 0:
                    # Jarvis SÍ habla, pero con otra voz: decirlo evita que
                    # el cambio de timbre parezca un fallo nuevo.
                    self.notice.emit(
                        "voz principal no disponible — hablando con la voz "
                        "local de respaldo"
                    )

            if samples is None or sr <= 0:
                # Las DOS capas caídas: ahora sí Jarvis no puede hablar. El
                # aviso va a un toast visible (en el robot, la tablet: ui/robot/runtime.py)
                # porque el bug original era silencio total sin ninguna señal.
                # `_edge_generate_async` se traga CUALQUIER excepción (no solo
                # de red: paquete roto, config de voz inválida, rechazo del
                # servicio), así que el mensaje no afirma una causa que no se
                # puede confirmar desde aquí -- salvo la que sí se puede
                # comprobar: si falta el modelo local, se dice cómo instalarlo.
                if not tts.is_piper_available():
                    self.notice.emit(
                        "voz no disponible: la voz principal falló y la voz "
                        "local de respaldo no está instalada — "
                        + tts.piper_download_hint()
                    )
                else:
                    self.notice.emit("voz no disponible: no se pudo generar el "
                                      "audio — esta respuesta no se habló")
                return None, 0

            return samples, sr
        except Exception as e:                          # noqa: BLE001
            self.notice.emit(f"voz no disponible: {e}")
            return None, 0

    def _speak(self, text: str, emocion: str = "") -> None:
        cortes = self._cortes        # un `stop_speech()` posterior corta ESTA locución
        # Este camino esquiva `tts.speak`: se limpia el markdown aqui tambien,
        # antes de la clave de cache y de decidir si hay algo que decir.
        text = a_hablado(text or "")
        if not text:
            return
        cola = _ColaAudio()
        fin_locucion = threading.Event()   # el hilo `tts-resto` de ESTA locución se detiene
        try:
            import numpy as np
            import sounddevice as sd

            from jarvis_local.voice import tts

            # Una respuesta larga se sintetiza por frases: suena la primera mientras se
            # preparan las demás (antes se esperaba el audio de TODO el texto).
            trozos = _trocear(text)

            # La prosodia se activa AQUÍ, en el hilo que sintetiza: un ContextVar
            # puesto en el hilo de Qt no llega a este.
            with tts.con_emocion(emocion):
                samples, sr = self._resolve_samples(trozos[0])
            if samples is None or sr <= 0:
                return  # `_resolve_samples` ya avisó del motivo concreto

            if cortes != self._cortes:
                return               # la cortaron mientras se sintetizaba
            cola.agregar(samples, len(trozos[0]))
            if len(trozos) > 1:
                threading.Thread(
                    target=self._sintetizar_resto,
                    args=(trozos[1:], emocion, sr, cola, cortes, fin_locucion),
                    name="tts-resto", daemon=True).start()
            else:
                cola.cerrar()
            total_chars = sum(len(t) for t in trozos)
            self._texto_hablado = text
            self._progreso_habla = 0.0
            self._speaking = True
            self.speakingChanged.emit(True)
            self.wantState.emit("speaking")
            # Después de «speaking»: el robot ya está hablando cuando se libera el hueco.
            self._soltar_sintesis()

            def _out_cb(outdata, frames, time_info, status):
                chunk, fin = cola.leer(frames)
                n_chunk = len(chunk)
                outdata[:n_chunk, 0] = chunk * (_GANANCIA_ATENUADA if self._atenuado else 1.0)
                if n_chunk < frames:
                    outdata[n_chunk:, 0] = 0.0     # fin, o el siguiente trozo aún no llega
                    if fin:
                        self._progreso_habla = 1.0
                        raise sd.CallbackStop
                    if n_chunk == 0:
                        return
                self._progreso_habla = min(1.0, cola.chars_hablados(sr) / float(total_chars))
                env = float(np.sqrt(np.mean(chunk ** 2)))
                lvl = min(1.0, env * 3.5)
                bins = np.abs(chunk[:_BLOCK])
                if len(bins) >= _BINS:
                    b = bins[:_BINS * (len(bins) // _BINS)].reshape(_BINS, -1).mean(axis=1)
                    b = np.clip(b / (float(b.max()) or 1.0), 0, 1)
                else:
                    b = np.full(_BINS, lvl)
                self.audio.emit(lvl, (np.sqrt(b)).tolist())
                self.boca.emit(*forma_boca(chunk, sr))

            # tope de tiempo = duración del audio + 1 s de margen: aunque
            # PortAudio no llame más al callback, el hilo termina y el estado
            # SPEAKING no se queda pegado. Cada trozo nuevo lo extiende.
            with sd.OutputStream(samplerate=sr, channels=1, dtype="float32",
                                 blocksize=_BLOCK, callback=_out_cb):
                while (not cola.terminada and not self._stop_speech.is_set()
                       and cortes == self._cortes and time.monotonic() < cola.limite(sr)):
                    sd.sleep(50)
        except Exception as e:
            self.notice.emit(f"no se pudo reproducir la voz: {e}")
        finally:
            fin_locucion.set()
            cola.cerrar()
            self._speaking = False
            self.speakingChanged.emit(False)
            self.audio.emit(0.0, [])
            self.boca.emit(0.0, 0.0)
            if self._vm.state == "speaking":
                self.wantState.emit("idle")

    def _sintetizar_resto(self, trozos: list[str], emocion: str, sr: int,
                          cola: _ColaAudio, cortes: int,
                          fin_locucion: threading.Event | None = None) -> None:
        """Hilo de fondo: sintetiza las frases que siguen a la primera, en orden. Un fallo
        o un corte termina la locución en esa frase (lo dicho hasta ahí ya sonó)."""
        import numpy as np

        from jarvis_local.voice import tts
        try:
            for trozo in trozos:
                if (self._stop_speech.is_set() or cortes != self._cortes
                        or (fin_locucion is not None and fin_locucion.is_set())):
                    return
                with tts.con_emocion(emocion):
                    samples, sr2 = self._resolve_samples(trozo)
                if samples is None or sr2 <= 0:
                    return   # `_resolve_samples` ya avisó (notice) del motivo
                if fin_locucion is not None and fin_locucion.is_set():
                    return   # la locución terminó mientras se sintetizaba esta frase
                if sr2 != sr:      # otra capa de voz (respaldo): se lleva a la misma frecuencia
                    x = np.arange(0, len(samples), sr2 / float(sr))
                    samples = np.interp(x, np.arange(len(samples)), samples).astype("float32")
                cola.agregar(samples, len(trozo))
        finally:
            cola.cerrar()


def _trocear(texto: str) -> list[str]:
    """Frases de una respuesta para sintetizar por trozos (la primera corta: suena antes).
    Un texto breve o sin fin de frase claro sale entero, como siempre."""
    from jarvis_local.voice.streaming import split_sentences
    if len(texto) <= _MIN_PARA_TROCEAR:
        return [texto]
    frases, resto = split_sentences(texto + " ")
    if resto.strip():
        frases.append(resto.strip())
    return frases if len(frases) > 1 else [texto]


class _ColaAudio:
    """Audio que se va completando mientras suena: el callback lee, otro hilo añade trozos."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._trozos: list = []          # muestras de cada frase
        self._chars: list[int] = []      # caracteres de cada frase
        self._idx = 0                    # frase que se está leyendo
        self._off = 0                    # muestras ya leídas de esa frase
        self._leidos = 0                 # muestras entregadas en total
        self._total = 0                  # muestras recibidas en total
        self._cerrada = False
        self._t_ultimo = time.monotonic()    # último trozo recibido
        self._t_lectura = self._t_ultimo     # última vez que el callback consumió audio

    def agregar(self, samples, chars: int) -> None:
        with self._lock:
            self._trozos.append(samples)
            self._chars.append(chars)
            self._total += len(samples)
            self._t_ultimo = time.monotonic()

    def cerrar(self) -> None:
        with self._lock:
            self._cerrada = True

    @property
    def terminada(self) -> bool:
        with self._lock:
            return self._cerrada and self._leidos >= self._total

    def limite(self, sr: int) -> float:
        """Instante tras el cual se abandona la locución. Detecta un ATASCO, no mide la
        duración: con audio pendiente, 2 s sin que el callback consuma nada (PortAudio
        dejó de llamar); sin audio pendiente y con frases por llegar, 20 s de espera
        al siguiente trozo. (Sumar lo pendiente al último instante, como antes, hacía
        que el tope avanzara con el reloj y cortaba la voz hacia la mitad.)"""
        with self._lock:
            pendiente = self._total > self._leidos
            base = max(self._t_ultimo, self._t_lectura)
            espera = 20.0 if (not pendiente and not self._cerrada) else _ATASCO_S
            return base + espera

    def leer(self, frames: int):
        """Hasta `frames` muestras; (muestras, fin). `fin` = ya no llegará más audio."""
        import numpy as np
        with self._lock:
            partes = []
            falta = frames
            while falta > 0 and self._idx < len(self._trozos):
                t = self._trozos[self._idx]
                parte = t[self._off:self._off + falta]
                partes.append(parte)
                falta -= len(parte)
                self._off += len(parte)
                if self._off >= len(t):
                    self._idx += 1
                    self._off = 0
            chunk = np.concatenate(partes) if len(partes) > 1 else (
                partes[0] if partes else np.zeros(0, dtype="float32"))
            self._leidos += len(chunk)
            if len(chunk):
                self._t_lectura = time.monotonic()
            return chunk, self._cerrada and self._leidos >= self._total

    def chars_hablados(self, sr: int = 0) -> float:
        with self._lock:
            hechos = float(sum(self._chars[:self._idx]))
            if self._idx < len(self._trozos) and len(self._trozos[self._idx]):
                hechos += self._chars[self._idx] * self._off / float(len(self._trozos[self._idx]))
            return hechos
