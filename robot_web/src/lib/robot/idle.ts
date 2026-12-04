/**
 * Variación de reposo: cada 8–15 s (rng) una micro-acción mientras el robot
 * está en IDLE u OBSERVING. Nunca repite la misma dos veces seguidas y se
 * pausa en cualquier otro estado. (La progresión de inactividad es fase 6.)
 */
import type { AnimationController } from './animationController';
import { entre, type Rng } from './mathUtil';
import type { GazeController } from './gazeController';
import type { RobotEstado } from './robotMachine';

export const IDLE_MIN_S = 8;
export const IDLE_MAX_S = 15;
export const MIRAR_TABLET_S = 2.5;
/** Objetivo de mirada vertical (+ = abajo) para "mirar la tablet". */
export const MIRAR_TABLET_Y = 0.9;
export const CURIOSO_S = 1.2;
export const CURIOSO_PESO = 0.3;

export type MicroAccion = 'mirarTablet' | 'curioso' | 'guino';
/** Peso relativo de cada acción: el guiño es poco frecuente. */
const PESOS: Readonly<Record<MicroAccion, number>> = { mirarTablet: 3, curioso: 2, guino: 1 };
const ACCIONES = Object.keys(PESOS) as MicroAccion[];

export type IdleCtrl = Pick<AnimationController, 'hold' | 'release' | 'playFace'>;
export type IdleGaze = Pick<GazeController, 'setReposo' | 'clearReposo'>;

export class Idle {
  private espera: number;
  private accion: { nombre: MicroAccion; restante: number } | null = null;
  private ultima: MicroAccion | null = null;

  constructor(
    private readonly deps: { ctrl: IdleCtrl; gaze: IdleGaze; rng?: Rng },
  ) {
    this.espera = entre(this.rng, IDLE_MIN_S, IDLE_MAX_S);
  }

  private get rng(): Rng {
    return this.deps.rng ?? Math.random;
  }

  get enCurso(): MicroAccion | null {
    return this.accion?.nombre ?? null;
  }

  get siguienteEn(): number {
    return this.espera;
  }

  tick(dt: number, estado: RobotEstado, reducido = false): void {
    const activo = (estado === 'IDLE' || estado === 'OBSERVING') && !reducido;
    if (!activo) {
      this.interrumpir();
      return; // pausado: la cuenta atrás no avanza
    }
    if (this.accion) {
      this.accion.restante -= dt;
      if (this.accion.restante <= 0) this.terminar();
      return;
    }
    this.espera -= dt;
    if (this.espera <= 0) {
      this.iniciar(estado);
      this.espera = entre(this.rng, IDLE_MIN_S, IDLE_MAX_S);
    }
  }

  /** Corta la micro-acción en curso (lo llama el director al salir del reposo). */
  interrumpir(): void {
    if (this.accion) this.terminar();
  }

  private elegir(estado: RobotEstado): MicroAccion {
    const candidatas = ACCIONES.filter(
      (a) => a !== this.ultima && !(a === 'mirarTablet' && estado === 'OBSERVING'), // con cursor, la mirada es del cursor
    );
    const total = candidatas.reduce((t, a) => t + PESOS[a], 0);
    let r = this.rng() * total;
    for (const a of candidatas) {
      r -= PESOS[a];
      if (r < 0) return a;
    }
    return candidatas[candidatas.length - 1];
  }

  private iniciar(estado: RobotEstado): void {
    const nombre = this.elegir(estado);
    this.ultima = nombre;
    const { ctrl, gaze } = this.deps;
    if (nombre === 'mirarTablet') {
      gaze.setReposo(0, MIRAR_TABLET_Y);
      this.accion = { nombre, restante: MIRAR_TABLET_S };
    } else if (nombre === 'curioso') {
      ctrl.hold('Gesto_Curioso', CURIOSO_PESO);
      this.accion = { nombre, restante: CURIOSO_S };
    } else {
      ctrl.playFace('Guino'); // instantáneo: el clip dura lo suyo
    }
  }

  private terminar(): void {
    const a = this.accion;
    this.accion = null;
    if (!a) return;
    if (a.nombre === 'mirarTablet') this.deps.gaze.clearReposo();
    else if (a.nombre === 'curioso') this.deps.ctrl.release('Gesto_Curioso');
  }
}
