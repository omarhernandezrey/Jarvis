"""Fase 5: proactivo con tacto. Reloj falso, fuentes inyectadas, sin red ni hardware."""
from datetime import UTC, datetime, timedelta

import pytest

from jarvis_local import proactivo as p

TZ = UTC
T0 = datetime(2026, 12, 4, 10, 0, tzinfo=TZ)
SHA = "a" * 40


class Reloj:
    def __init__(self, t=T0):
        self.t = t

    def __call__(self):
        return self.t

    def avanza(self, **kw):
        self.t += timedelta(**kw)


def servicio(reglas, reloj=None, ocupado=lambda: None, **cfg):
    dichos, vistos = [], []
    s = p.ServicioProactivo(hablar=dichos.append, visual=vistos.append,
                            config=p.cargar_config(cfg), reloj=reloj or Reloj(),
                            ocupado=ocupado, reglas=reglas)
    return s, dichos, vistos


def _reuniones(eventos):
    return p.ReglaReuniones(10, 0, eventos=lambda _a, _h: eventos())


# ── reuniones ──
def test_reunion_avisa_dentro_de_10_min_y_una_sola_vez():
    reloj = Reloj()
    ev = [("e1", "Daily", T0 + timedelta(minutes=12))]
    s, dichos, _ = servicio([_reuniones(lambda: ev)], reloj)
    s.tick()
    assert dichos == []                       # faltan 12 min
    reloj.avanza(minutes=3)
    s.tick()
    assert len(dichos) == 1 and "Daily" in dichos[0] and "9 min" in dichos[0]
    reloj.avanza(minutes=1)
    s.tick()
    assert len(dichos) == 1                   # sin repetir


def test_reunion_ya_empezada_no_avisa():
    s, dichos, _ = servicio([_reuniones(lambda: [("e", "X", T0 - timedelta(minutes=1))])])
    s.tick()
    assert dichos == []


def test_calendario_sin_configurar_desactiva_la_regla_con_mensaje_accionable():
    def roto(_a, _h):
        raise p.ReglaDesactivada("Calendar no configurado: sigue estos pasos")
    s, dichos, _ = servicio([p.ReglaReuniones(10, 0, eventos=roto)])
    s.tick()
    s.tick()
    assert "Calendar no configurado" in s.desactivadas["reuniones"] and dichos == []


def test_error_transitorio_no_desactiva_la_regla():
    llamadas = []

    def falla(_a, _h):
        llamadas.append(1)
        raise OSError("sin red")
    s, _, _ = servicio([p.ReglaReuniones(10, 0, eventos=falla)])
    s.tick()
    s.tick()
    assert len(llamadas) == 2 and not s.desactivadas


def test_sondeo_respeta_el_intervalo_de_la_regla():
    reloj = Reloj()
    llamadas = []
    regla = p.ReglaReuniones(10, 60, eventos=lambda _a, _h: llamadas.append(1) or [])
    s, _, _ = servicio([regla], reloj)
    s.tick()
    reloj.avanza(seconds=30)
    s.tick()
    assert len(llamadas) == 1
    reloj.avanza(seconds=31)
    s.tick()
    assert len(llamadas) == 2


# ── pausa ──
def test_pausa_tras_3h_de_uso_continuo():
    reloj = Reloj()
    regla = p.ReglaPausa(3, 5, 0, inactividad=lambda: 0.0)
    s, dichos, _ = servicio([regla], reloj)
    s.tick()
    reloj.avanza(hours=2, minutes=59)
    s.tick()
    assert dichos == []
    reloj.avanza(minutes=1)
    s.tick()
    assert len(dichos) == 1 and "3 horas" in dichos[0]
    reloj.avanza(hours=1)
    s.tick()
    assert len(dichos) == 1                   # la siguiente, 3 h después


def test_pausa_se_reinicia_si_el_usuario_se_levanta():
    reloj = Reloj()
    idle = {"s": 0.0}
    s, dichos, _ = servicio([p.ReglaPausa(3, 5, 0, inactividad=lambda: idle["s"])], reloj)
    s.tick()
    reloj.avanza(hours=2)
    idle["s"] = 600.0                          # 10 min sin tocar nada
    s.tick()
    idle["s"] = 0.0
    reloj.avanza(minutes=1)
    s.tick()                                   # vuelve: cuenta de nuevo desde cero
    reloj.avanza(hours=2, minutes=30)
    s.tick()
    assert dichos == []


def test_pausa_sin_herramienta_de_idle_se_desactiva(monkeypatch):
    monkeypatch.setattr(p.shutil, "which", lambda _n: None)
    s, dichos, _ = servicio([p.ReglaPausa(3, 5, 0)])
    s.tick()
    assert "xprintidle" in s.desactivadas["pausa"] and dichos == []


def test_idle_por_xprintidle_y_por_gdbus(monkeypatch):
    monkeypatch.setattr(p.shutil, "which", lambda n: "/usr/bin/" + n)
    monkeypatch.setattr(p, "_correr",
                        lambda cmd, timeout=5.0: "120000\n" if cmd[0] == "xprintidle" else None)
    assert p.inactividad_segundos() == 120.0
    monkeypatch.setattr(p, "_correr",
                        lambda cmd, timeout=5.0: "(uint64 45000,)\n" if cmd[0] == "gdbus" else None)
    assert p.inactividad_segundos() == 45.0


# ── CI ──
def _ci(push, estado, ventana=30):
    return p.ReglaCI("o/r", 0, ventana, push_reciente=push, estado=estado)


def test_ci_falla_avisa_una_vez():
    reloj = Reloj()
    llamadas = []

    def estado(_repo, sha):
        llamadas.append(sha)
        return "fallo", "Tests (Linux, 3.13)"
    s, dichos, _ = servicio([_ci(lambda _a: (SHA, reloj() - timedelta(minutes=2)), estado)], reloj)
    s.tick()
    reloj.avanza(minutes=5)
    s.tick()
    assert len(dichos) == 1 and "aaaaaaa" in dichos[0] and "3.13" in dichos[0]
    assert len(llamadas) == 1                  # resuelto: no se vuelve a sondear


def test_ci_sin_push_reciente_no_toca_la_red():
    reloj = Reloj()

    def estado(*_a):
        raise AssertionError("no debe consultar")
    s, dichos, _ = servicio([_ci(lambda _a: None, estado)], reloj)
    s.tick()
    s2, _, _ = servicio([_ci(lambda _a: (SHA, reloj() - timedelta(hours=2)), estado)], reloj)
    s2.tick()
    assert dichos == []


def test_ci_pendiente_sigue_sondeando_y_exito_calla():
    reloj = Reloj()
    seq = iter([("pendiente", ""), ("exito", "")])
    llamadas = []

    def estado(*_a):
        llamadas.append(1)
        return next(seq)
    s, dichos, _ = servicio([_ci(lambda _a: (SHA, reloj()), estado)], reloj)
    for _ in range(4):
        s.tick()
        reloj.avanza(minutes=5)
    assert dichos == [] and len(llamadas) == 2   # tras el éxito no se vuelve a consultar


def test_clasificar_check_runs():
    c = p.clasificar_check_runs
    assert c({"check_runs": []})[0] == "sin_checks"
    assert c({"check_runs": [{"status": "in_progress"}]})[0] == "pendiente"
    assert c({"check_runs": [{"status": "completed", "conclusion": "success"}]})[0] == "exito"
    assert c({"check_runs": [{"name": "T", "status": "completed",
                              "conclusion": "failure"}]}) == ("fallo", "T")


def test_estado_ci_rechaza_repo_o_sha_raros():
    with pytest.raises(ValueError, match="inválidos"):
        p.estado_ci_github("../x", SHA)
    with pytest.raises(ValueError, match="inválidos"):
        p.estado_ci_github("o/r", "nope")


# ── recordatorios ──
def test_recordatorio_se_habla():
    s, dichos, vistos = servicio([])
    s.recordatorio("Sacar la comida")
    assert dichos == ["Sacar la comida"] and vistos == []


# ── no molestar ──
@pytest.mark.parametrize("texto,esperado", [
    ("no me molestes una hora", p.ComandoNoMolestar(True, 60)),
    ("Jarvis, no me molestes 2 horas", p.ComandoNoMolestar(True, 120)),
    ("no me molestes 30 minutos", p.ComandoNoMolestar(True, 30)),
    ("no me molestes media hora", p.ComandoNoMolestar(True, 30)),
    ("modo no molestar", p.ComandoNoMolestar(True, None)),
    ("ya puedes molestarme", p.ComandoNoMolestar(False)),
    ("desactiva el modo no molestar", p.ComandoNoMolestar(False)),
])
def test_interpretar_no_molestar(texto, esperado):
    assert p.interpretar_no_molestar(texto) == esperado


@pytest.mark.parametrize("texto", ["abre firefox", "", "¿por qué no me molestes tanto?",
                                   "dime si el ruido va a molestar a los vecinos"])
def test_frases_normales_no_activan_no_molestar(texto):
    assert p.interpretar_no_molestar(texto) is None


def test_no_molestar_por_voz_difiere_avisos_y_expira():
    reloj = Reloj()
    ev = [("e1", "Daily", T0 + timedelta(minutes=50))]
    s, dichos, _ = servicio([_reuniones(lambda: ev)], reloj)
    assert "11:00" in s.manejar_texto("no me molestes una hora")
    reloj.avanza(minutes=45)                   # reunión en 5 min, aún en no molestar
    s.tick()
    assert dichos == []
    reloj.avanza(minutes=15)                   # termina; la reunión ya empezó
    s.tick()
    assert dichos == [] and not s.no_molestar_activo()


def test_no_molestar_difiere_y_avisa_al_terminar_si_sigue_vigente():
    reloj = Reloj()
    ev = [("e1", "Daily", T0 + timedelta(minutes=40))]
    s, dichos, _ = servicio([_reuniones(lambda: ev)], reloj)
    s.manejar_texto("no me molestes 35 minutos")
    reloj.avanza(minutes=31)
    s.tick()
    assert dichos == []                        # 9 min para la reunión, en no molestar
    reloj.avanza(minutes=5)
    s.tick()                                   # terminó; la reunión empieza en 4 min
    assert len(dichos) == 1


def test_no_molestar_off_por_voz():
    s, _, _ = servicio([])
    s.manejar_texto("no me molestes")
    assert s.no_molestar_activo()
    s.manejar_texto("ya puedes molestarme")
    assert not s.no_molestar_activo()
    assert s.manejar_texto("abre firefox") is None


def test_recordatorio_en_no_molestar_sale_visual_no_se_pierde():
    s, dichos, vistos = servicio([])
    s.activar_no_molestar(30)
    s.recordatorio("Llamar a mamá")
    assert dichos == [] and vistos == ["Llamar a mamá"]


def test_horario_no_molestar_cruza_medianoche():
    reloj = Reloj(datetime(2026, 12, 4, 23, 30, tzinfo=TZ))
    s, _, _ = servicio([], reloj, horario_no_molestar={"activo": True, "desde": "22:00",
                                                        "hasta": "07:00"})
    assert s.no_molestar_activo()
    reloj.t = datetime(2026, 12, 5, 6, 59, tzinfo=TZ)
    assert s.no_molestar_activo()
    reloj.t = datetime(2026, 12, 5, 7, 0, tzinfo=TZ)
    assert not s.no_molestar_activo()
    reloj.t = datetime(2026, 12, 5, 15, 0, tzinfo=TZ)
    assert not s.no_molestar_activo()


def test_horario_mismo_dia():
    reloj = Reloj(datetime(2026, 12, 4, 13, 0, tzinfo=TZ))
    s, _, _ = servicio([], reloj, horario_no_molestar={"activo": True, "desde": "12:00",
                                                        "hasta": "14:00"})
    assert s.no_molestar_activo()
    reloj.t = datetime(2026, 12, 4, 14, 0, tzinfo=TZ)
    assert not s.no_molestar_activo()


def test_horario_apagado_por_defecto():
    s, _, _ = servicio([])
    assert not s.no_molestar_activo()


# ── límite por hora ──
def test_limite_por_hora_difiere_los_que_sobran():
    reloj = Reloj()
    ev = [(f"e{i}", f"R{i}", T0 + timedelta(minutes=5 + i)) for i in range(4)]
    s, dichos, _ = servicio([_reuniones(lambda: ev)], reloj, max_avisos_por_hora=2)
    s.tick()
    assert len(dichos) == 2                    # 2 de 4: tope por hora
    reloj.avanza(minutes=1)
    s.tick()
    assert len(dichos) == 2


def test_limite_se_libera_cuando_el_aviso_viejo_sale_de_la_hora():
    reloj = Reloj()
    ev = [("a", "A", T0 + timedelta(minutes=5)), ("b", "B", T0 + timedelta(minutes=9))]
    s, dichos, _ = servicio([_reuniones(lambda: ev)], reloj, max_avisos_por_hora=1)
    s._emitidos.append(T0 - timedelta(minutes=59, seconds=30))   # noqa: SLF001
    s.tick()
    assert dichos == []
    reloj.avanza(seconds=40)                   # el aviso viejo sale de la hora
    s.tick()
    assert len(dichos) == 1


def test_recordatorio_sobre_el_limite_sale_visual():
    s, dichos, vistos = servicio([], max_avisos_por_hora=1)
    s.recordatorio("uno")
    s.recordatorio("dos")
    assert dichos == ["uno"] and vistos == ["dos"]


# ── llamada / pantalla completa ──
def test_en_llamada_solo_visual():
    reloj = Reloj()
    ev = [("e", "Daily", T0 + timedelta(minutes=5))]
    s, dichos, vistos = servicio([_reuniones(lambda: ev)], reloj, ocupado=lambda: "llamada")
    s.tick()
    assert dichos == [] and len(vistos) == 1


def test_detectar_ocupado_pantalla_completa(monkeypatch):
    monkeypatch.setattr(p.shutil, "which", lambda n: "/usr/bin/xprop" if n == "xprop" else None)

    def corre(cmd, timeout=5.0):
        if "-root" in cmd:
            return "_NET_ACTIVE_WINDOW(WINDOW): window id # 0x3a00007\n"
        return "_NET_WM_STATE(ATOM) = _NET_WM_STATE_FULLSCREEN\n"
    monkeypatch.setattr(p, "_correr", corre)
    assert p.detectar_ocupado() == "pantalla completa"
    monkeypatch.setattr(p, "_correr", lambda c, timeout=5.0: "_NET_WM_STATE(ATOM) = \n"
                        if "-id" in c else "window id # 0x3a00007\n")
    assert p.detectar_ocupado() is None


def test_detectar_ocupado_llamada(monkeypatch):
    monkeypatch.setattr(p.shutil, "which", lambda n: "/usr/bin/pactl" if n == "pactl" else None)
    monkeypatch.setattr(p, "_correr",
                        lambda c, timeout=5.0: '\t\tapplication.process.binary = "zoom"\n')
    assert p.detectar_ocupado() == "llamada"


# ── config y robustez ──
def test_config_invalida_vuelve_a_valores_seguros():
    c = p.cargar_config({"max_avisos_por_hora": "mucho", "ci": {"repo": "../malo"},
                         "pausa": {"horas_uso": 5}, "nope": 1})
    assert c["max_avisos_por_hora"] == 4 and c["ci"]["repo"] == "omarhernandezrey/Jarvis"
    assert c["pausa"]["horas_uso"] == 5 and "nope" not in c
    assert p.DEFECTOS["ci"]["repo"] == "omarhernandezrey/Jarvis"   # sin mutar los defectos
    assert p.cargar_config(None)["enabled"] is True


def test_un_aviso_que_falla_al_emitirse_no_se_pierde():
    reloj = Reloj()
    ev = [("e", "Daily", T0 + timedelta(minutes=5))]
    intentos = []

    def mal(_t):
        intentos.append(1)
        if len(intentos) == 1:
            raise RuntimeError("tts roto")
    s = p.ServicioProactivo(hablar=mal, visual=mal, config=p.cargar_config(None), reloj=reloj,
                            ocupado=lambda: None, reglas=[_reuniones(lambda: ev)])
    s.tick()
    s.tick()
    assert len(intentos) == 2


def test_hilo_corre_ticks_y_se_detiene():
    veces = []
    s = p.ServicioProactivo(hablar=print, visual=print, config=p.cargar_config(None),
                            reglas=[], esperar=lambda _s: len(veces) >= 2 or veces.append(1))
    s.tick = lambda: veces.append(0) or []      # type: ignore[method-assign]
    s.iniciar()
    s._hilo.join(2)                             # noqa: SLF001
    assert not s._hilo.is_alive() and len(veces) >= 2   # noqa: SLF001
