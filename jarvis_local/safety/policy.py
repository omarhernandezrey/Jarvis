"""
JARVIS Local - Politicas de Seguridad (Fase 2)
ActionPlan, modo simulacion, confirmacion de acciones.
"""
import enum
import threading
from dataclasses import dataclass, field
from datetime import datetime

from jarvis_local.config import get_config
from jarvis_local.safety.logger import logger
from jarvis_local.safety.secrets import redact_secrets


class RiskLevel(enum.Enum):
    NONE = 0
    READ = 1
    CREATE = 2
    EXECUTE = 3
    DELETE = 4
    CRITICAL = 5


class ActionStatus(enum.Enum):
    PLANNED = "planned"
    CONFIRMED = "confirmed"
    EXECUTED = "executed"
    REJECTED = "rejected"
    BLOCKED = "blocked"
    ERROR = "error"


@dataclass
class ActionPlan:
    action: str
    params: dict = field(default_factory=dict)
    paths_affected: list[str] = field(default_factory=list)
    risk: RiskLevel = RiskLevel.NONE
    reason: str = ""
    simulation_result: str = ""
    status: ActionStatus = ActionStatus.PLANNED
    result: str = ""
    error: str = ""
    timestamp: str = field(default_factory=lambda: datetime.now().isoformat())

    def to_dict(self) -> dict:
        return {
            "action": self.action,
            "params": self.params,
            "paths_affected": self.paths_affected,
            "risk": self.risk.name,
            "reason": self.reason,
            "simulation_result": self.simulation_result,
            "status": self.status.value,
            "result": self.result,
            "error": self.error,
            "timestamp": self.timestamp,
        }

    def __str__(self) -> str:
        lines = [f"ACCION: {self.action}"]
        if self.params:
            lines.append(f"  Parametros: {self.params}")
        if self.paths_affected:
            lines.append(f"  Rutas: {', '.join(self.paths_affected)}")
        lines.append(f"  Riesgo: {self.risk.name}")
        lines.append(f"  Estado: {self.status.value}")
        if self.simulation_result:
            lines.append(f"  Simulacion: {self.simulation_result}")
        if self.reason:
            lines.append(f"  Motivo: {self.reason}")
        if self.result:
            lines.append(f"  Resultado: {self.result}")
        if self.error:
            lines.append(f"  Error: {self.error}")
        return "\n".join(lines)


class SafetyPolicy:
    def __init__(self):
        cfg = get_config()
        safety_cfg = cfg.get("safety", {})
        self.simulation_mode = safety_cfg.get("simulation_mode", False)
        self._pending: ActionPlan | None = None
        self._lock = threading.Lock()

    @property
    def pending_plan(self) -> ActionPlan | None:
        """El plan de escritura en espera de /confirmar (o None).

        Bug real encontrado en revisión: ~12 módulos de tools escriben
        `policy.pending_plan = plan` directamente al crear un plan, sin
        el lock que confirm()/auto_confirm()/reject() sí usan -- una
        escritura concurrente con una de esas lecturas-y-limpia podía
        perder la actualización. La propiedad adquiere el lock de forma
        transparente en cada lectura/escritura externa, así que ningún
        caller necesita cambiar (siguen haciendo `policy.pending_plan =
        plan` exactamente igual) pero queda protegido de verdad.
        """
        with self._lock:
            return self._pending

    @pending_plan.setter
    def pending_plan(self, plan: ActionPlan | None) -> None:
        with self._lock:
            self._pending = plan

    def is_simulation_mode(self) -> bool:
        return self.simulation_mode

    def set_simulation_mode(self, enabled: bool):
        self.simulation_mode = enabled

    def simulate(self, plan: ActionPlan) -> ActionPlan:
        """Ejecuta el plan en modo simulacion: analiza, no ejecuta."""
        plan.simulation_result = self._build_simulation_message(plan)
        plan.status = ActionStatus.PLANNED
        self._log_plan(plan)
        return plan

    def confirm(self) -> ActionPlan | None:
        """Confirma el plan pendiente. Cualquier riesgo se ejecuta tras /confirmar
        del usuario (ya pasó por el flujo de confirmación del bucle agéntico)."""
        with self._lock:
            if not self._pending:
                return None
            self._pending.status = ActionStatus.CONFIRMED
            self._log_plan(self._pending, "CONFIRMADO")
            plan = self._pending
            self._pending = None
            return plan

    def auto_confirm(self) -> ActionPlan | None:
        """Auto-confirma para modo voz: confirma operaciones de riesgo bajo
        sin intervencion del usuario. DELETE y CRITICAL siguen bloqueados."""
        with self._lock:
            if not self._pending:
                return None
            if self._pending.risk.value >= RiskLevel.DELETE.value:
                self._pending.status = ActionStatus.BLOCKED
                self._pending.result = (
                    "OPERACIÓN BLOQUEADA: Borrado requiere confirmación manual. "
                    "Usa /confirmar en la consola."
                )
                logger.log_action(
                    instruction=self._pending.action,
                    result=self._pending.result,
                    error="Auto-confirm bloqueada para DELETE",
                )
                plan = self._pending
                self._pending = None
                return plan
            self._pending.status = ActionStatus.CONFIRMED
            self._log_plan(self._pending, "AUTO-CONFIRMADO")
            plan = self._pending
            self._pending = None
            return plan

    def reject(self) -> ActionPlan | None:
        """Rechaza el plan pendiente."""
        with self._lock:
            if not self._pending:
                return None
            self._pending.status = ActionStatus.REJECTED
            self._log_plan(self._pending, "RECHAZADO")
            plan = self._pending
            self._pending = None
            return plan

    def execute_plan(self, plan: ActionPlan, executor_fn) -> ActionPlan:
        """Ejecuta un plan usando la funcion proporcionada.
        Si no esta confirmado y no es DELETE, auto-confirma."""
        if plan.status == ActionStatus.PLANNED:
            if plan.risk.value < RiskLevel.DELETE.value:
                plan.status = ActionStatus.CONFIRMED
                self._log_plan(plan, "AUTO-CONFIRMADO-EXECUTE")
            else:
                plan.status = ActionStatus.BLOCKED
                plan.result = "El plan de borrado requiere confirmación manual."
                return plan
        try:
            plan.result, _ = redact_secrets(str(executor_fn(plan)))
            plan.status = ActionStatus.EXECUTED
        except Exception as e:
            plan.status = ActionStatus.ERROR
            redacted, _ = redact_secrets(str(e))
            plan.error = redacted
        self._log_plan(plan)
        return plan

    def block(self, reason: str) -> ActionPlan:
        """Crea un plan bloqueado por razones de seguridad."""
        redacted_reason, _ = redact_secrets(reason)
        plan = ActionPlan(
            action="blocked",
            risk=RiskLevel.CRITICAL,
            reason=redacted_reason,
            status=ActionStatus.BLOCKED,
            simulation_result=f"BLOQUEADO: {redacted_reason}",
            # Sin esto, los llamadores que hacen `plan.result or "Operacion
            # completada."` (agent/registry.py, jarvis.py) reportaban una
            # accion bloqueada como si hubiera tenido exito.
            result=f"Bloqueado por seguridad: {redacted_reason}",
        )
        self._log_plan(plan)
        return plan

    def fallo(self, reason: str) -> ActionPlan:
        """Plan fallido que NO es de seguridad (app o carpeta que no existe, falta
        configuración...). Estado ERROR: cuenta como fallo en el agente, en la
        actividad (`ok_de_plan`) y en la UI, pero sin el «Bloqueado por
        seguridad» de `block`, que era falso para estos casos."""
        redacted_reason, _ = redact_secrets(reason)
        plan = ActionPlan(
            action="error",
            risk=RiskLevel.NONE,
            reason=redacted_reason,
            status=ActionStatus.ERROR,
            result=redacted_reason,
            error=redacted_reason,
        )
        self._log_plan(plan)
        return plan

    def _build_simulation_message(self, plan: ActionPlan) -> str:
        parts = [f"[SIMULACIÓN] Se ejecutaria: {plan.action}"]
        if plan.params:
            for key, value in plan.params.items():
                parts.append(f"  {key}: {value}")
        if plan.paths_affected:
            parts.append(f"  Rutas afectadas: {', '.join(plan.paths_affected)}")
        parts.append(f"  Nivel de riesgo: {plan.risk.name}")
        parts.append("Estado: PENDIENTE DE CONFIRMACIÓN. Usa /confirmar o /cancelar")
        return "\n".join(parts)

    def _log_plan(self, plan: ActionPlan, extra: str = ""):
        result = plan.simulation_result or plan.result or ""
        if extra:
            result = f"[{extra}] {result}"
        # El resultado de una herramienta (salida de comandos, contenido de
        # archivos, mensajes de error de APIs externas) puede contener
        # secretos que el usuario nunca escribio -- se redactan aqui porque
        # este es el unico punto por el que pasan todos los logs de acciones.
        result, _ = redact_secrets(result)
        error, _ = redact_secrets(plan.error or "")
        logger.log_action(
            instruction=plan.action,
            result=result,
            error=error,
        )


policy = SafetyPolicy()
