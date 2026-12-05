"""Fase 10: ritual de arranque, modo demo, autoarranque con el robot y script de grabación."""
from __future__ import annotations

import os
import re
import stat
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from jarvis_local.ui.robot import ritual
from jarvis_local.ui.robot.demo import EVENTOS_EJEMPLO, GuionDemo
from jarvis_local.ui.robot.puente import RobotBridge
from jarvis_local.ui.robot.ritual import (
    Fuentes,
    Ritual,
    configuracion,
    resumen_pendientes,
    saludo_por_hora,
)

RAIZ = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _t(h: int, m: int = 0) -> datetime:
    return datetime(2026, 12, 5, h, m)


# ── saludo y resumen ─────────────────────────────────────────────────────────
@pytest.mark.parametrize("hora, esperado", [
    (5, "Buenos días"), (9, "Buenos días"), (11, "Buenos días"),
    (12, "Buenas tardes"), (15, "Buenas tardes"), (19, "Buenas tardes"),
    (20, "Buenas noches"), (23, "Buenas noches"), (0, "Buenas noches"), (4, "Buenas noches"),
])
def test_saludo_segun_la_hora(hora, esperado):
    assert saludo_por_hora(_t(hora), "Ana") == f"{esperado}, Ana."


def test_saludo_sin_nombre_usa_el_tratamiento():
    assert saludo_por_hora(_t(9), "") == "Buenos días, señor."
    assert saludo_por_hora(_t(9), "  ") == "Buenos días, señor."


def test_resumen_vacio_si_no_hay_nada():
    assert resumen_pendientes([], [], []) == ""


def test_resumen_junta_reuniones_recordatorios_y_temas():
    eventos = [{"titulo": "Daily", "inicio": _t(10, 30), "todo_el_dia": False},
               {"titulo": "Cena", "inicio": _t(21), "todo_el_dia": False}]
    recordatorios = [{"texto": "llamar al banco", "hora": _t(15)}]
    texto = resumen_pendientes(eventos, recordatorios, ["terminar el portafolio", "", "revisar CI", "tercero"])
    assert "2 eventos pendientes hoy" in texto and "Daily a las 10:30" in texto
    assert "1 recordatorio: llamar al banco a las 15:00" in texto
    assert "Quedó abierto: terminar el portafolio; revisar CI." in texto
    assert "tercero" not in texto          # tope de temas


def _fuentes(**kw) -> Fuentes:
    base = dict(nombre=lambda: "Ana",
                eventos=lambda ahora: [{"titulo": "Daily", "inicio": _t(10, 30), "todo_el_dia": False}],
                recordatorios=lambda ahora: [{"texto": "pagar", "hora": _t(16)}],
                temas=lambda: ["el portafolio"])
    base.update(kw)
    return Fuentes(**base)


def _ritual(fuentes=None, *, voz=True, dnd=False, hora=9, con_tarjeta=True):
    reg = SimpleNamespace(mostrado=[], hablado=[], tarjetas=[], abierta=0)
    r = Ritual(fuentes or _fuentes(), reloj=lambda: _t(hora),
               mostrar=reg.mostrado.append, hablar=reg.hablado.append,
               tarjeta=reg.tarjetas.append if con_tarjeta else None,
               abrir_tablet=lambda: setattr(reg, "abierta", reg.abierta + 1),
               voz_activada=lambda: voz, no_molestar=lambda: dnd)
    return r, reg


def test_ritual_muestra_abre_tablet_pone_tarjeta_y_habla():
    r, reg = _ritual(hora=9)
    texto = r.ejecutar()
    assert texto and texto.startswith("Buenos días, Ana.")
    assert reg.mostrado == [texto] and reg.hablado == [texto]
    assert reg.abierta == 1
    assert reg.tarjetas and reg.tarjetas[0]["tipo"] == "agenda"
    assert reg.tarjetas[0]["eventos"] == [{"hora": "10:30", "titulo": "Daily"}]


def test_ritual_no_habla_si_tts_apagado_pero_si_muestra():
    r, reg = _ritual(voz=False)
    assert r.ejecutar()
    assert reg.hablado == [] and len(reg.mostrado) == 1


def test_ritual_en_no_molestar_no_hace_nada():
    r, reg = _ritual(dnd=True)
    assert r.ejecutar() is None
    assert reg.mostrado == reg.hablado == reg.tarjetas == [] and reg.abierta == 0


def test_ritual_sobrevive_a_fuentes_rotas():
    def rota(*_a):
        raise RuntimeError("sin red")
    r, reg = _ritual(_fuentes(eventos=rota, recordatorios=rota, temas=rota, nombre=rota), hora=21)
    assert r.ejecutar() == "Buenas noches, señor."
    assert reg.tarjetas == []


def test_ritual_sin_pendientes_solo_saluda():
    r, reg = _ritual(_fuentes(eventos=lambda a: [], recordatorios=lambda a: [], temas=lambda: []), hora=14)
    assert r.ejecutar() == "Buenas tardes, Ana."
    assert reg.tarjetas == []


def test_no_molestar_que_falla_no_impide_el_saludo():
    def rota():
        raise RuntimeError
    r = Ritual(_fuentes(), reloj=lambda: _t(9), mostrar=lambda t: None, hablar=lambda t: None,
               voz_activada=lambda: False, no_molestar=rota)
    assert r.ejecutar()


def test_configuracion_por_defecto_y_valores_invalidos():
    assert configuracion(None) == {"ritual": True, "retraso_s": 2.5}
    assert configuracion({"ritual": False, "retraso_s": 4}) == {"ritual": False, "retraso_s": 4.0}
    assert configuracion({"ritual": "no", "retraso_s": -3}) == {"ritual": True, "retraso_s": 2.5}
    assert configuracion({"retraso_s": True})["retraso_s"] == 2.5


# ── cableado con el runtime ──────────────────────────────────────────────────
def _runtime_falso(bridge, *, voz=True, dnd=False):
    hablado: list[str] = []
    proactivo = SimpleNamespace(no_molestar_activo=lambda: dnd)
    rt = SimpleNamespace(bridge=bridge, proactivo=proactivo, _voz_activada=lambda: voz,
                         _hablar=lambda t, e=None: hablado.append(t))
    return rt, hablado


def _bombear(qapp, condicion, tope=3.0):
    fin = time.monotonic() + tope
    while time.monotonic() < fin and not condicion():
        qapp.processEvents()
        time.sleep(0.01)
    qapp.processEvents()


def _escucha(bridge):
    visto = SimpleNamespace(ritual=0, mensajes=[])
    bridge.ritual.connect(lambda: setattr(visto, "ritual", visto.ritual + 1))
    bridge.mensaje.connect(lambda rol, t: visto.mensajes.append((rol, t)))
    return visto


def test_iniciar_ritual_desactivado_no_hace_nada(qapp):
    bridge = RobotBridge()
    rt, _ = _runtime_falso(bridge)
    assert ritual.iniciar_ritual(rt, config={"ritual": False}, fuentes=_fuentes()) is None


def test_iniciar_ritual_al_conectar_la_escena_anima_y_saluda(qapp):
    bridge = RobotBridge()
    rt, hablado = _runtime_falso(bridge)
    abiertas: list[int] = []
    visto = _escucha(bridge)
    r = ritual.iniciar_ritual(rt, lambda: abiertas.append(1), config={"retraso_s": 0},
                              fuentes=_fuentes(), reloj=lambda: _t(9))
    assert r is not None and visto.ritual == 0      # la escena aún no está lista
    bridge.listo()
    assert visto.ritual == 1
    _bombear(qapp, lambda: hablado)
    assert hablado and hablado[0].startswith("Buenos días, Ana.")
    assert abiertas == [1]
    assert ("jarvis", hablado[0]) in visto.mensajes
    assert any(rol == "tarjeta" for rol, _ in visto.mensajes)
    bridge.conectado.emit()                          # reconexión de la escena: no repite
    qapp.processEvents()
    assert visto.ritual == 1


def test_iniciar_ritual_respeta_no_molestar_y_tts(qapp):
    bridge = RobotBridge()
    rt, hablado = _runtime_falso(bridge, dnd=True)
    visto = _escucha(bridge)
    ritual.iniciar_ritual(rt, lambda: None, config={"retraso_s": 0}, fuentes=_fuentes(), reloj=lambda: _t(9))
    bridge.listo()
    _bombear(qapp, lambda: False, tope=0.4)
    assert hablado == [] and visto.mensajes == []     # silencio total en no molestar

    bridge2 = RobotBridge()
    rt2, hablado2 = _runtime_falso(bridge2, voz=False)
    visto2 = _escucha(bridge2)
    ritual.iniciar_ritual(rt2, lambda: None, config={"retraso_s": 0}, fuentes=_fuentes(), reloj=lambda: _t(9))
    bridge2.listo()
    _bombear(qapp, lambda: visto2.mensajes)
    assert hablado2 == [] and visto2.mensajes     # TTS apagado: solo la tablet


# ── modo demo ────────────────────────────────────────────────────────────────
class _Planificador:
    """Reloj falso: `programar` anota y `correr` ejecuta en orden de tiempo."""
    def __init__(self):
        self.agenda: list[tuple[float, int, object]] = []

    def programar(self, segundos, fn):
        self.agenda.append((segundos, len(self.agenda), fn))

    def correr(self):
        for _, _i, fn in sorted(self.agenda, key=lambda a: (a[0], a[1])):
            fn()


def _guion(**kw):
    bridge = RobotBridge()
    plan = _Planificador()
    reg = SimpleNamespace(eventos=[], abierta=0, cerrada=0, hablado=[], callado=0)
    bridge.mensaje.connect(lambda rol, t: reg.eventos.append(("mensaje", rol, t)))
    bridge.token.connect(lambda t: reg.eventos.append(("token", t)))
    bridge.finRespuesta.connect(lambda t: reg.eventos.append(("fin", t)))
    bridge.estado.connect(lambda e: reg.eventos.append(("estado", e)))
    bridge.ritual.connect(lambda: reg.eventos.append(("ritual",)))
    guion = GuionDemo(bridge, abrir_chat=lambda: setattr(reg, "abierta", reg.abierta + 1),
                      cerrar_chat=lambda: setattr(reg, "cerrada", reg.cerrada + 1),
                      programar=plan.programar,
                      hablar=reg.hablado.append if kw.get("voz") else None,
                      callar=lambda: setattr(reg, "callado", reg.callado + 1))
    return guion, plan, reg


def test_demo_no_agenda_metodos_enlazados_de_qobject(qapp):
    """Regresión: `QTimer.singleShot(ms, bridge.poner_ritual)` añade un slot dinámico al puente,
    QWebChannel desalinea las señales y la escena deja de recibir ritual, estado y tablet."""
    import inspect

    from PySide6.QtCore import QObject
    guion, plan, _ = _guion()
    guion.reproducir()
    assert plan.agenda
    for _t, _i, fn in plan.agenda:
        propio = getattr(fn, "__self__", None) if inspect.ismethod(fn) else None
        assert not isinstance(propio, QObject), f"{fn!r} es un método enlazado de un QObject"


def test_demo_dura_unos_30_segundos(qapp):
    guion, _, _ = _guion()
    assert 20 <= guion.duracion <= 35


def test_demo_ejecuta_el_guion_con_reloj_falso(qapp):
    guion, plan, reg = _guion(voz=True)
    guion.reproducir()
    assert reg.abierta == 0                       # nada corre hasta que avance el reloj
    plan.correr()
    tipos = [e[0] for e in reg.eventos]
    assert tipos[0] == "ritual"
    mensajes = [e for e in reg.eventos if e[0] == "mensaje"]
    assert mensajes[0][1:] == ("usuario", "¿Qué tengo hoy?")
    assert mensajes[1][1] == "tarjeta" and '"agenda"' in mensajes[1][2]
    assert mensajes[2][1] == "usuario"            # la interrupción
    assert reg.abierta == 1 and reg.cerrada == 1 and guion.terminado
    # Se interrumpe a mitad: calla, cierra la respuesta incompleta y luego responde.
    assert reg.callado == 1
    fines = [e for e in reg.eventos if e[0] == "fin"]
    assert fines[0] == ("fin", "") and fines[1][1].startswith("La reunión de equipo")
    parcial = "".join(e[1] for e in reg.eventos[: reg.eventos.index(fines[0])] if e[0] == "token")
    assert parcial.startswith("Hoy tiene tres cosas") and "Atlas" not in parcial
    assert [e[1] for e in reg.eventos if e[0] == "estado"][-1] == "idle"
    assert len(reg.hablado) == 2


def test_demo_usa_solo_datos_ficticios_y_sin_voz_no_falla(qapp):
    guion, plan, reg = _guion()
    guion.reproducir()
    plan.correr()
    assert reg.hablado == []
    assert all("@" not in t and "http" not in t for _h, t in EVENTOS_EJEMPLO)


def test_demo_una_voz_rota_no_para_el_guion(qapp):
    bridge = RobotBridge()
    plan = _Planificador()

    def rota(_t):
        raise OSError("sin audio")
    guion = GuionDemo(bridge, abrir_chat=lambda: None, cerrar_chat=lambda: None,
                      programar=plan.programar, hablar=rota)
    guion.reproducir()
    plan.correr()
    assert guion.terminado


def test_app_demo_no_toca_la_red(qapp):
    codigo = (RAIZ / "jarvis_local/ui/robot/demo.py").read_text(encoding="utf-8")
    assert not re.search(r"\b(requests|urllib|httpx|socket|gcalendar|get_config)\b", codigo)


# ── autoarranque: lanzan el robot ────────────────────────────────────────────
def test_servicio_systemd_lanza_el_robot():
    unidad = (RAIZ / "scripts/jarvis.service").read_text(encoding="utf-8")
    exec_start = [ln for ln in unidad.splitlines() if ln.startswith("ExecStart=")]
    assert len(exec_start) == 1 and exec_start[0].endswith("-m jarvis_local.ui.robot")


def test_instalador_de_systemd_instala_la_unidad_del_robot():
    texto = (RAIZ / "scripts/install-systemd-service.sh").read_text(encoding="utf-8")
    assert "scripts/jarvis.service" in texto
    assert "jarvis_local.ui.(robot|hud)" in texto          # el pkill de instancias manuales
    assert "systemctl --user enable jarvis.service" in texto


def test_desktop_y_lanzador_abren_el_robot():
    desktop = (RAIZ / "scripts/jarvis.desktop").read_text(encoding="utf-8")
    assert "Exec=__REPO__/scripts/jarvis_launch.sh" in desktop
    lanzador = (RAIZ / "scripts/jarvis_launch.sh").read_text(encoding="utf-8")
    assert "jarvis_local.ui.hud.launch_check" in lanzador
    check = (RAIZ / "jarvis_local/ui/hud/launch_check.py").read_text(encoding="utf-8")
    assert "from jarvis_local.ui.robot.app import main" in check
    shim = (RAIZ / "jarvis_local/ui/hud/__main__.py").read_text(encoding="utf-8")
    assert "jarvis_local.ui.robot.app" in shim


def test_config_trae_el_ritual_activo():
    import yaml
    cfg = yaml.safe_load((RAIZ / "config.yaml").read_text(encoding="utf-8"))
    assert configuracion(cfg.get("arranque")) == {"ritual": True, "retraso_s": 2.5}


# ── scripts/grabar_demo.sh ───────────────────────────────────────────────────
def test_grabar_demo_existe_ejecutable_y_sin_rutas_de_usuario():
    ruta = RAIZ / "scripts/grabar_demo.sh"
    assert ruta.is_file()
    assert ruta.stat().st_mode & stat.S_IXUSR and os.access(ruta, os.X_OK)
    texto = ruta.read_text(encoding="utf-8")
    assert texto.startswith("#!/usr/bin/env bash")
    assert "/home/" not in texto and "omar" not in texto.lower()
    for pieza in ("x11grab", "pactl get-default-sink", ".monitor", "libx264", "-f pulse"):
        assert pieza in texto


def test_grabar_demo_pasa_bash_n():
    import subprocess
    r = subprocess.run(["bash", "-n", str(RAIZ / "scripts/grabar_demo.sh")], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_grabar_demo_rechaza_argumentos_malos():
    import subprocess
    r = subprocess.run(["bash", str(RAIZ / "scripts/grabar_demo.sh"), "--duracion", "abc"],
                       capture_output=True, text=True, timeout=10)
    # Sin ffmpeg falla antes por eso (1); con ffmpeg, por el argumento (2): nunca graba.
    assert r.returncode in (1, 2) or "--duracion" in r.stderr
