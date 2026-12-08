"""
Tests de herramientas de apps - Fase 2
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jarvis_local.safety.policy import ActionStatus
from jarvis_local.tools.apps import (
    _OPENED,
    ALLOWED_APP_NAMES,
    _register_opened,
    close_all_apps,
    close_app,
    list_apps,
    open_app,
)


def test_list_apps():
    plan = list_apps()
    assert plan.action == "listar_apps"
    assert plan.status == ActionStatus.EXECUTED
    assert "chrome" in plan.result.lower() or "Chrome" in plan.result


def test_open_allowed_app_simulated():
    for app in ALLOWED_APP_NAMES:
        plan = open_app(app)
        # «no instalada» ya no es BLOCKED («Bloqueado por seguridad» era falso):
        # es un fallo ERROR con su mensaje real.
        if plan.action == "error":
            assert plan.status == ActionStatus.ERROR
            assert "no esta instalada" in plan.result.lower() or \
                   "no se encontr" in plan.result.lower()
            assert "seguridad" not in plan.result.lower()
        else:
            assert plan.status in (ActionStatus.EXECUTED, ActionStatus.ERROR)
            assert plan.action == "abrir_app"


def test_open_blocked_app():
    # Nombre que no existe ni en whitelist ni en apps instaladas
    plan = open_app("zzz_app_inexistente_9x")
    # No es un bloqueo de seguridad sino un fallo: ERROR, sin «por seguridad».
    assert plan.status == ActionStatus.ERROR
    assert "seguridad" not in plan.result.lower()


def test_close_app_not_running():
    plan = close_app("zzz_app_inexistente_9x")
    assert plan.status == ActionStatus.EXECUTED
    assert plan.params.get("closed_count", 0) == 0
    assert "no parece estar abierto" in plan.result.lower()


def test_close_app_explorador_bloqueado():
    plan = close_app("explorador")
    assert plan.status == ActionStatus.BLOCKED
    assert "explorador" in plan.result.lower()


def test_close_app_sin_nombre():
    plan = close_app("")
    assert plan.status == ActionStatus.ERROR     # falta el dato; no es seguridad


def test_terminate_procs_reports_survivors_not_just_attempts(monkeypatch):
    """Bug real encontrado en revisión: `_terminate_procs` devolvía solo
    `len(unicos)` -- procesos TOCADOS, no procesos que de verdad murieron
    -- y `p.kill()` está envuelto en `contextlib.suppress(psutil.Error)`:
    si salta AccessDenied (proceso de otro usuario/root), se traga en
    silencio y `close_app` reportaba "cerrado correctamente" con el
    proceso vivo todavía. Prueba `_terminate_procs` en aislado, sin pasar
    por psutil real."""
    import psutil

    from jarvis_local.tools.apps import _terminate_procs

    class _FakeProc:
        def __init__(self, pid):
            self.pid = pid

        def terminate(self):
            pass

        def kill(self):
            raise psutil.AccessDenied(pid=self.pid)

        def children(self, recursive=True):
            return []

    proc = _FakeProc(999999)

    def fake_wait_procs(procs, timeout=None):
        # nadie muere solo, en ninguna de las dos rondas (terminate, kill)
        return [], list(procs)

    monkeypatch.setattr(psutil, "wait_procs", fake_wait_procs)

    intentados, siguen_vivos = _terminate_procs([proc])
    assert intentados == 1
    assert siguen_vivos == 1, "el proceso 'murió' en el conteo aunque kill() falló"


def test_close_app_no_reclama_exito_si_el_proceso_sigue_vivo(monkeypatch):
    """Mismo bug, de punta a punta: `close_app` no debe decir "cerrado
    correctamente" cuando `_terminate_procs` reporta un superviviente."""
    import jarvis_local.tools.apps as apps_mod

    class _FakeProc:
        pid = 999999
        info = {"name": "app_fantasma"}

    monkeypatch.setattr(apps_mod, "_find_target_procs",
                        lambda candidates, procnames, pids: ([_FakeProc()], []))
    monkeypatch.setattr(apps_mod, "_terminate_procs", lambda procs: (1, 1))

    plan = close_app("app_que_no_muere")

    assert plan.status == ActionStatus.ERROR
    assert "cerrado correctamente" not in plan.result.lower()


def test_close_all_apps_sin_nada_abierto():
    guardado = dict(_OPENED)
    _OPENED.clear()
    try:
        plan = close_all_apps()
        assert plan.status == ActionStatus.EXECUTED
        assert "no he abierto" in plan.result.lower()
    finally:
        _OPENED.update(guardado)


def test_close_all_apps_con_registro():
    guardado = dict(_OPENED)
    _OPENED.clear()
    try:
        # app registrada pero cuyo proceso no existe: debe reportarla como
        # ya cerrada, sin tocar ningun proceso real
        _register_opened("zzz_fantasma_9x", "Zzz Fantasma")
        plan = close_all_apps()
        assert plan.status == ActionStatus.EXECUTED
        assert "zzz fantasma" in plan.result.lower()
        assert not _OPENED  # el registro queda limpio
    finally:
        _OPENED.clear()
        _OPENED.update(guardado)


def test_registro_de_aperturas():
    guardado = dict(_OPENED)
    _OPENED.clear()
    try:
        _register_opened("word", "Word", pid=99999, procnames=["WINWORD.EXE"])
        _register_opened("word", "Word", pid=99998)
        entry = _OPENED["word"]
        assert entry["pids"] == {99999, 99998}
        assert entry["procnames"] == ["WINWORD.EXE"]
    finally:
        _OPENED.clear()
        _OPENED.update(guardado)


if __name__ == "__main__":
    test_list_apps()
    test_open_allowed_app_simulated()
    test_open_blocked_app()
    test_close_app_not_running()
    test_close_app_explorador_bloqueado()
    test_close_app_sin_nombre()
    test_close_all_apps_sin_nada_abierto()
    test_close_all_apps_con_registro()
    test_registro_de_aperturas()
    print("OK: Todos los tests de apps pasaron.")


# ── H2: no abrir un duplicado si la app ya está corriendo ─────────────────────
def test_h2_no_duplica_app_de_whitelist_ya_abierta():
    from unittest.mock import MagicMock, patch

    from jarvis_local.tools import apps as A

    with patch.object(A, "_running_procnames", return_value={"google-chrome", "chrome"}), \
         patch.object(A, "get_app_path", return_value="/usr/bin/google-chrome"), \
         patch.object(A, "_try_focus", return_value=False), \
         patch("subprocess.Popen") as popen:
        plan = A.open_app("chrome")

    assert plan.status == ActionStatus.EXECUTED
    assert "ya esta abierta" in plan.result.lower() or "al frente" in plan.result.lower()
    popen.assert_not_called()


def test_h2_no_duplica_app_instalada_ya_abierta():
    from unittest.mock import patch

    from jarvis_local.tools import apps as A

    match = {"name": "Visual Studio Code", "appid": "code.desktop", "norm": "visual studio code"}
    # get_app_path se mockea para que el test no dependa de que VS Code esté
    # instalado en la máquina que corre la suite (en CI no lo está: sin este
    # mock, open_app bloquea con "no esta instalada" antes de llegar a la
    # lógica de no-duplicar, que es lo que este test cubre).
    with patch.object(A, "get_app_path", return_value="/usr/bin/code"), \
         patch.object(A, "_running_procnames", return_value={"code"}), \
         patch.object(A, "_try_focus", return_value=False), \
         patch("jarvis_local.tools.app_index.find_app", return_value=[match]), \
         patch("jarvis_local.tools.app_index.launch_app") as launch:
        plan = A.open_app("vscode")

    assert plan.status == ActionStatus.EXECUTED
    assert "ya esta abierta" in plan.result.lower() or "al frente" in plan.result.lower()
    launch.assert_not_called()


def test_h2_si_no_corre_nada_si_lanza():
    from unittest.mock import MagicMock, patch

    from jarvis_local.tools import apps as A

    # D1: el proceso APARECE al lanzarlo. Antes el mock decía "nada corre
    # nunca", incompatible con la verificación post-acción.
    estado = {"procs": set()}

    def _popen(*_a, **_k):
        estado["procs"] = {"xterm"}
        return MagicMock(pid=99)

    with patch.object(A, "_running_procnames", side_effect=lambda: set(estado["procs"])), \
         patch.object(A, "get_app_path", return_value="/usr/bin/xterm"), \
         patch.object(A, "_window_presente", return_value=None), \
         patch("jarvis_local.tools.verify.grace", lambda *a, **k: None), \
         patch("subprocess.Popen", side_effect=_popen) as popen:
        plan = A.open_app("terminal")

    # proceso vivo pero sin poder confirmar la ventana (Wayland) -> EXECUTED
    # con salvedad, nunca un "hecho" liso
    assert plan.status == ActionStatus.EXECUTED
    assert "abierto correctamente" in plan.result.lower()
    assert "no pude confirmar" in plan.result.lower()
    assert plan.params["verify"]["ok"] is None
    popen.assert_called_once()


def test_h2_lanzar_pero_el_proceso_no_aparece_es_error():
    """D1: si tras lanzar el proceso NUNCA aparece, eso es un fallo real
    (False), no un 'no medible'. JARVIS no dice 'abierto correctamente'."""
    from unittest.mock import MagicMock, patch

    from jarvis_local.tools import apps as A

    with patch.object(A, "_running_procnames", return_value=set()), \
         patch.object(A, "get_app_path", return_value="/usr/bin/xterm"), \
         patch("jarvis_local.tools.verify.grace", lambda *a, **k: None), \
         patch("jarvis_local.tools.verify.wait_until", return_value=False), \
         patch("jarvis_local.tools.app_index.find_app", return_value=[]), \
         patch("subprocess.Popen", return_value=MagicMock(pid=99)):
        plan = A.open_app("terminal")

    assert plan.status == ActionStatus.ERROR
    assert plan.params["verify"]["ok"] is False
    assert "no pude abrir" in plan.result.lower()
    assert "intenté" in plan.result.lower()


def test_h2_proceso_que_arranca_y_muere_es_error():
    """D1: un proceso que aparece y muere a los instantes no ha abierto nada.
    El chequeo por PID lo daría por bueno; VERIFY no."""
    from unittest.mock import MagicMock, patch

    from jarvis_local.tools import apps as A

    llamadas = {"n": 0}

    def _procs():
        # 1ª mirada (foto previa en open_app): nada corría.
        # 2ª (wait_until tras lanzar): el proceso aparece.
        # 3ª+ (tras la gracia): ya no está -> arrancó y murió.
        llamadas["n"] += 1
        return {"xterm"} if llamadas["n"] == 2 else set()

    with patch.object(A, "_running_procnames", side_effect=_procs), \
         patch.object(A, "get_app_path", return_value="/usr/bin/xterm"), \
         patch.object(A, "_window_presente", return_value=None), \
         patch("jarvis_local.tools.verify.grace", lambda *a, **k: None), \
         patch("jarvis_local.tools.app_index.find_app", return_value=[]), \
         patch("subprocess.Popen", return_value=MagicMock(pid=99)):
        plan = A.open_app("terminal")

    assert plan.status == ActionStatus.ERROR
    assert plan.params["verify"]["ok"] is False
    assert "murió enseguida" in plan.result   # consta en lo que se intentó


def test_h2_ya_abierta_verifica_foco_no_proceso():
    """D1: si ya estaba abierta, JARVIS enfoca; lo que se verifica es el FOCO.
    Sin gestión de ventanas en Wayland (FASE F) -> None con salvedad, jamás un
    'la traje al frente' afirmado sin comprobar."""
    from unittest.mock import patch

    from jarvis_local.tools import apps as A

    with patch.object(A, "_running_procnames", return_value={"code"}), \
         patch.object(A, "get_app_path", return_value="/usr/bin/code"), \
         patch.object(A, "_try_focus", return_value=True), \
         patch.object(A, "_session_is_wayland", return_value=True), \
         patch("subprocess.Popen") as popen:
        plan = A.open_app("vscode")

    assert plan.status == ActionStatus.EXECUTED
    assert plan.params["verify"]["ok"] is None
    assert "no pude confirmar" in plan.result.lower()
    assert "foco" in plan.result.lower()
    popen.assert_not_called()


# ── un fallo que no es de seguridad no se presenta como «Bloqueado por seguridad» ──


def test_app_inexistente_es_un_fallo_no_un_bloqueo_de_seguridad():
    plan = open_app("Zorblax Studio")
    assert plan.status == ActionStatus.ERROR
    assert plan.result.startswith("No encontré ninguna aplicación parecida")
    assert "seguridad" not in plan.result.lower()
    from jarvis_local import actividad
    assert actividad.ok_de_plan(plan) is False      # toolFinished ok=False


def test_la_sugerencia_solo_lista_apps_instaladas_en_esta_plataforma():
    from jarvis_local.safety.permissions import apps_abribles_aqui
    plan = open_app("Zorblax Studio")
    instaladas = apps_abribles_aqui()
    sugeridas = plan.result.split("También puedo abrir:")[1].split(", ") \
        if "También puedo abrir:" in plan.result else []
    assert [s.strip() for s in sugeridas] == instaladas


def test_policy_block_sigue_siendo_de_seguridad_y_fallo_no():
    from jarvis_local.safety.policy import policy
    assert policy.block("x").result.startswith("Bloqueado por seguridad")
    f = policy.fallo("no existe")
    assert (f.status, f.result) == (ActionStatus.ERROR, "no existe")


def test_apps_abribles_aqui_en_linux_sin_alias_ni_duplicados(monkeypatch):
    from jarvis_local.safety import permissions as perm
    monkeypatch.setattr(perm, "IS_WINDOWS", False)
    monkeypatch.setattr(perm.shutil, "which",
                        lambda b: f"/usr/bin/{b}" if b in ("xterm", "gedit", "firefox") else None)
    # powershell/wsl/cmd son alias de la terminal en Linux; terminal ya la cubre.
    assert perm.apps_abribles_aqui() == ["terminal", "notepad", "firefox"]
