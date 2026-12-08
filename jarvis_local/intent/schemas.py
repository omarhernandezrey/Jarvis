"""
JARVIS Local - Esquemas de intencion (Fase 4)
Tipos de datos para resultados del parser de intenciones.
"""
from dataclasses import dataclass, field


@dataclass
class IntentResult:
    kind: str  # "chat" | "tool_read" | "tool_execute" | "tool_plan" | "ambiguous" | "unsupported"
    tool: str | None = None
    arguments: dict = field(default_factory=dict)
    clarification: str | None = None
    reason: str | None = None
    # Solo para kind="ambiguous". True = la aclaración es definitiva aunque
    # Claude esté disponible: protege algo (ruta fuera de las carpetas
    # permitidas, borrar sin objeto) o declara un límite real de capacidad.
    # False = la regla no resolvió la frase: es una PISTA y la petición sigue
    # a Claude, que la interpreta con contexto (PLAN_CEREBRO D1).
    definitiva: bool = False

    @property
    def terminal(self) -> bool:
        """La respuesta del parser no debe bajar a Claude."""
        return self.kind != "ambiguous" or self.definitiva
