"""Precondiciones del lanzador de escritorio (jarvis_local/ui/hud/launch_check.py).

El .desktop apunta aquí (via scripts/jarvis_launch.sh) para no abrir NUNCA una
ventana rota: si la máquina ya está en el modo de fallo por memoria de
docs/OPERACION_MEMORIA.md, se avisa por notificación de escritorio y no se
llega a abrir Qt. Claude NO es precondición: sin él el robot abre igual.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jarvis_local.ui.hud import launch_check


def test_todo_bien_no_bloquea(monkeypatch):
    from jarvis_local.agent import memory_guard
    monkeypatch.setattr(memory_guard, "snapshot",
                        lambda: {"disponible": True, "ajustado": False,
                                 "en_swap": False, "degradado": False})
    assert launch_check.check_preconditions() is None


def test_memoria_ajustada_bloquea(monkeypatch):
    from jarvis_local.agent import memory_guard
    monkeypatch.setattr(memory_guard, "snapshot",
                        lambda: {"disponible": True, "ajustado": True,
                                 "en_swap": False, "mem_available_kb": 512_000})
    error = launch_check.check_preconditions()
    assert error is not None
    assert "RAM" in error
    assert "500 MB" in error


def test_memoria_ajustada_y_en_swap_lo_dice(monkeypatch):
    from jarvis_local.agent import memory_guard
    monkeypatch.setattr(memory_guard, "snapshot",
                        lambda: {"disponible": True, "ajustado": True,
                                 "en_swap": True, "mem_available_kb": 300_000})
    error = launch_check.check_preconditions()
    assert "swap" in error.lower()


def test_memoria_no_medible_no_bloquea(monkeypatch):
    """Windows u otro SO sin /proc/meminfo: memory_guard no-op, no bloquea."""
    from jarvis_local.agent import memory_guard
    monkeypatch.setattr(memory_guard, "snapshot", lambda: {"disponible": False})
    assert launch_check.check_preconditions() is None


def test_sin_claude_ni_api_key_no_bloquea_el_arranque(monkeypatch):
    """Sin Claude (sin key, sin red) el lanzador NO aborta."""
    from jarvis_local.agent import memory_guard
    monkeypatch.setattr(memory_guard, "snapshot",
                        lambda: {"disponible": True, "ajustado": False})
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("JARVIS_NO_CLAUDE", "1")
    assert launch_check.check_preconditions() is None


def test_el_lanzador_ya_no_menciona_ollama():
    import inspect
    assert "ollama" not in inspect.getsource(launch_check).lower()


def test_main_no_abre_hud_si_falla_precondicion(monkeypatch):
    """Si check_preconditions() falla, main() no debe ni importar la app Qt."""
    monkeypatch.setattr(launch_check, "check_preconditions", lambda: "algo fallo")
    notificado = {}

    def fake_notify(mensaje, **kw):
        notificado["mensaje"] = mensaje
        from jarvis_local.safety.policy import ActionPlan, ActionStatus, RiskLevel
        plan = ActionPlan(action="x", risk=RiskLevel.EXECUTE, reason="x")
        plan.status = ActionStatus.EXECUTED
        return plan

    monkeypatch.setattr("jarvis_local.tools.notify.send_notification", fake_notify)
    rc = launch_check.main()
    assert rc == 1
    assert notificado["mensaje"] == "algo fallo"


def test_main_abre_el_robot_si_todo_bien(monkeypatch):
    """Si las precondiciones pasan, main() abre el robot flotante (la única cara de Jarvis)."""
    monkeypatch.setattr(launch_check, "check_preconditions", lambda: None)
    llamado = {}

    def fake_robot(argv=None):
        llamado["argv"] = argv
        return 0

    monkeypatch.setattr("jarvis_local.ui.robot.app.main", fake_robot)
    assert launch_check.main() == 0
    assert llamado == {"argv": []}


if __name__ == "__main__":
    print("usa pytest (estas pruebas usan fixtures)")
