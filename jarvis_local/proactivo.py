"""JARVIS Local - Proactivo con tacto (Fase 5).

Jarvis avisa por iniciativa propia, pero sin ser pesado:

- reuniones de Google Calendar 10 min antes;
- pausa tras 3 h de uso continuo del PC (inactividad por `xprintidle` o por el
  IdleMonitor de GNOME/Mutter vía DBus);
- fallo del CI de Jarvis (API pública de check-runs, sin auth, sondeo cada 5 min
  solo si hay un push reciente);
- recordatorios de `tools/reminders.py`.

Reglas de tacto: modo no molestar (por voz, "no me molestes una hora", o por
horario en config.yaml), límite de avisos por hora y, si hay llamada o pantalla
completa, solo notificación visual.

El servicio no depende de Qt ni de la red: el reloj, las fuentes de datos y los
destinos del aviso (`hablar`, `visual`) se inyectan, de modo que cada regla se
prueba con un reloj falso. `tick()` hace una pasada; `iniciar()` la repite en un
hilo.
"""
from __future__ import annotations

import contextlib
import copy
import json
import logging
import re
import shutil
import subprocess
import threading
import unicodedata
import urllib.error
import urllib.request
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from enum import Enum

log = logging.getLogger(__name__)

DEFECTOS: dict = {
    "enabled": True,
    "tick_segundos": 15,
    "max_avisos_por_hora": 4,
    "no_molestar_defecto_min": 60,
    # Horario de no molestar (hora local). Apagado por defecto.
    "horario_no_molestar": {"activo": False, "desde": "22:00", "hasta": "07:00"},
    "reuniones": {"activo": True, "antelacion_min": 10, "sondeo_segundos": 60},
    "pausa": {"activo": True, "horas_uso": 3.0, "inactividad_reinicia_min": 5,
              "sondeo_segundos": 60},
    "ci": {"activo": True, "repo": "omarhernandezrey/Jarvis", "sondeo_segundos": 300,
           "ventana_push_min": 30},
}

_REPO_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*/[A-Za-z0-9_][A-Za-z0-9_.-]*$")
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_MAX_TEXTO = 240


def cargar_config(cfg: dict | None) -> dict:
    """Mezcla (profunda) `cfg` sobre los valores por defecto. Lo inválido vuelve al
    valor seguro: nunca debe tumbar el arranque."""
    def compatible(base, v) -> bool:
        if isinstance(base, bool):
            return isinstance(v, bool)
        if isinstance(base, (int, float)):
            return isinstance(v, (int, float)) and not isinstance(v, bool)
        return isinstance(v, type(base))

    def mezclar(base: dict, extra: dict) -> dict:
        out = dict(base)
        for k, v in (extra or {}).items():
            if k not in base:
                continue
            if isinstance(base[k], dict):
                if isinstance(v, dict):
                    out[k] = mezclar(base[k], v)
            elif compatible(base[k], v):
                out[k] = v
        return out
    res = copy.deepcopy(mezclar(DEFECTOS, cfg if isinstance(cfg, dict) else {}))
    if not _REPO_RE.match(str(res["ci"]["repo"])):
        res["ci"]["repo"] = DEFECTOS["ci"]["repo"]
    res["max_avisos_por_hora"] = max(1, int(res["max_avisos_por_hora"]))
    res["tick_segundos"] = max(1, int(res["tick_segundos"]))
    return res


# ── Avisos y decisión ──────────────────────────────────────────────────────
class Modo(Enum):
    HABLAR = "hablar"      # aviso corto hablado + tablet
    VISUAL = "visual"      # solo notificación visual
    DIFERIR = "diferir"    # no ahora; se reintenta en el siguiente sondeo


@dataclass(frozen=True)
class Aviso:
    regla: str
    clave: str
    texto: str
    es_recordatorio: bool = False


class ReglaDesactivada(Exception):  # noqa: N818 — no es un error de programa: es un estado
    """La regla no puede funcionar en esta máquina; el mensaje dice cómo arreglarlo."""


# ── Fuentes reales (se sustituyen en los tests) ────────────────────────────
def _correr(cmd: list[str], timeout: float = 5.0) -> str | None:
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout if out.returncode == 0 else None


MSG_SIN_IDLE = ("No puedo medir la inactividad del PC, señor: falta `xprintidle` "
                "(sudo apt install xprintidle) y el IdleMonitor de GNOME no responde. "
                "El aviso de pausas queda desactivado.")


def inactividad_segundos() -> float:
    """Segundos sin tocar teclado/ratón: xprintidle o IdleMonitor de Mutter (DBus)."""
    if shutil.which("xprintidle"):
        s = _correr(["xprintidle"])
        if s and s.strip().isdigit():
            return int(s.strip()) / 1000.0
    if shutil.which("gdbus"):
        s = _correr(["gdbus", "call", "--session", "--dest", "org.gnome.Mutter.IdleMonitor",
                     "--object-path", "/org/gnome/Mutter/IdleMonitor/Core",
                     "--method", "org.gnome.Mutter.IdleMonitor.GetIdletime"])
        m = re.search(r"uint64\s+(\d+)", s or "")
        if m:
            return int(m.group(1)) / 1000.0
    raise ReglaDesactivada(MSG_SIN_IDLE)


def eventos_calendario(ahora: datetime, hasta: datetime) -> list[tuple[str, str, datetime]]:
    """(id, titulo, inicio) de los eventos con hora entre `ahora` y `hasta`, vía el
    servicio de `tools/gcalendar.py` (solo lectura). Sin configurar -> desactivada."""
    from jarvis_local.tools import gcalendar
    try:
        import googleapiclient  # noqa: F401
    except ImportError as e:
        raise ReglaDesactivada(gcalendar.SETUP_MSG) from e
    if not gcalendar.CREDENTIALS_FILE.exists():
        raise ReglaDesactivada(gcalendar.SETUP_MSG)
    try:
        servicio = gcalendar._get_service()  # noqa: SLF001
    except gcalendar.ReauthRequired as e:
        raise ReglaDesactivada(gcalendar.REAUTH_MSG) from e
    items = servicio.events().list(
        calendarId="primary", timeMin=ahora.isoformat(), timeMax=hasta.isoformat(),
        maxResults=10, singleEvents=True, orderBy="startTime").execute().get("items", [])
    salida = []
    for ev in items:
        inicio = (ev.get("start") or {}).get("dateTime")   # los de todo el día no avisan
        if not inicio:
            continue
        with contextlib.suppress(ValueError):
            salida.append((str(ev.get("id", inicio)), str(ev.get("summary") or "una reunión"),
                           datetime.fromisoformat(inicio)))
    return salida


def push_reciente_git(ahora: datetime) -> tuple[str, datetime] | None:
    """(sha, momento) del último push de la rama actual, según el reflog de la
    referencia remota (git lo escribe al hacer push). None si no hay."""
    from jarvis_local.config import BASE_DIR
    base = str(BASE_DIR)
    rama = (_correr(["git", "-C", base, "rev-parse", "--abbrev-ref", "HEAD"]) or "").strip()
    if not rama or rama == "HEAD" or not re.match(r"^[\w./-]+$", rama):
        return None
    out = _correr(["git", "-C", base, "reflog", "show", "--date=unix", "-n", "1",
                   "--format=%H|%gd", f"refs/remotes/origin/{rama}"])
    m = re.match(r"^([0-9a-f]{40})\|.*@\{(\d+)\}", (out or "").strip())
    if not m:
        return None
    return m.group(1), datetime.fromtimestamp(int(m.group(2))).astimezone()


def estado_ci_github(repo: str, sha: str) -> tuple[str, str]:
    """('fallo'|'exito'|'pendiente'|'sin_checks', detalle) de los check-runs públicos
    del commit. Sin auth: 60 peticiones/hora por IP, de sobra a 1 cada 5 min."""
    if not _REPO_RE.match(repo) or not _SHA_RE.match(sha):
        raise ValueError("repo o sha inválidos")
    req = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/commits/{sha}/check-runs?per_page=100",
        headers={"Accept": "application/vnd.github+json", "User-Agent": "jarvis-proactivo"})
    with urllib.request.urlopen(req, timeout=10) as r:  # noqa: S310 — https fijo
        datos = json.loads(r.read().decode("utf-8"))
    return clasificar_check_runs(datos)


def clasificar_check_runs(datos: dict) -> tuple[str, str]:
    runs = datos.get("check_runs") or []
    if not runs:
        return "sin_checks", ""
    malos = [str(r.get("name", "?")) for r in runs
             if r.get("status") == "completed"
             and r.get("conclusion") in ("failure", "timed_out", "startup_failure")]
    if malos:
        return "fallo", ", ".join(malos[:3])
    if any(r.get("status") != "completed" for r in runs):
        return "pendiente", ""
    return "exito", ""


def detectar_ocupado() -> str | None:
    """'llamada' o 'pantalla completa' si el usuario no debería ser interrumpido
    con voz; None si no se detecta (o no se puede saber). Mejor esfuerzo: la
    pantalla completa solo se ve en X11/XWayland (xprop)."""
    if shutil.which("pactl"):
        s = _correr(["pactl", "list", "source-outputs"]) or ""
        if re.search(r"(?im)^\s*(application\.name|application\.process\.binary)\s*=\s*\"[^\"]*"
                     r"(zoom|teams|skype|discord|webex|jitsi|slack)", s):
            return "llamada"
    if shutil.which("xprop"):
        raiz = _correr(["xprop", "-root", "_NET_ACTIVE_WINDOW"]) or ""
        m = re.search(r"0x[0-9a-fA-F]+", raiz)
        if m and int(m.group(0), 16) != 0:
            estado = _correr(["xprop", "-id", m.group(0), "_NET_WM_STATE"]) or ""
            if "_NET_WM_STATE_FULLSCREEN" in estado:
                return "pantalla completa"
    return None


# ── Reglas ─────────────────────────────────────────────────────────────────
class Regla:
    nombre = "regla"

    def __init__(self, sondeo_s: float) -> None:
        self.sondeo_s = float(sondeo_s)

    def evaluar(self, ahora: datetime) -> list[Aviso]:  # pragma: no cover - interfaz
        raise NotImplementedError

    def confirmar(self, aviso: Aviso, ahora: datetime) -> None:
        """El servicio realmente emitió el aviso."""


class ReglaReuniones(Regla):
    nombre = "reuniones"

    def __init__(self, antelacion_min: float, sondeo_s: float,
                 eventos: Callable[[datetime, datetime], list[tuple[str, str, datetime]]]
                 = eventos_calendario) -> None:
        super().__init__(sondeo_s)
        self.antelacion = timedelta(minutes=antelacion_min)
        self._eventos = eventos

    def evaluar(self, ahora: datetime) -> list[Aviso]:
        avisos = []
        for ev_id, titulo, inicio in self._eventos(ahora, ahora + self.antelacion):
            falta = inicio - ahora
            if timedelta(0) < falta <= self.antelacion:
                mins = max(1, round(falta.total_seconds() / 60))
                texto = f"Señor, {titulo[:100]} empieza en {mins} min."
                avisos.append(Aviso(self.nombre, f"reu:{ev_id}:{inicio.isoformat()}", texto))
        return avisos


class ReglaPausa(Regla):
    nombre = "pausa"

    def __init__(self, horas_uso: float, inactividad_reinicia_min: float, sondeo_s: float,
                 inactividad: Callable[[], float] = inactividad_segundos) -> None:
        super().__init__(sondeo_s)
        self.limite = timedelta(hours=horas_uso)
        self.umbral_idle = inactividad_reinicia_min * 60.0
        self._idle = inactividad
        self._inicio_uso: datetime | None = None

    def evaluar(self, ahora: datetime) -> list[Aviso]:
        if self._idle() >= self.umbral_idle:      # se levantó: el uso continuo se reinicia
            self._inicio_uso = None
            return []
        if self._inicio_uso is None:
            self._inicio_uso = ahora
            return []
        if ahora - self._inicio_uso >= self.limite:
            horas = round(self.limite.total_seconds() / 3600, 1)
            return [Aviso(self.nombre, f"pausa:{self._inicio_uso.isoformat()}",
                          f"Señor, lleva {horas:g} horas seguidas. Estire las piernas un momento.")]
        return []

    def confirmar(self, aviso: Aviso, ahora: datetime) -> None:
        self._inicio_uso = ahora                   # la siguiente pausa, otras 3 h después


class ReglaCI(Regla):
    nombre = "ci"

    def __init__(self, repo: str, sondeo_s: float, ventana_push_min: float,
                 push_reciente: Callable[[datetime], tuple[str, datetime] | None]
                 = push_reciente_git,
                 estado: Callable[[str, str], tuple[str, str]] = estado_ci_github) -> None:
        super().__init__(sondeo_s)
        self.repo = repo
        self.ventana = timedelta(minutes=ventana_push_min)
        self._push = push_reciente
        self._estado = estado
        self._resueltos: set[str] = set()

    def evaluar(self, ahora: datetime) -> list[Aviso]:
        push = self._push(ahora)
        if push is None:
            return []
        sha, cuando = push
        if sha in self._resueltos or ahora - cuando > self.ventana:
            return []                              # sin push reciente no se toca la red
        estado, detalle = self._estado(self.repo, sha)
        if estado == "exito":
            self._resueltos.add(sha)
        elif estado == "fallo":
            return [Aviso(self.nombre, f"ci:{sha}",
                          f"Señor, el CI de Jarvis falló en {sha[:7]}: {detalle[:120]}.")]
        return []

    def confirmar(self, aviso: Aviso, ahora: datetime) -> None:
        self._resueltos.add(aviso.clave.removeprefix("ci:"))


# ── Comandos de voz de no molestar ─────────────────────────────────────────
@dataclass(frozen=True)
class ComandoNoMolestar:
    activar: bool
    minutos: int | None = None     # None = usar el valor por defecto


_NUMEROS = {"un": 1, "una": 1, "uno": 1, "dos": 2, "tres": 3, "cuatro": 4, "cinco": 5,
            "seis": 6, "ocho": 8, "diez": 10, "quince": 15, "veinte": 20, "treinta": 30,
            "cuarenta": 40, "sesenta": 60}
_MAX_DND_MIN = 24 * 60


def _norm(texto: str) -> str:
    t = unicodedata.normalize("NFD", texto.lower())
    return "".join(c for c in t if unicodedata.category(c) != "Mn").strip(" .,;!¡?¿")


def interpretar_no_molestar(texto: str) -> ComandoNoMolestar | None:
    """'no me molestes una hora' / 'modo no molestar' / 'ya puedes molestarme'.
    Solo reconoce frases que EMPIEZAN así: una pregunta o una frase larga que
    mencione 'molestar' no activa nada."""
    t = _norm(texto or "")
    t = re.sub(r"^(jarvis|oye jarvis)[,\s]+", "", t)
    if len(t) > 80:
        return None
    if re.match(r"^(ya )?(puedes|podes) molestarme\b|^(desactiva|quita|apaga)( el)? "
                r"(modo )?no molestar\b|^vuelve a avisarme\b", t):
        return ComandoNoMolestar(False)
    if not re.match(r"^(no me molestes|no molestar|(activa|pon)( el)? modo no molestar|"
                    r"modo no molestar)\b", t):
        return None
    if re.search(r"\bmedia hora\b", t):
        return ComandoNoMolestar(True, 30)
    m = re.search(r"\b(\d{1,4}|[a-z]+)\s*(horas?|h|minutos?|min)\b", t)
    if m:
        n_txt, unidad = m.groups()
        n = int(n_txt) if n_txt.isdigit() else _NUMEROS.get(n_txt)
        if n:
            mins = n * 60 if unidad.startswith("h") else n
            return ComandoNoMolestar(True, min(mins, _MAX_DND_MIN))
    return ComandoNoMolestar(True, None)


# ── Servicio ───────────────────────────────────────────────────────────────
def _hora(txt: str, defecto: time) -> time:
    try:
        h, m = str(txt).split(":")
        return time(int(h), int(m))
    except (ValueError, TypeError):
        return defecto


@dataclass
class ServicioProactivo:
    hablar: Callable[[str], None]
    visual: Callable[[str], None]
    config: dict = field(default_factory=lambda: cargar_config(None))
    reloj: Callable[[], datetime] = lambda: datetime.now().astimezone()
    ocupado: Callable[[], str | None] = detectar_ocupado
    reglas: list[Regla] | None = None
    esperar: Callable[[float], bool] | None = None   # (segundos) -> True si hay que parar

    def __post_init__(self) -> None:
        self._lock = threading.RLock()
        self._dnd_hasta: datetime | None = None
        self._emitidos: deque[datetime] = deque()
        self._avisados: deque[str] = deque(maxlen=200)
        self._proximo: dict[str, datetime] = {}
        self.desactivadas: dict[str, str] = {}
        self._parar = threading.Event()
        self._hilo: threading.Thread | None = None
        if self.reglas is None:
            self.reglas = self._reglas_por_config()

    def _reglas_por_config(self) -> list[Regla]:
        c = self.config
        reglas: list[Regla] = []
        if c["reuniones"]["activo"]:
            reglas.append(ReglaReuniones(c["reuniones"]["antelacion_min"],
                                         c["reuniones"]["sondeo_segundos"]))
        if c["pausa"]["activo"]:
            reglas.append(ReglaPausa(c["pausa"]["horas_uso"],
                                     c["pausa"]["inactividad_reinicia_min"],
                                     c["pausa"]["sondeo_segundos"]))
        if c["ci"]["activo"]:
            reglas.append(ReglaCI(c["ci"]["repo"], c["ci"]["sondeo_segundos"],
                                  c["ci"]["ventana_push_min"]))
        return reglas

    # ── no molestar ──
    def activar_no_molestar(self, minutos: int | None = None) -> datetime:
        mins = minutos or int(self.config["no_molestar_defecto_min"])
        mins = max(1, min(int(mins), _MAX_DND_MIN))
        with self._lock:
            self._dnd_hasta = self.reloj() + timedelta(minutes=mins)
            return self._dnd_hasta

    def desactivar_no_molestar(self) -> None:
        with self._lock:
            self._dnd_hasta = None

    def no_molestar_activo(self, ahora: datetime | None = None) -> bool:
        ahora = ahora or self.reloj()
        with self._lock:
            if self._dnd_hasta is not None:
                if ahora < self._dnd_hasta:
                    return True
                self._dnd_hasta = None
        h = self.config["horario_no_molestar"]
        if not h["activo"]:
            return False
        desde, hasta = _hora(h["desde"], time(22, 0)), _hora(h["hasta"], time(7, 0))
        ahora_t = ahora.timetz().replace(tzinfo=None)
        if desde <= hasta:
            return desde <= ahora_t < hasta
        return ahora_t >= desde or ahora_t < hasta     # cruza la medianoche

    def manejar_texto(self, texto: str) -> str | None:
        """Si `texto` es una orden de no molestar la aplica y devuelve la respuesta de
        Jarvis; si no, None (el texto sigue su camino normal al chat)."""
        cmd = interpretar_no_molestar(texto)
        if cmd is None:
            return None
        if not cmd.activar:
            self.desactivar_no_molestar()
            return "De acuerdo, señor. Vuelvo a avisarle cuando haga falta."
        hasta = self.activar_no_molestar(cmd.minutos)
        return f"Entendido, señor. No lo molesto hasta las {hasta:%H:%M}."

    # ── decisión y emisión ──
    def _limite_alcanzado(self, ahora: datetime) -> bool:
        while self._emitidos and ahora - self._emitidos[0] >= timedelta(hours=1):
            self._emitidos.popleft()
        return len(self._emitidos) >= self.config["max_avisos_por_hora"]

    def decidir(self, aviso: Aviso, ahora: datetime) -> Modo:
        with self._lock:
            if self.no_molestar_activo(ahora):
                return Modo.VISUAL if aviso.es_recordatorio else Modo.DIFERIR
            if self._limite_alcanzado(ahora):
                return Modo.VISUAL if aviso.es_recordatorio else Modo.DIFERIR
        if self.ocupado():
            return Modo.VISUAL
        return Modo.HABLAR

    def _emitir(self, aviso: Aviso, ahora: datetime) -> bool:
        """True si el aviso se consumió (hablado o visual); False si se difiere."""
        modo = self.decidir(aviso, ahora)
        if modo is Modo.DIFERIR:
            return False
        texto = aviso.texto[:_MAX_TEXTO]
        try:
            (self.hablar if modo is Modo.HABLAR else self.visual)(texto)
        except Exception:
            log.exception("No se pudo emitir el aviso %s", aviso.clave)
            return False
        with self._lock:
            self._emitidos.append(ahora)
            self._avisados.append(aviso.clave)
        return True

    def recordatorio(self, mensaje: str) -> None:
        """Gancho para `reminders._notify_hook`: el recordatorio pedido por el usuario
        nunca se pierde (en no molestar o sobre el límite sale como notificación)."""
        ahora = self.reloj()
        aviso = Aviso("recordatorio", f"rec:{ahora.isoformat()}:{mensaje[:40]}",
                      mensaje, es_recordatorio=True)
        self._emitir(aviso, ahora)

    def tick(self) -> list[Aviso]:
        """Una pasada: evalúa las reglas que toquen y emite lo que proceda."""
        ahora = self.reloj()
        emitidos: list[Aviso] = []
        for regla in self.reglas or []:
            if regla.nombre in self.desactivadas:
                continue
            if ahora < self._proximo.get(regla.nombre, ahora):
                continue
            self._proximo[regla.nombre] = ahora + timedelta(seconds=regla.sondeo_s)
            try:
                avisos = regla.evaluar(ahora)
            except ReglaDesactivada as e:
                self.desactivadas[regla.nombre] = str(e)
                log.warning("Proactivo: regla '%s' desactivada. %s", regla.nombre, e)
                continue
            except Exception as e:
                log.warning("Proactivo: regla '%s' falló (se reintenta): %s", regla.nombre, e)
                continue
            for aviso in avisos:
                if aviso.clave in self._avisados:
                    continue
                if self._emitir(aviso, ahora):
                    regla.confirmar(aviso, ahora)
                    emitidos.append(aviso)
        return emitidos

    # ── hilo ──
    def iniciar(self) -> None:
        if not self.config["enabled"] or (self._hilo and self._hilo.is_alive()):
            return
        self._parar.clear()
        self._hilo = threading.Thread(target=self._bucle, name="proactivo", daemon=True)
        self._hilo.start()

    def detener(self) -> None:
        self._parar.set()

    def _bucle(self) -> None:
        espera = self.esperar or (lambda s: self._parar.wait(s))
        while not self._parar.is_set():
            try:
                self.tick()
            except Exception:
                log.exception("Proactivo: fallo inesperado en la pasada")
            if espera(float(self.config["tick_segundos"])):
                break
