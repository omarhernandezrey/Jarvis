/**
 * Ritual de arranque (Fase 10): al encender, las luces de la escena suben con un fundido, los
 * propulsores dan un empujón y el robot hace el clip `Saludo`. Sin three ni DOM: se prueba con
 * node --test. Python lo pide con la señal `ritual` del puente (solo si `arranque.ritual`).
 */

/** Segundos que tarda el fundido de las luces de 0 a 1. */
export const DURACION_LUCES_S = 1.4;
/** Segundos que dura el empujón extra de los propulsores. */
export const DURACION_EMPUJE_S = 2.0;
/** Segundos que se espera a que el robot esté en reposo para saludar. */
export const ESPERA_REPOSO_S = 6;
/** El clip Saludo dura 3 s (contrato.json): un ciclo y se vuelve al reposo. */
export const DURACION_SALUDO_S = 3;

const REPOSO = 'Reposo_Flotar';
const SALUDO = 'Saludo';
/** Bases que indican que alguien usa la tablet: no se interrumpe con el saludo. */
const TABLET = new Set(['Tablet_Sacar', 'Tablet_Sostener', 'Tablet_Presentar', 'Tablet_Conversar', 'Tablet_Retirar']);

const suave = (x: number): number => x * x * (3 - 2 * x);

/** Factor 0..1 de las luces `t` segundos después de encender (smoothstep). */
export function factorLuz(t: number): number {
  if (!Number.isFinite(t) || t <= 0) return 0;
  return t >= DURACION_LUCES_S ? 1 : suave(t / DURACION_LUCES_S);
}

/** Empuje extra 0..1 de los propulsores: sube rápido y se apaga. 0 fuera del ritual. */
export function empujeEncendido(t: number): number {
  if (!Number.isFinite(t) || t <= 0 || t >= DURACION_EMPUJE_S) return 0;
  const x = t / DURACION_EMPUJE_S;
  return x < 0.25 ? suave(x / 0.25) : suave(1 - (x - 0.25) / 0.75);
}

export interface CtrlSaludo {
  readonly baseActiva: string | null;
  playBase(nombre: string, fundido?: number): void;
}

export interface Encendido {
  /** Arranca (o reinicia) el ritual. */
  iniciar(): void;
  /** Avanza `dt` segundos. */
  tick(dt: number): void;
  readonly activo: boolean;
  /** Factor de luz (1 fuera del ritual). */
  readonly luz: number;
  /** Empuje extra de los propulsores (0 fuera del ritual). */
  readonly empuje: number;
}

export function crearEncendido(ctrl: CtrlSaludo, aplicarLuz: (factor: number) => void): Encendido {
  let t = -1; // -1: sin ritual
  let saludoDesde = -1;
  let saludado = false;
  return {
    iniciar() {
      t = 0;
      saludoDesde = -1;
      saludado = false;
      aplicarLuz(0);
    },
    tick(dt) {
      if (t < 0 || !Number.isFinite(dt)) return;
      t += Math.max(dt, 0);
      aplicarLuz(factorLuz(t));
      const base = ctrl.baseActiva;
      const enTablet = base !== null && TABLET.has(base);
      if (!saludado && saludoDesde < 0 && t >= 0.6) {
        // Saluda con la tablet ya guardada; si alguien la usa pasado el plazo, no se interrumpe.
        if (base === REPOSO || (!enTablet && t >= ESPERA_REPOSO_S)) {
          ctrl.playBase(SALUDO);
          saludoDesde = t;
        } else if (enTablet && t >= ESPERA_REPOSO_S) {
          saludado = true;
        }
      } else if (saludoDesde >= 0 && t - saludoDesde >= DURACION_SALUDO_S) {
        if (ctrl.baseActiva === SALUDO) ctrl.playBase(REPOSO);
        saludoDesde = -1;
        saludado = true;
      }
      if (saludado && t >= Math.max(DURACION_LUCES_S, DURACION_EMPUJE_S)) t = -1;
    },
    get activo() {
      return t >= 0;
    },
    get luz() {
      return t < 0 ? 1 : factorLuz(t);
    },
    get empuje() {
      return t < 0 ? 0 : empujeEncendido(t);
    },
  };
}
