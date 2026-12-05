"""Ritual de arranque (Fase 10): al encender, Jarvis se enciende, saluda según la hora con el
nombre del perfil y resume lo pendiente (reuniones, recordatorios y temas abiertos del diario).

La lógica (`saludo_por_hora`, `resumen_pendientes`, `Ritual`) no depende de Qt ni de la red:
las fuentes, el reloj y los efectos (tablet, voz, animación) se inyectan. `iniciar_ritual`
lo cablea al runtime real y lo lanza cuando la escena está lista.

Configuración (`config.yaml`):
    arranque:
      ritual: true       # false: sin animación, sin saludo, sin resumen
      retraso_s: 2.5     # espera tras encender la escena (el saludo del clip dura 3 s)

Se respeta el no molestar del servicio proactivo (ni se habla ni se escribe nada) y
`voice.tts_enabled` (con la voz apagada solo se muestra en la tablet).
"""
from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

log = logging.getLogger(__name__)

TRATAMIENTO = "señor"
MAX_TEMAS = 2
MAX_RESUMEN_CHARS = 400
RETRASO_DEFECTO_S = 2.5

Evento = dict          # {titulo, inicio: datetime | None, todo_el_dia}
Recordatorio = dict    # {texto, hora: datetime}


def saludo_por_hora(ahora: datetime, nombre: str = "") -> str:
    """"Buenos días" (5-11 h), "Buenas tardes" (12-19 h) o "Buenas noches" (resto), con el
    nombre del perfil o, si no hay, el tratamiento por defecto."""
    h = ahora.hour
    if 5 <= h < 12:
        base = "Buenos días"
    elif 12 <= h < 20:
        base = "Buenas tardes"
    else:
        base = "Buenas noches"
    quien = " ".join(str(nombre or "").split()) or TRATAMIENTO
    return f"{base}, {quien}."


def _hm(dt: datetime | None) -> str:
    return f"{dt:%H:%M}" if isinstance(dt, datetime) else ""


def _plural(n: int, uno: str, varios: str) -> str:
    return f"{n} {uno if n == 1 else varios}"


def resumen_pendientes(eventos: list[Evento], recordatorios: list[Recordatorio],
                       temas: list[str]) -> str:
    """Una o dos frases con lo pendiente; cadena vacía si no hay nada."""
    partes: list[str] = []
    if eventos:
        primero = eventos[0]
        hora = _hm(primero.get("inicio"))
        cuando = f" a las {hora}" if hora else ""
        cuenta = _plural(len(eventos), "evento pendiente hoy", "eventos pendientes hoy")
        partes.append(f"Tiene {cuenta}; el próximo, {primero.get('titulo', '')}{cuando}.")
    if recordatorios:
        r = recordatorios[0]
        cuenta = _plural(len(recordatorios), "recordatorio", "recordatorios")
        partes.append(f"Y {cuenta}: {r.get('texto', '')} a las {_hm(r.get('hora'))}.")
    limpios = [" ".join(str(t).split()) for t in temas if str(t).strip()][:MAX_TEMAS]
    if limpios:
        partes.append("Quedó abierto: " + "; ".join(limpios) + ".")
    return " ".join(partes)[:MAX_RESUMEN_CHARS]


@dataclass
class Fuentes:
    """De dónde sale lo pendiente. Cada una puede fallar: el ritual sigue con las demás."""
    nombre: Callable[[], str]
    eventos: Callable[[datetime], list[Evento]]
    recordatorios: Callable[[datetime], list[Recordatorio]]
    temas: Callable[[], list[str]]


def _segura(fuente: Callable, *args, defecto):
    try:
        return fuente(*args)
    except Exception as e:  # noqa: BLE001 — una fuente rota no tumba el arranque
        log.warning("Ritual: fuente no disponible (%s: %s)", type(e).__name__, e)
        return defecto


class Ritual:
    def __init__(self, fuentes: Fuentes, *, reloj: Callable[[], datetime],
                 mostrar: Callable[[str], None], hablar: Callable[[str], None],
                 tarjeta: Callable[[dict], None] | None = None,
                 abrir_tablet: Callable[[], None] | None = None,
                 voz_activada: Callable[[], bool], no_molestar: Callable[[], bool]) -> None:
        self.fuentes = fuentes
        self._reloj, self._mostrar, self._hablar = reloj, mostrar, hablar
        self._tarjeta, self._abrir_tablet = tarjeta, abrir_tablet
        self._voz_activada, self._no_molestar = voz_activada, no_molestar

    def componer(self, ahora: datetime) -> tuple[str, list[Evento]]:
        """(texto del saludo + resumen, eventos pendientes de hoy)."""
        nombre = _segura(self.fuentes.nombre, defecto="")
        eventos = _segura(self.fuentes.eventos, ahora, defecto=[])
        recordatorios = _segura(self.fuentes.recordatorios, ahora, defecto=[])
        temas = _segura(self.fuentes.temas, defecto=[])
        resumen = resumen_pendientes(eventos, recordatorios, temas)
        return f"{saludo_por_hora(ahora, nombre)} {resumen}".strip(), eventos

    def ejecutar(self) -> str | None:
        """Saluda y resume. Devuelve el texto dicho/mostrado o None si no molestar lo impide."""
        if _segura(self._no_molestar, defecto=False):
            log.info("Ritual: no molestar activo, el arranque es silencioso")
            return None
        ahora = self._reloj()
        texto, eventos = self.componer(ahora)
        if self._abrir_tablet is not None:
            self._abrir_tablet()
        self._mostrar(texto)
        if self._tarjeta is not None:
            from jarvis_local.ui.robot import tarjetas
            tarjeta = tarjetas.tarjeta_agenda(
                [(_hm(e.get("inicio")) or "Hoy", str(e.get("titulo", ""))) for e in eventos]) if eventos else None
            if tarjeta is not None:
                self._tarjeta(tarjeta)
        if _segura(self._voz_activada, defecto=False):
            self._hablar(texto)
        return texto


# ── fuentes reales ──────────────────────────────────────────────────────────

def fuentes_reales(data_dir: Path | None = None) -> Fuentes:
    from jarvis_local.storage.diario import Diario
    from jarvis_local.storage.perfil import PerfilStore
    from jarvis_local.tools import dia

    def _dir() -> Path:
        if data_dir is not None:
            return data_dir
        from jarvis_local.config import BASE_DIR
        return BASE_DIR / "data"

    def nombre() -> str:
        return str(PerfilStore(_dir()).datos().get("nombre", ""))

    def temas() -> list[str]:
        resumen = Diario(_dir()).ultimo_resumen()
        return list(resumen["temas_abiertos"]) if resumen else []

    return Fuentes(nombre=nombre, eventos=dia.eventos_de_hoy,
                   recordatorios=dia.recordatorios_de_hoy, temas=temas)


def configuracion(cfg: dict | None) -> dict:
    """`arranque` de config.yaml con valores por defecto; lo inválido se ignora."""
    cfg = cfg if isinstance(cfg, dict) else {}
    retraso = cfg.get("retraso_s", RETRASO_DEFECTO_S)
    if isinstance(retraso, bool) or not isinstance(retraso, (int, float)) or not 0 <= retraso <= 30:
        retraso = RETRASO_DEFECTO_S
    ritual = cfg.get("ritual", True)
    return {"ritual": ritual if isinstance(ritual, bool) else True, "retraso_s": float(retraso)}


def iniciar_ritual(runtime, abrir_chat: Callable[[], None] | None = None, *,
                   config: dict | None = None, fuentes: Fuentes | None = None,
                   reloj: Callable[[], datetime] = lambda: datetime.now().astimezone()):
    """Cablea el ritual al runtime: cuando la escena está lista pide la animación y, tras el
    retraso, saluda (en un hilo: las fuentes pueden tardar). Devuelve el `Ritual` o None si
    está desactivado."""
    from PySide6.QtCore import QObject, QTimer, Signal

    cfg = configuracion(config)
    if not cfg["ritual"]:
        return None
    bridge = runtime.bridge

    class _Salida(QObject):
        # Del hilo de trabajo al de Qt.
        texto = Signal(str)
        tarjeta = Signal(object)
        abrir = Signal()
        hablar = Signal(str)

    salida = _Salida(runtime if isinstance(runtime, QObject) else None)
    runtime._salida_ritual = salida  # noqa: SLF001 — vive lo mismo que el runtime
    salida.texto.connect(lambda t: bridge.poner_mensaje("jarvis", t))
    salida.tarjeta.connect(bridge.poner_tarjeta)
    if abrir_chat is not None:
        salida.abrir.connect(abrir_chat)
    salida.hablar.connect(runtime._hablar)  # noqa: SLF001

    def _no_molestar() -> bool:
        proactivo = getattr(runtime, "proactivo", None)
        return bool(proactivo is not None and proactivo.no_molestar_activo())

    ritual = Ritual(fuentes or fuentes_reales(), reloj=reloj,
                    mostrar=salida.texto.emit, hablar=salida.hablar.emit,
                    tarjeta=salida.tarjeta.emit,
                    abrir_tablet=salida.abrir.emit if abrir_chat is not None else None,
                    voz_activada=runtime._voz_activada,  # noqa: SLF001
                    no_molestar=_no_molestar)

    def _lanzar() -> None:
        threading.Thread(target=ritual.ejecutar, name="ritual-arranque", daemon=True).start()

    hecho = []

    def _escena_lista() -> None:
        if hecho:           # la escena puede reconectar: el ritual es solo del arranque
            return
        hecho.append(True)
        bridge.poner_ritual()
        QTimer.singleShot(int(cfg["retraso_s"] * 1000), _lanzar)

    if bridge.escena_lista:
        _escena_lista()
    else:
        bridge.conectado.connect(_escena_lista)
    runtime._ritual = ritual  # noqa: SLF001 — para que no lo recoja el GC
    return ritual

