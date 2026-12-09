"""Servicios de Jarvis que usa el robot (jarvis_local/ui/robot/runtime.py): ViewModel,
ConversationModel, ChatService (+ _TapClient), VoiceService y su TTS.

Venían de test_ui_hud.py; al retirar el HUD QML se conservan aquí los que blindan
código vivo (los del QML/shaders/métricas se fueron con él).
"""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: F401
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from jarvis_local.ui.hud.conversation_model import (  # noqa: E402
    ConversationModel,
    conversacion_a_texto,
)
from jarvis_local.ui.hud.viewmodel import STATES, ViewModel  # noqa: E402

_app = QApplication.instance() or QApplication([])

def test_viewmodel_state_validation():
    vm = ViewModel()
    assert vm.state == "idle"
    vm.set_state("thinking")
    assert vm.state == "thinking"
    vm.set_state("no-existe")
    assert vm.state == "thinking"  # inválido: sin cambio
    for s in STATES:
        vm.set_state(s)
        assert vm.state == s


def test_viewmodel_metrics_merge():
    vm = ViewModel()
    vm.push_metrics({"cpu": 10, "ram": 20})
    vm.push_metrics({"ram": 25, "model": "x"})
    assert vm.metrics == {"cpu": 10, "ram": 25, "model": "x"}
    # None se conserva tal cual (ausente, no rellenado)
    vm.push_metrics({"cpu": None})
    assert vm.metrics["cpu"] is None


def test_viewmodel_audio_clamp_and_clear():
    vm = ViewModel()
    vm.push_audio(5.0, [2.0, -1.0, 0.5])
    assert vm.audio["level"] == 1.0
    assert vm.audio["spectrum"] == [1.0, 0.0, 0.5]
    vm.push_audio(float("nan"))
    assert vm.audio["level"] == 0.0
    vm.push_audio(0.4, [0.1])
    vm.clear_audio()
    assert vm.audio == {"level": 0.0, "spectrum": []}


def test_conversation_model_streaming_turn():
    from jarvis_local.ui.hud.conversation_model import (
        ROLE_META,
        ROLE_STREAMING,
        ROLE_TEXT,
        ConversationModel,
    )

    cm = ConversationModel()
    cm.add_user("hola")
    cm.begin_assistant()
    for tok in ("Aquí ", "va", ".") :
        cm.append_token(tok)
    assert cm.rowCount() == 2
    i = cm.index(1, 0)
    assert cm.data(i, ROLE_STREAMING) is True
    assert cm.data(i, ROLE_TEXT) == "Aquí va."
    cm.end_assistant("", "500 ms", "chat")
    assert cm.data(i, ROLE_STREAMING) is False
    assert cm.data(i, ROLE_META) == "500 ms"


class _FakeInner:
    """Cliente Ollama mínimo: streamea tokens fijos."""

    def chat(self, messages, model=None, stream=False):
        toks = ["Py", "thon ", "es ", "un ", "lenguaje."]
        return iter(toks) if stream else "".join(toks)

    def is_running(self):
        return True


def test_tap_client_taps_stream_tokens():
    import threading

    from jarvis_local.ui.hud.chat_service import _TapClient

    seen = []
    tap = _TapClient(_FakeInner(), seen.append, threading.Event())
    out = "".join(tap.chat([{"role": "user", "content": "x"}], stream=True))
    assert out == "Python es un lenguaje."
    assert seen == ["Py", "thon ", "es ", "un ", "lenguaje."]
    # sin stream: pasa por debajo, no chiva
    seen.clear()
    assert tap.chat([], stream=False) == "Python es un lenguaje."
    assert seen == []
    assert tap.is_running() is True   # __getattr__ delega


def test_chat_service_full_turn_with_fake_core(monkeypatch):
    from jarvis_local.ui.hud.chat_service import ChatService
    from jarvis_local.ui.hud.conversation_model import (
        ROLE_STREAMING,
        ROLE_TEXT,
        ConversationModel,
    )

    class _FakeJarvis:
        def __init__(self):
            self.client = _FakeInner()

        def chat(self, text):
            # emula el núcleo: consume el stream del (tap)client
            return "".join(self.client.chat([{"role": "user", "content": text}],
                                            stream=True))

    vm = ViewModel()
    cm = ConversationModel()
    svc = ChatService(vm, cm)
    monkeypatch.setattr(svc, "_ensure_jarvis", lambda: setattr(svc, "_jarvis", _FakeJarvis()))

    svc.send("qué es python")
    import time
    t0 = time.monotonic()
    while svc.busy and time.monotonic() - t0 < 5:
        _app.processEvents()
        time.sleep(0.02)
    _app.processEvents()

    assert cm.rowCount() == 2
    i = cm.index(1, 0)
    assert cm.data(i, ROLE_STREAMING) is False
    assert cm.data(i, ROLE_TEXT) == "Python es un lenguaje."
    assert vm.metrics.get("latencyMs") is not None
    assert vm.state in ("idle", "thinking")


def test_chat_service_tool_reply_shows_executing_state(monkeypatch):
    """Rediseño visual (F2: tiempo real): una herramienta ejecutada durante el turno
    pasa por `executing` MIENTRAS corre (no después, no simulado) y vuelve a
    `thinking` al terminar, antes de volver a idle. Antes el Jarvis falso solo
    marcaba `last_reply_kind == "tool"` y el servicio inventaba `executing` 0,28 s
    tras `chat()`; ahora el Jarvis falso avisa a `actividad` como el real y se
    comprueba que `executing` llega ANTES de que `chat()` termine."""
    from jarvis_local import actividad
    from jarvis_local.ui.hud.chat_service import ChatService
    from jarvis_local.ui.hud.conversation_model import ConversationModel

    vm = ViewModel()
    cm = ConversationModel()
    svc = ChatService(vm, cm)
    import threading
    seen = []
    svc.wantState.connect(seen.append)
    # DirectConnection: se anota al emitir, en el hilo del chat, sin depender del bucle.
    orden = []
    svc.wantState.connect(lambda e: orden.append(("estado", e)),
                          Qt.ConnectionType.DirectConnection)
    svc.toolStarted.connect(lambda e: orden.append(("etiqueta", e)),
                            Qt.ConnectionType.DirectConnection)
    svc.toolFinished.connect(lambda n, ok, v: orden.append(("fin", n, ok, v)),
                             Qt.ConnectionType.DirectConnection)
    svc.toolUsed.connect(lambda n, ms, ok: orden.append(("usada", n, ok)),
                         Qt.ConnectionType.DirectConnection)
    liberar = threading.Event()

    class _FakeToolJarvis:
        last_reply_kind = "tool"

        def __init__(self):
            self.client = _FakeInner()

        def chat(self, text):
            actividad.inicio("abrir_aplicacion")
            orden.append(("dentro_de_chat",))
            actividad.fin("abrir_aplicacion", True, True)
            orden.append(("chat_termina",))
            liberar.set()
            return "calculadora abierto correctamente."

    monkeypatch.setattr(svc, "_ensure_jarvis",
                        lambda: setattr(svc, "_jarvis", _FakeToolJarvis()))

    svc.send("abre la calculadora")
    import time
    t0 = time.monotonic()
    while svc.busy and time.monotonic() - t0 < 5:
        _app.processEvents()
        time.sleep(0.02)
    _app.processEvents()
    svc.cerrar()

    assert "executing" in seen, f"nunca pasó por 'executing': {seen}"
    assert vm.state == "idle"
    assert orden.index(("estado", "executing")) < orden.index(("chat_termina",))
    assert orden.index(("estado", "executing")) < orden.index(("fin", "abrir_aplicacion", True, True))
    i_fin = orden.index(("fin", "abrir_aplicacion", True, True))
    assert orden[i_fin + 1:i_fin + 2] == [("estado", "thinking")] or \
        ("estado", "thinking") in orden[i_fin:]
    assert ("usada", "abrir_aplicacion", True) in orden
    etiqueta = next(o[1] for o in orden if o[0] == "etiqueta")
    assert etiqueta and len(etiqueta) <= 40


def test_chat_service_error_state_not_immediately_overwritten_by_idle():
    """Bug real encontrado en revisión: el `finally` de `_run` leía
    `self._vm.state` directamente desde el hilo de fondo para decidir si
    volver a "idle" -- pero la transición a "alert" que el `except` acababa
    de emitir todavía no se había aplicado en el hilo de la GUI (solo
    encolada), así que esa lectura seguía viendo el valor viejo
    ("thinking") y el propio `finally` encolaba "idle" justo detrás,
    ganándole la carrera al aviso de error. El orbe rojo de "alert" casi
    nunca llegaba a verse tras un fallo real del núcleo."""
    from jarvis_local.ui.hud.chat_service import ChatService
    from jarvis_local.ui.hud.conversation_model import ConversationModel

    class _FakeBrokenJarvis:
        def __init__(self):
            self.client = _FakeInner()

        def chat(self, text):
            raise RuntimeError("Ollama no responde")

    vm = ViewModel()
    cm = ConversationModel()
    svc = ChatService(vm, cm)
    svc._ensure_jarvis = lambda: setattr(svc, "_jarvis", _FakeBrokenJarvis())
    seen = []
    svc.wantState.connect(seen.append)

    svc.send("qué hora es")
    import time
    t0 = time.monotonic()
    while svc.busy and time.monotonic() - t0 < 5:
        _app.processEvents()
        time.sleep(0.02)
    _app.processEvents()

    assert "alert" in seen, f"nunca se emitió 'alert': {seen}"
    assert seen[-1] == "alert", f"'idle' le ganó la carrera a 'alert': {seen}"
    assert vm.state == "alert", f"el estado final no quedó en alert: {vm.state}"


def test_tap_client_cancel_stops_stream():
    import threading

    from jarvis_local.ui.hud.chat_service import _TapClient

    ev = threading.Event()
    seen = []
    tap = _TapClient(_FakeInner(), seen.append, ev)
    gen = tap.chat([], stream=True)
    assert next(gen) == "Py"          # primer token pasa
    ev.set()                          # cancelado
    assert list(gen) == []            # no se emiten más
    assert seen == ["Py"]


def test_voice_service_state_machine_no_audio():
    from jarvis_local.ui.hud.voice_service import VoiceService

    vm = ViewModel()
    v = VoiceService(vm)
    assert v.micState == "inactive"
    assert v.speaking is False
    # stop sin estar grabando: no-op
    v.stop_recording()
    assert v.micState == "inactive"


def test_tts_playback_terminates_and_clears_speaking(monkeypatch):
    """Fase 9 (voz): `_speak` no debe colgarse. El bug: en el último trozo
    parcial el callback no avanzaba `pos` hasta el final y el `while` giraba
    para siempre → estado SPEAKING pegado. Sin audio real (OutputStream falso).
    """
    import sys
    import time
    import types

    import numpy as np

    from jarvis_local.ui.hud.voice_service import VoiceService

    # audio cuya longitud NO es múltiplo del blocksize (fuerza el trozo parcial)
    fake_samples = np.zeros(1024 * 3 + 137, dtype="float32")

    fake_sd = types.SimpleNamespace()

    class CallbackStop(Exception):
        pass

    class _FakeOutputStream:
        def __init__(self, *, samplerate, channels, dtype, blocksize, callback):
            self._cb = callback
            self._bs = blocksize

        def __enter__(self):
            buf = np.zeros((self._bs, 1), dtype="float32")
            for _ in range(10_000):            # tope de seguridad del propio test
                try:
                    self._cb(buf, self._bs, None, None)
                except CallbackStop:
                    break
            return self

        def __exit__(self, *a):
            return False

    fake_sd.OutputStream = _FakeOutputStream
    fake_sd.CallbackStop = CallbackStop
    fake_sd.sleep = lambda ms: time.sleep(0.001)
    monkeypatch.setitem(sys.modules, "sounddevice", fake_sd)

    from jarvis_local.voice import tts
    monkeypatch.setattr(tts, "_cache_get", lambda text: b"FAKEMP3")
    monkeypatch.setattr(tts, "_cache_put", lambda text, data: None)
    monkeypatch.setattr(tts, "_mp3_bytes_to_numpy", lambda data: (fake_samples, 16000))

    v = VoiceService(ViewModel())
    changes = []
    v.speakingChanged.connect(changes.append)

    v.speak("cualquier frase")
    t0 = time.monotonic()
    while v.speaking and time.monotonic() - t0 < 5:
        _app.processEvents()
        time.sleep(0.02)
    for _ in range(50):
        _app.processEvents()
        time.sleep(0.01)

    assert v.speaking is False, "el hilo de TTS se colgó: SPEAKING quedó pegado"
    assert changes[:1] == [True] and changes[-1] is False, changes


def test_tts_hud_cae_a_la_voz_local_cuando_la_neural_falla(monkeypatch):
    """El HUD tiene su propio camino de audio (necesita las muestras crudas
    para la envolvente del orbe), asi que la capa de respaldo de tts.py no
    le llegaba gratis: habia que cablearla aqui tambien. Con la voz local
    lista, un 403 de Microsoft NO debe dejar mudo al HUD.

    Se prueba `_resolve_samples` (la DECISION de voz) y no `_speak`: la
    reproduccion necesita tarjeta de sonido, y en un runner de CI no hay
    ninguna -- alli `import sounddevice` falla antes de llegar al respaldo,
    asi que probarlo por `_speak` medía el hardware, no el cableado."""
    import numpy as np

    from jarvis_local.ui.hud.voice_service import VoiceService
    from jarvis_local.voice import tts

    def _sin_internet(coro):
        coro.close()  # evita "coroutine was never awaited"
        return b""

    tono = (0.2 * np.sin(np.linspace(0, 240, 8820))).astype(np.float32)
    llamado = {"piper": False}

    def _piper(text):
        llamado["piper"] = True
        return (tono, 22050)

    monkeypatch.setattr(tts, "_cache_get", lambda text: b"")
    monkeypatch.setattr(tts, "_run_async", _sin_internet)
    monkeypatch.setattr(tts, "is_piper_available", lambda: True)
    monkeypatch.setattr(tts, "_piper_synth", _piper)

    v = VoiceService(ViewModel())
    avisos = []
    v.notice.connect(avisos.append)

    samples, sr = v._resolve_samples("esto debe sonar con la voz de respaldo")

    assert llamado["piper"], "el HUD no recurrió a la voz local"
    assert samples is not None and sr == 22050, (
        "el HUD se quedó sin muestras teniendo voz local disponible"
    )
    assert avisos, "el HUD no avisó de que cambió de voz"
    assert "respaldo" in avisos[0].lower()


def test_tts_hud_sin_ninguna_voz_dice_como_instalar_la_local(monkeypatch):
    """Las dos capas caídas: el HUD no puede hablar, pero el aviso tiene que
    ser accionable (el comando exacto), no un 'no disponible' a secas."""
    from jarvis_local.ui.hud.voice_service import VoiceService
    from jarvis_local.voice import tts

    def _sin_internet(coro):
        coro.close()
        return b""

    monkeypatch.setattr(tts, "_cache_get", lambda text: b"")
    monkeypatch.setattr(tts, "_run_async", _sin_internet)
    monkeypatch.setattr(tts, "is_piper_available", lambda: False)
    monkeypatch.setattr(tts, "_piper_synth", lambda text: (None, 0))

    v = VoiceService(ViewModel())
    avisos = []
    v.notice.connect(avisos.append)

    samples, sr = v._resolve_samples("ninguna voz disponible")

    assert samples is None and sr == 0
    assert avisos and "piper.download_voices" in avisos[0]


def test_tts_network_failure_emits_visible_notice(monkeypatch):
    """El bug reportado ("a veces JARVIS no habla, sin patrón"): una caída
    transitoria de edge-tts dejaba `_speak` en un `return` silencioso --
    nada se oía y nada se veía (a diferencia de la CLI, que al menos
    imprime). `notice` ya estaba cableado a un toast visible en
    el HUD (hoy el robot): ahora `_speak` lo usa cuando la
    generación de audio falla de verdad. Con la voz local de respaldo
    tambien caída (aquí forzado) es el único caso en que Jarvis queda mudo
    -- y ni así debe hacerlo en silencio."""
    import time

    from jarvis_local.ui.hud.voice_service import VoiceService
    from jarvis_local.voice import tts

    def _sin_internet(coro):
        coro.close()  # evita "coroutine was never awaited"
        return b""

    monkeypatch.setattr(tts, "_cache_get", lambda text: b"")
    monkeypatch.setattr(tts, "_run_async", _sin_internet)  # simula sin internet
    monkeypatch.setattr(tts, "is_piper_available", lambda: False)
    monkeypatch.setattr(tts, "_piper_synth", lambda text: (None, 0))

    v = VoiceService(ViewModel())
    avisos = []
    v.notice.connect(avisos.append)

    # Por `_resolve_samples` y no por `speak()`: en un runner de CI no hay
    # tarjeta de sonido, y alli `_speak` moria en su `import sounddevice`
    # ANTES de llegar a la generacion -- el aviso salia igual, pero por el
    # fallo de reproduccion, asi que el test pasaba sin probar lo que dice.
    samples, sr = v._resolve_samples("esto no debería sonar")

    assert samples is None and sr == 0
    assert avisos, "edge-tts falló sin avisar -- el bug original: silencio total, sin toast"
    assert "no" in avisos[0].lower()
    assert v.speaking is False  # nunca llegó a "hablar": nada que reproducir


def test_tts_corrupt_audio_emits_visible_notice(monkeypatch):
    """Mismo bug, un paso más adelante: `_edge_generate_async` sí devolvió
    bytes (no `b""`), pero el MP3 llegó corrupto/incompleto (conexión
    cortada a media descarga) y `_mp3_bytes_to_numpy` no pudo decodificarlo
    -- sin este aviso era el mismo silencio inexplicable que el camino de
    "sin bytes", solo que no lo cubría el primer fix (hallazgo de
    code-review sobre el propio commit que arregló el caso anterior)."""
    import time

    from jarvis_local.ui.hud.voice_service import VoiceService
    from jarvis_local.voice import tts

    monkeypatch.setattr(tts, "_cache_get", lambda text: b"")

    def _bytes_corruptos(coro):
        coro.close()
        return b"MP3_A_MEDIAS_E_INVALIDO"

    monkeypatch.setattr(tts, "_run_async", _bytes_corruptos)
    monkeypatch.setattr(tts, "_mp3_bytes_to_numpy", lambda data: (None, 0))
    # Voz local tambien caída: es el único escenario en que queda mudo.
    monkeypatch.setattr(tts, "is_piper_available", lambda: False)
    monkeypatch.setattr(tts, "_piper_synth", lambda text: (None, 0))

    v = VoiceService(ViewModel())
    avisos = []
    v.notice.connect(avisos.append)

    # Misma razon que el test anterior: se prueba la decision, no el audio.
    samples, sr = v._resolve_samples("esto tampoco debería sonar")

    assert samples is None and sr == 0
    assert avisos, "el MP3 corrupto falló sin avisar -- mismo bug, otro camino"
    assert "no" in avisos[0].lower()
    assert v.speaking is False


def test_voice_path_end_to_end_stt_to_chat_send():
    """Fase 9 P0 (voz): audio real → STT → señal `transcribed` → `chat.send`.

    Sintetiza una orden hablada con el propio TTS del proyecto, la inyecta como
    lo haría la captura del micrófono (frames int16 @16k en `_frames`), corre
    `_transcribe` de verdad (whisper local) y comprueba que el texto reconocido
    dispara un turno de usuario en el chat — el mismo cableado que usa Runtime
    (`voice.transcribed.connect(chat.send)`).

    Se salta si no hay red para sintetizar el clip o falta el modelo whisper;
    en la máquina de desarrollo se ejecuta y pasa.
    """
    import numpy as np

    try:
        from jarvis_local.voice import tts
        mp3 = tts._run_async(tts._edge_generate_async("abre la calculadora"))
        if not mp3:
            pytest.skip("TTS no disponible (sin red) — no se puede sintetizar el clip")
        samples, sr = tts._mp3_bytes_to_numpy(mp3)
        if samples is None or sr <= 0:
            pytest.skip("no se pudo decodificar el clip de voz")
    except Exception as e:  # noqa: BLE001
        pytest.skip(f"TTS no disponible: {e}")

    # resamplea a 16 kHz (lo que entrega la captura) y pásalo a int16 mono
    if sr != 16000:
        idx = (np.arange(int(len(samples) * 16000 / sr)) * sr / 16000).astype(int)
        samples = samples[idx[idx < len(samples)]]
    frames_i16 = (np.clip(samples, -1.0, 1.0) * 32767.0).astype("int16").reshape(-1, 1)

    from jarvis_local.ui.hud.chat_service import ChatService
    from jarvis_local.ui.hud.conversation_model import ConversationModel
    from jarvis_local.ui.hud.voice_service import VoiceService

    vm = ViewModel()
    cm = ConversationModel()
    chat = ChatService(vm, cm)
    voice = VoiceService(vm)

    heard = []
    voice.transcribed.connect(heard.append)
    sent = []
    chat.userTurn.connect(sent.append)
    voice.transcribed.connect(chat.send)   # el cableado real de Runtime

    try:
        from jarvis_local.voice.stt import _get_whisper_model
        _get_whisper_model("small", "int8")
    except Exception as e:  # noqa: BLE001
        pytest.skip(f"modelo whisper no disponible: {e}")

    # inyecta el audio como si viniera del callback de PortAudio y transcribe
    voice._frames = [frames_i16]           # noqa: SLF001
    voice._transcribe()                    # noqa: SLF001  (síncrono en el test)

    import time
    t0 = time.monotonic()
    while not heard and time.monotonic() - t0 < 20:
        _app.processEvents()
        time.sleep(0.02)
    _app.processEvents()

    assert heard, "STT no produjo texto para un clip de voz claro"
    assert "calculadora" in heard[0].lower()
    assert sent and "calculadora" in sent[0].lower(), \
        "el texto transcrito no llegó a chat.send()"
    chat.cancel()




# ── conversación a texto (de test_hud_copiar.py; el QML de copiar se retiró) ──


def test_conversacion_a_texto_etiqueta_canal_y_omite_turnos_vacios():
    """Formato `[hh:mm:ss] CANAL ❯ cuerpo`; un turno sin texto no deja rastro.

    Importa el caso del turno de JARVIS recién abierto (streaming, aún sin
    token): sin este filtro, "copiar todo" pegaba líneas en blanco.
    """
    turnos = [
        {"channel": "user", "text": "hola", "ts": "12:00:00"},
        {"channel": "jarvis", "text": "   ", "ts": "12:00:01"},
        {"channel": "jarvis", "text": "buenas", "ts": "12:00:02"},
    ]
    assert conversacion_a_texto(turnos) == (
        "[12:00:00] USER ❯ hola\n[12:00:02] JARVIS ❯ buenas"
    )


def test_conversacion_a_texto_sin_turnos_es_vacio():
    assert conversacion_a_texto([]) == ""
    # turno sin marca de tiempo: se copia igual, sin el prefijo
    assert conversacion_a_texto([{"channel": "user", "text": "hola"}]) == "USER ❯ hola"


# ── el modelo expone la conversión ────────────────────────────────────────
def test_modelo_expone_texto_completo():
    cm = ConversationModel()
    assert cm.texto_completo() == ""
    cm.add_user("hola")
    cm.begin_assistant()
    cm.append_token("res")
    cm.append_token("puesta")
    cm.end_assistant("", "10 ms", "chat")
    texto = cm.texto_completo()
    assert "USER ❯ hola" in texto
    assert "JARVIS ❯ respuesta" in texto
    # durante el streaming (turno aún vacío) no se cuela ninguna línea en blanco
    lineas = texto.splitlines()
    assert [x for x in lineas if x.strip()] == lineas

