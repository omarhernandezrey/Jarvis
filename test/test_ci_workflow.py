"""El CI debe poder nombrar el test que tumba el proceso (segfault, exit 139).

Sin `-X faulthandler` y sin reemitir la pila como anotación, un crash del CI solo
decía «exit code 139» (los logs del job dan 403): así se perdió el rastro del
flaky de 3.12/3.13. Esto blinda que el diagnóstico siga ahí.
"""
from __future__ import annotations

from pathlib import Path

WORKFLOW = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "tests.yml"


def test_pytest_corre_con_faulthandler():
    assert "python -X faulthandler -m pytest test" in WORKFLOW.read_text(encoding="utf-8")


def test_ramas_fix_lanzan_el_ci():
    """Sin esto, una rama `fix/...` se subía y el CI no corría: no había con qué mergear."""
    texto = WORKFLOW.read_text(encoding="utf-8")
    assert '"fix/**"' in texto


def test_ramas_refactor_lanzan_el_ci():
    """Una rama `refactor/...` también necesita CI verde para poder mergearse."""
    texto = WORKFLOW.read_text(encoding="utf-8")
    assert 'branches: [main, "feature/**", "fix/**", "refactor/**"]' in texto


def test_reemite_ultimo_test_y_pila_del_crash():
    texto = WORKFLOW.read_text(encoding="utf-8")
    assert "::error::ULTIMO|" in texto
    assert '"^Current thread"' in texto and "::error::PILA|" in texto
