/**
 * Descanso (F5): tras N minutos sin interacción el robot se duerme (SLEEPY sin plazo, ver
 * robotMachine) y al despertar enciende propulsores y, si lo despertó el cursor, saluda.
 * Sin three ni DOM; el tiempo entra SOLO por `tick(dt)` (se prueba con node --test).
 *
 * Qué cuenta como interacción (reinicia la cuenta y despierta):
 *  - un estado de Jarvis distinto de `idle` (`actividad('estado')`; el keepalive del mismo estado
 *    idle NO llega aquí: main solo lo reenvía si no es idle, y un `idle` repetido no es actividad);
 *  - clic sobre el robot, apertura del chat, mensajes / emoción / resultado de Python;
 *  - el cursor SOBRE el robot (`pointermove` en el lienzo, que es la ventana pequeña del robot y
 *    cuya forma recorta Python con la máscara). NO cuenta la mirada: el cursor global, la cámara y
 *    «mira esta zona» llegan por el mismo canal `cursor` de Python y no son una persona tocando.
 *  - la propia máquina ocupada (conversación, tablet, chat abierto) mantiene la cuenta en 0.
 *
 * Al despertar el director lanza `Propulsion_Inicio` (cualquier causa). El saludo (`Saludo`, base de
 * 3 s) va DESPUÉS de una pausa y solo si despertó el cursor y el robot sigue en reposo: un clic abre
 * el chat (la secuencia de la tablet es su saludo) y un estado real (escucha, wake word) manda y no
 * se retrasa; si llega mientras saluda, el saludo se corta.
 * `Aterrizaje` no se usa: no se puede comprobar aquí que no saque al robot del encuadre.
 */
import { DURACION_SALUDO_S } from './arranque';
import type { EstadoJarvis } from './estados';
import type { MachineState, RobotEstado, RobotEvent } from './lib/robot/robotMachine';

/** Minutos sin interacción por defecto. */
export const DESCANSO_DEFECTO_MIN = 5;
/** Tope de la configuración (un día). */
export const DESCANSO_MAX_MIN = 1440;
/** Pausa (s) entre `Propulsion_Inicio` y `Saludo`. */
export const PAUSA_SALUDO_S = 0.8;

const SALUDO = 'Saludo';
const REPOSO_BASE = 'Reposo_Flotar';
const REPOSO: ReadonlySet<RobotEstado> = new Set(['IDLE', 'OBSERVING']);
/** Estados en los que el robot está atendiendo algo: nunca se duerme (ni la cuenta avanza). */
const OCUPADOS: ReadonlySet<RobotEstado> = new Set([
  'INITIALIZING', 'LISTENING', 'TRANSCRIBING', 'THINKING', 'WORKING', 'SPEAKING', 'PRESENTING_TABLET', 'INTERACTING',
]);

export type MotivoActividad = 'estado' | 'clic' | 'chat' | 'cursor' | 'python';

/** Minutos válidos (finito, 0..DESCANSO_MAX_MIN; admite decimales) o `null` si el valor no sirve. */
export function minutosValidos(v: unknown): number | null {
  if (typeof v !== 'number' || !Number.isFinite(v) || v < 0) return null;
  return Math.min(v, DESCANSO_MAX_MIN);
}

/** Solo un estado de Jarvis distinto de `idle` es interacción: el `idle` (y su repetición) ni reinicia ni despierta. */
export const cuentaComoActividad = (e: EstadoJarvis): boolean => e !== 'idle';

export interface CtrlDescanso {
  readonly baseActiva: string | null;
  playBase(nombre: string, fundido?: number): void;
}

export interface MaquinaDescanso {
  readonly state: Pick<MachineState, 'estado' | 'dormido' | 'secuencia' | 'chatAbierto' | 'viendo'>;
  dispatch(ev: RobotEvent): void;
  subscribe(fn: (previo: MachineState, actual: MachineState) => void): () => void;
}

export interface Descanso {
  /** Minutos de inactividad (0 = desactivado). Un valor no válido se ignora. */
  configurar(minutos: unknown): void;
  /** Hubo interacción: reinicia la cuenta y despierta si dormía (el estado real lo despierta la máquina). */
  actividad(motivo: MotivoActividad): void;
  /** `dt` s desde el fotograma anterior; `estado` es el último estado de Jarvis recibido. */
  tick(dt: number, estado: EstadoJarvis): void;
  readonly dormido: boolean;
  /** Segundos acumulados sin interacción. */
  readonly inactivo: number;
  /** Umbral en segundos (0 = desactivado). */
  readonly umbral: number;
  readonly saludando: boolean;
  dispose(): void;
}

export function crearDescanso(
  ctrl: CtrlDescanso,
  maquina: MaquinaDescanso,
  minutos: number = DESCANSO_DEFECTO_MIN,
  /** Avisa de cada cambio entre dormido y despierto (Python deja quieto el paseo). */
  alCambiar: (dormido: boolean) => void = () => {},
): Descanso {
  let umbral = (minutosValidos(minutos) ?? DESCANSO_DEFECTO_MIN) * 60;
  let inactivo = 0;
  /** Despertó el cursor: al volver al reposo toca saludar. */
  let saludoPendiente = false;
  let saludo: { espera: number; sonando: boolean; restante: number } | null = null;

  const ocupada = (): boolean => {
    const s = maquina.state;
    return s.secuencia !== null || s.chatAbierto || s.viendo || OCUPADOS.has(s.estado);
  };

  const cortarSaludo = (): void => {
    if (saludo?.sonando && ctrl.baseActiva === SALUDO) ctrl.playBase(REPOSO_BASE);
    saludo = null;
  };

  const desuscribir = maquina.subscribe((previo, actual) => {
    if (previo.dormido !== actual.dormido) alCambiar(actual.dormido);
    if (previo.dormido && !actual.dormido) {
      // Despierta: saluda solo si fue el cursor y el robot quedó en reposo (si no, el estado real manda).
      if (saludoPendiente && REPOSO.has(actual.estado)) saludo = { espera: PAUSA_SALUDO_S, sonando: false, restante: DURACION_SALUDO_S };
      saludoPendiente = false;
    } else if (saludo !== null && !REPOSO.has(actual.estado)) {
      cortarSaludo();
    }
  });

  return {
    configurar(m) {
      const v = minutosValidos(m);
      if (v === null) return;
      umbral = v * 60;
      inactivo = 0;
      // Desactivarlo con el robot dormido lo despierta (sin saludo).
      if (umbral === 0 && maquina.state.dormido) maquina.dispatch({ tipo: 'DESPERTAR' });
    },
    actividad(motivo) {
      inactivo = 0;
      if (motivo === 'estado' || !maquina.state.dormido) return;
      saludoPendiente = motivo === 'cursor';
      maquina.dispatch({ tipo: 'DESPERTAR' });
      saludoPendiente = false;
    },
    tick(dt, estado) {
      if (!Number.isFinite(dt) || dt <= 0) return;
      if (saludo !== null) {
        if (!saludo.sonando) {
          saludo.espera -= dt;
          if (saludo.espera <= 0) {
            // Con la tablet en la mano u otra base en curso no se pisa: se omite el saludo.
            if (ctrl.baseActiva === REPOSO_BASE) {
              ctrl.playBase(SALUDO);
              saludo.sonando = true;
            } else saludo = null;
          }
        } else {
          saludo.restante -= dt;
          if (saludo.restante <= 0) cortarSaludo();
        }
      }
      // Jarvis ocupado (o el robot haciendo algo) = hay interacción: la cuenta vuelve a 0.
      if (estado !== 'idle' || ocupada()) {
        inactivo = 0;
        return;
      }
      if (umbral <= 0 || maquina.state.dormido) return;
      inactivo += dt;
      // Solo con la base en reposo (no a mitad de saludo, tablet o aterrizaje: ralentizarlos los desfiguraría);
      // la máquina además solo acepta DORMIR desde IDLE/OBSERVING. Si no se cumple, reintenta en el siguiente tick.
      if (inactivo >= umbral && ctrl.baseActiva === REPOSO_BASE) maquina.dispatch({ tipo: 'DORMIR' });
    },
    get dormido() {
      return maquina.state.dormido;
    },
    get inactivo() {
      return inactivo;
    },
    get umbral() {
      return umbral;
    },
    get saludando() {
      return saludo !== null;
    },
    dispose: desuscribir,
  };
}
