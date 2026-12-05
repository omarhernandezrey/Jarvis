"""El prompt de sistema conserva las reglas clave de personalidad (Fase 10)."""
from pathlib import Path

PROMPT = (Path(__file__).resolve().parents[1] / "jarvis_local" / "prompts" / "system.txt").read_text(encoding="utf-8")


def test_reglas_clave_presentes():
    for regla in ("senor", "NUNCA inventes", "no lo se", "Humor seco", "confirmacion", "OBEDIENCIA ESTRICTA"):
        assert regla in PROMPT, regla


def test_sin_emojis_ni_exclamaciones_pedidas():
    assert "emojis" in PROMPT
