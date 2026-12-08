"""Cámara (Fase 6) cableada al robot: mirada, regreso -> saludo, fallos y apagada por defecto.
Sin cámara real ni cv2: dobles y una imagen sintética."""
from __future__ import annotations

import threading
import time

import pytest
from PySide6.QtCore import QObject, Signal

from jarvis_local.ui.robot.camara import CamaraCaras, CamaraNoDisponible
from jarvis_local.ui.robot.puente import CURSOR_QUIETO_S, RobotBridge
from jarvis_local.ui.robot.runtime import MENSAJE_REGRESO, RobotRuntime


class _Reloj:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def _vistos(senal):
    v: list = []
    senal.connect(lambda *a: v.append(a))
    return v


# ── puente: la cámara solo manda cuando el cursor está quieto ─────────────
def test_mirada_de_cara_cede_ante_el_cursor():
    reloj = _Reloj()
    b = RobotBridge(reloj=reloj)
    cursor = _vistos(b.cursor)
    assert b.poner_mirada_cara(0.5, -0.2)            # nunca se movió el cursor
    b.poner_cursor(0.1, 0.1)
    assert not b.poner_mirada_cara(0.5, -0.2)         # lo acaban de mover
    reloj.t += CURSOR_QUIETO_S + 0.1
    assert b.poner_mirada_cara(2.0, -3.0)             # quieto: se acota a -1..1
    assert cursor == [(0.5, -0.2), (0.1, 0.1), (1.0, -1.0)]


@pytest.mark.parametrize("x,y", [(float("nan"), 0), (0, float("inf")), ("a", 0), (None, 0)])
def test_mirada_de_cara_rechaza_valores_malos(x, y):
    b = RobotBridge(reloj=_Reloj())
    cursor = _vistos(b.cursor)
    assert not b.poner_mirada_cara(x, y)
    assert cursor == []


# ── runtime ───────────────────────────────────────────────────────────────
class _Vm(QObject):
    stateChanged = Signal(str)


class _Chat(QObject):
    userTurn = Signal(str)
    assistantToken = Signal(str)
    assistantEnd = Signal(str, str, str)
    errorTurn = Signal(str)
    cerebroChanged = Signal(str)
    toolStarted = Signal(str)
    busy = False

    def cancel(self):
        pass


class _Voz(QObject):
    audio = Signal(float, list)
    micStateChanged = Signal(str)
    boca = Signal(float, float)
    transcribed = Signal(str)
    notice = Signal(str)
    listenNotice = Signal(str)

    def __init__(self):
        super().__init__()
        self.dicho: list[str] = []

    def set_busy_check(self, fn):
        pass

    def speak(self, texto):
        self.dicho.append(texto)

    def shutdown(self):
        pass


class _Proactivo:
    def __init__(self, molestar=False):
        self.molestar = molestar

    def no_molestar_activo(self):
        return self.molestar

    def detener(self):
        pass


class _CamaraFalsa:
    def __init__(self, al_mirar, al_evento):
        self.al_mirar, self.al_evento = al_mirar, al_evento
        self.iniciada = self.detenida = False

    def iniciar(self):
        self.iniciada = True

    def detener(self):
        self.detenida = True


@pytest.fixture
def rt(qapp):
    b = RobotBridge(reloj=_Reloj())
    voz = _Voz()
    r = RobotRuntime(b, _Vm(), _Chat(), voz, alternar_chat=lambda: None,
                     cerrar_chat=lambda: None, voz_activada=lambda: True)
    return r, b, voz


def test_apagada_por_defecto_no_arranca_hilo(rt):
    r, _b, _v = rt
    hilos = threading.active_count()
    creadas = []
    for cfg in (None, {}, {"camara": False}, {"camara": "true"}):
        assert not r.instalar_camara(cfg or {}, fabrica=lambda *a: creadas.append(a))
    assert creadas == [] and r.camara is None
    assert threading.active_count() == hilos


def test_cara_lleva_la_mirada_cuando_el_cursor_esta_quieto(rt):
    r, b, _v = rt
    camaras: list[_CamaraFalsa] = []

    def fabrica(m, e):
        camaras.append(_CamaraFalsa(m, e))
        return camaras[-1]

    assert r.instalar_camara({"camara": True}, fabrica=fabrica)
    assert camaras[0].iniciada
    cursor = _vistos(b.cursor)
    camaras[0].al_mirar(0.3, -0.4)
    assert cursor == [(0.3, -0.4)]
    r.cerrar()
    assert camaras[0].detenida and r.camara is None


def _regreso(rt, *, voz=True, molestar=False):
    r, b, v = rt
    r._voz_activada = lambda: voz  # noqa: SLF001
    r.proactivo = _Proactivo(molestar)
    ritual, mensajes = _vistos(b.ritual), _vistos(b.mensaje)
    r._cambio_de_presencia("regreso")  # noqa: SLF001
    return ritual, mensajes, v.dicho


def test_regreso_saluda_con_clip_texto_y_voz(rt):
    ritual, mensajes, dicho = _regreso(rt)
    assert ritual == [()]
    assert mensajes == [("jarvis", MENSAJE_REGRESO)]
    assert dicho == [MENSAJE_REGRESO]


def test_regreso_con_voz_apagada_solo_escribe(rt):
    ritual, mensajes, dicho = _regreso(rt, voz=False)
    assert ritual == [()] and mensajes and dicho == []


def test_no_molestar_silencia_el_saludo(rt):
    ritual, mensajes, dicho = _regreso(rt, molestar=True)
    assert ritual == [] and mensajes == [] and dicho == []


def test_ausente_no_saluda(rt):
    r, b, v = rt
    ritual = _vistos(b.ritual)
    r._cambio_de_presencia("ausente")  # noqa: SLF001
    assert ritual == [] and v.dicho == []


def test_regreso_con_reloj_falso_de_punta_a_punta(rt, qapp):
    """Cámara real (hilo) con imagen sintética y reloj falso: cara, 6 min sin cara, cara."""
    r, b, v = rt
    reloj = _Reloj()
    cara = {"hay": True}

    class _Cap:
        def read(self):
            return True, "frame-sintetico"

        def release(self):
            pass

    def detector(_frame):
        return (80.0, 40.0, 100, 100) if cara["hay"] else None

    def fabrica(m, e):
        return CamaraCaras(m, e, abrir=lambda _i: _Cap(), detector=detector, reloj=reloj)

    ritual, cursor = _vistos(b.ritual), _vistos(b.cursor)
    assert r.instalar_camara({"camara": True}, fabrica=fabrica)

    def esperar(cond):
        fin = time.monotonic() + 5
        while time.monotonic() < fin and not cond():
            qapp.processEvents()
            time.sleep(0.01)
        assert cond()

    esperar(lambda: cursor)
    assert cursor[0][0] == pytest.approx(-0.6) and cursor[0][1] == pytest.approx(0.2)
    cara["hay"] = False
    reloj.t += 10          # te vas (>5 s sin cara)
    time.sleep(0.7)
    reloj.t += 400         # más de 5 min fuera
    time.sleep(0.7)
    cara["hay"] = True
    esperar(lambda: ritual)
    r.cerrar()
    assert v.dicho == [MENSAJE_REGRESO]


def test_sin_camara_o_cv2_avisa_una_vez_y_no_falla(rt):
    r, b, _v = rt
    mensajes = _vistos(b.mensaje)

    def sin_cv2(_m, _e):
        raise CamaraNoDisponible("Falta OpenCV para la cámara. Instálalo con: pip install opencv-python-headless")

    assert not r.instalar_camara({"camara": True}, fabrica=sin_cv2)
    assert r.camara is None
    assert len(mensajes) == 1 and mensajes[0][0] == "aviso" and "pip install" in mensajes[0][1]


def test_error_inesperado_de_la_camara_no_propaga(rt):
    r, b, _v = rt
    mensajes = _vistos(b.mensaje)

    def rota(_m, _e):
        raise OSError("boom")

    assert not r.instalar_camara({"camara": True}, fabrica=rota)
    assert len(mensajes) == 1


def test_camara_real_sin_cv2_da_aviso_accionable(rt, monkeypatch):
    """Sin inyectar nada: CamaraCaras de verdad con `import cv2` fallando (no se abre
    ninguna cámara real: privacidad)."""
    import builtins
    original = builtins.__import__

    def sin_cv2(nombre, *a, **k):
        if nombre == "cv2":
            raise ImportError("simulado")
        return original(nombre, *a, **k)

    monkeypatch.setattr(builtins, "__import__", sin_cv2)
    r, b, _v = rt
    mensajes = _vistos(b.mensaje)
    assert not r.instalar_camara({"camara": True})
    assert len(mensajes) == 1 and "opencv" in mensajes[0][1].lower()
