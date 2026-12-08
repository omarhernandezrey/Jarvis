"""
JARVIS Local - Modo Voz Puro
Graba en ciclos de 4 segundos, Whisper detecta si hay habla.
Sin umbral manual — funciona con micrófonos de cualquier volumen.

Uso: python -m jarvis_local.voz
"""
import contextlib
import io as _io
import os
import sys
import time

if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except AttributeError:
        pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


@contextlib.contextmanager
def _silencio():
    old = sys.stdout
    sys.stdout = _io.StringIO()
    try:
        yield
    finally:
        sys.stdout = old


def _log(msg: str):
    sys.__stdout__.write(msg + "\n")
    sys.__stdout__.flush()


def _escuchar() -> str | None:
    """
    Graba 4 segundos y transcribe con Whisper.
    Whisper descarta el audio si no hay habla real (vad_filter=True).
    Sin umbral de volumen — funciona con cualquier microfono.
    """
    import sounddevice as sd

    from jarvis_local.voice import stt
    from jarvis_local.voice.stt import _get_whisper_model, load_voice_config

    cfg = load_voice_config()
    model_name = cfg.get("stt_model", "small")
    compute = cfg.get("stt_compute_type", "int8")

    SR = 16000
    DURACION = 4

    try:
        rec = sd.rec(int(DURACION * SR), samplerate=SR, channels=1, dtype="int16")
        sd.wait()
    except Exception as e:
        _log(f"[ERROR mic] {e}")
        return None

    audio = rec.flatten().astype("float32") / 32768.0

    try:
        model = _get_whisper_model(model_name, compute)
        segs, _ = model.transcribe(
            audio,
            language="es",
            beam_size=5,
            vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 500},
        )
        segs = [s for s in segs if (s.text or "").strip()]
        stt._anotar_confianza(segs)      # PLAN_CEREBRO D2: la confianza va al chat
        texto = " ".join(s.text.strip() for s in segs).strip()
        return texto if len(texto) >= 2 else None
    except Exception as e:
        _log(f"[ERROR STT] {e}")
        return None


def _calidad_voz():
    """Calidad de la última frase dictada (PLAN_CEREBRO D2): una transcripción
    dudosa no se ejecuta a ciegas, igual que en el HUD."""
    from jarvis_local.intent.entrada import CalidadEntrada
    from jarvis_local.voice.stt import load_voice_config, ultima_confianza
    try:
        cfg = load_voice_config()
    except Exception:
        cfg = None
    return CalidadEntrada.de_voz(ultima_confianza(), cfg)


def main():
    _log("Iniciando JARVIS...")

    # Verificar microfono
    try:
        import sounddevice as sd
        mic = sd.query_devices(kind="input")
        _log(f"Microfono: {mic.get('name','?')[:50]}")
    except Exception as e:
        _log(f"[ERROR] Sin micrófono: {e}")
        sys.exit(1)

    # Cargar Jarvis
    try:
        from jarvis_local.jarvis import Jarvis
        with _silencio():
            jarvis = Jarvis()
    except ConnectionError as e:
        _log(f"[ERROR] Sin conexión: {e}")
        sys.exit(1)
    except RuntimeError as e:
        _log(f"[ERROR] {e}")
        sys.exit(1)

    from jarvis_local.voice.tts import is_speaking, speak

    _log("JARVIS activo. Habla cuando quieras. Ctrl+C para salir.")
    _log("-" * 50)

    # Precargar modelo Whisper (evita demora en primera captura)
    _log("Precargando modelo de voz...")
    try:
        from jarvis_local.voice.stt import _get_whisper_model, load_voice_config
        cfg = load_voice_config()
        model_name = cfg.get("stt_model", "small")
        compute = cfg.get("stt_compute_type", "int8")
        _get_whisper_model(model_name, compute)
        _log(f"Modelo '{model_name}' listo.")
    except Exception as e:
        _log(f"[WARN] No se pudo precargar modelo: {e}")

    # Saludo inicial
    from datetime import datetime
    hora = datetime.now().hour
    if hora < 12:
        saludo = "Buenos días, señor Omar. JARVIS en línea. ¿En qué le puedo asistir?"
    elif hora < 18:
        saludo = "Buenas tardes, señor Omar. Sistemas operando con normalidad."
    else:
        saludo = "Buenas noches, señor Omar. JARVIS activo. ¿Cómo le puedo ayudar?"

    speak(saludo)

    try:
        while True:
            # Esperar que JARVIS termine de hablar
            while is_speaking():
                time.sleep(0.05)

            _log("[escuchando...]")

            texto = _escuchar()

            if not texto:
                continue

            _log(f"[Tu] {texto}")

            # Detectar salida por voz
            if any(p in texto.lower() for p in [
                "apagar jarvis", "cierra jarvis", "adios jarvis",
                "hasta luego jarvis", "jarvis apagar"
            ]):
                speak("Hasta luego, señor Omar. Que tenga un excelente día.")
                break

            # Responder
            with _silencio():
                try:
                    respuesta = jarvis.chat(texto, calidad=_calidad_voz())
                except Exception as e:
                    # FASE J · J2: una disculpa sin información no dice nada
                    # accionable — se informa el fallo real, no se pide perdón.
                    _log(f"[error en chat] {e}")
                    respuesta = f"Tuve un problema técnico, señor: {e}"

            if respuesta:
                _log(f"[JARVIS] {respuesta[:100]}")
                speak(respuesta)

    except KeyboardInterrupt:
        _log("\nApagando...")
        speak("Hasta luego, señor Omar.")


if __name__ == "__main__":
    main()
