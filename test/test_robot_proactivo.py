"""Fase 5: el runtime del robot cablea el servicio proactivo (no molestar por voz,
recordatorios filtrados con tacto)."""
import pytest
from PySide6.QtCore import QObject, Signal

from jarvis_local.proactivo import ServicioProactivo, cargar_config
from jarvis_local.ui.robot.puente import RobotBridge
from jarvis_local.ui.robot.runtime import RobotRuntime


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


class _Vm(QObject):
    stateChanged = Signal(str)


class _Chat(QObject):
    userTurn = Signal(str)
    assistantToken = Signal(str)
    assistantEnd = Signal(str, str, str)
    cerebroChanged = Signal(str)
    toolStarted = Signal(str)
    errorTurn = Signal(str)

    def __init__(self):
        super().__init__()
        self.enviados: list[str] = []
        self.busy = False

    def send(self, texto, calidad=None):
        self.calidades = [*getattr(self, "calidades", []), calidad]
        self.enviados.append(texto)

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
        self.hablado: list[str] = []

    def set_busy_check(self, _fn):
        pass

    def speak(self, texto):
        self.hablado.append(texto)

    def shutdown(self):
        pass


def _montaje(qapp):
    b, chat, voz = RobotBridge(), _Chat(), _Voz()
    rt = RobotRuntime(b, _Vm(), chat, voz, alternar_chat=lambda: None,
                      cerrar_chat=lambda: None, voz_activada=lambda: True)
    srv = ServicioProactivo(hablar=lambda _t: None, visual=lambda _t: None,
                            config=cargar_config({"enabled": False}), reglas=[],
                            ocupado=lambda: None)
    mensajes: list[tuple[str, str]] = []
    b.mensaje.connect(lambda r, t: mensajes.append((r, t)))
    return rt, b, chat, voz, srv, mensajes


def test_no_molestar_por_voz_no_llega_al_modelo(qapp):
    rt, b, chat, voz, srv, mensajes = _montaje(qapp)
    rt.proactivo = srv
    b.enviar("no me molestes una hora")
    assert chat.enviados == [] and srv.no_molestar_activo()
    assert mensajes[0] == ("usuario", "no me molestes una hora")
    assert mensajes[1][0] == "jarvis" and voz.hablado == [mensajes[1][1]]
    voz.transcribed.emit("abre firefox")
    assert chat.enviados == ["abre firefox"]


def test_sin_proactivo_todo_va_al_chat(qapp):
    _rt, b, chat, _voz, _srv, _m = _montaje(qapp)
    b.enviar("no me molestes una hora")
    assert chat.enviados == ["no me molestes una hora"]


def test_recordatorios_pasan_por_el_filtro_de_tacto(qapp, monkeypatch):
    from jarvis_local.tools import notify, reminders
    rt, _b, _chat, voz, srv, mensajes = _montaje(qapp)
    monkeypatch.setattr(reminders, "_notify_hook", None)
    notificaciones = []
    monkeypatch.setattr(notify, "send_notification",
                        lambda m, **_k: notificaciones.append(m))
    rt.instalar_proactivo(srv)
    reminders._notify_hook("Sacar la comida")  # noqa: SLF001
    assert mensajes == [("aviso", "Sacar la comida")] and voz.hablado == ["Sacar la comida"]
    srv.activar_no_molestar(10)
    reminders._notify_hook("Otro")  # noqa: SLF001
    assert voz.hablado == ["Sacar la comida"]              # sin voz...
    assert mensajes[-1] == ("aviso", "Otro") and notificaciones == ["Otro"]   # ...pero visible
