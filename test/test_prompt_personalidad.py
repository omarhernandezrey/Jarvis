"""El prompt de sistema conserva las reglas clave de personalidad (Fase 10)."""
from pathlib import Path

PROMPT = (Path(__file__).resolve().parents[1] / "jarvis_local" / "prompts" / "system.txt").read_text(encoding="utf-8")


def test_reglas_clave_presentes():
    for regla in ("señor", "NUNCA inventes", "no lo sé", "Humor seco", "confirmación", "OBEDIENCIA ESTRICTA", "ortografía española correcta"):
        assert regla in PROMPT, regla


def test_sin_emojis_ni_exclamaciones_pedidas():
    assert "emojis" in PROMPT
