import threading

import pytest

from jarvis_local.ui.robot.camara import (
    CamaraCaras,
    CamaraNoDisponible,
    SeguidorPresencia,
    mirada_desde_cara,
)


def test_mirada_centro_y_bordes_espejados():
    assert mirada_desde_cara(50, 50, 100, 100) == (0.0, 0.0)
    assert mirada_desde_cara(0, 0, 100, 100) == (1.0, 1.0)
    assert mirada_desde_cara(100, 100, 100, 100) == (-1.0, -1.0)
    assert mirada_desde_cara(500, -500, 100, 100) == (-1.0, 1.0)  # se acota
    with pytest.raises(ValueError):
        mirada_desde_cara(1, 1, 0, 10)


class Reloj:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def test_ausencia_y_regreso_con_reloj_falso():
    r = Reloj()
    s = SeguidorPresencia(r)
    assert s.ver(True) is None
    r.t = 2
    assert s.ver(False) is None          # parpadeo: aún no ausente
    r.t = 6
    assert s.ver(False) == "ausente"
    r.t = 400
    assert s.ver(True) == "regreso"      # >5 min fuera
    assert s.ver(True) is None           # una sola vez


def test_ausencia_corta_no_saluda():
    r = Reloj()
    s = SeguidorPresencia(r)
    r.t = 10
    assert s.ver(False) == "ausente"
    r.t = 60
    assert s.ver(True) is None


def test_sin_cv2_error_accionable(monkeypatch):
    import builtins
    real = builtins.__import__

    def falso(nombre, *a, **k):
        if nombre == "cv2":
            raise ImportError
        return real(nombre, *a, **k)
    monkeypatch.setattr(builtins, "__import__", falso)
    with pytest.raises(CamaraNoDisponible, match="pip install opencv"):
        CamaraCaras(lambda *_: None, lambda _e: None).iniciar()


def test_camara_que_no_abre_da_error_accionable():
    class Cerrada:
        def isOpened(self): return False  # noqa: N802
    import sys
    import types
    cv2 = types.SimpleNamespace(VideoCapture=lambda _i: Cerrada())
    sys.modules["cv2"] = cv2
    try:
        with pytest.raises(CamaraNoDisponible, match="/dev/video"):
            CamaraCaras(lambda *_: None, lambda _e: None).iniciar()
    finally:
        del sys.modules["cv2"]


def test_bucle_entrega_mirada_y_libera():
    miradas, listo, liberada = [], threading.Event(), threading.Event()

    class Cap:
        def read(self): return True, object()
        def release(self): liberada.set()

    def al_mirar(x, y):
        miradas.append((x, y))
        listo.set()

    c = CamaraCaras(al_mirar, lambda _e: None, abrir=lambda _i: Cap(),
                    detector=lambda _f: (25, 50, 100, 100))
    c.iniciar()
    assert listo.wait(2)
    c.detener()
    assert miradas[0] == (0.5, 0.0)
    assert liberada.is_set()
