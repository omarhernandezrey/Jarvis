/**
 * Reacción al scroll: velocidad (px/s, + hacia abajo) -> peso de `Mover_Abajo`
 * / `Mover_Arriba`. El robot NO se desplaza: solo cambian pesos de animación.
 */
import type { AnimationController } from './animationController';
import { clamp01, suavizar } from './mathUtil';

/** Velocidad de scroll (px/s) que equivale a peso 1. */
export const VELOCIDAD_PESO_MAX = 2500;
/** Tras parar, el peso baja de 1 a 0 en este tiempo (s), de forma lineal. */
export const DECAIMIENTO_S = 0.4;
/** Velocidad (px/s) a partir de la cual el scroll se considera brusco. */
export const UMBRAL_BRUSCO = 6000;
/** Segundos sin volver a avisar de otro scroll brusco. */
export const ENFRIAMIENTO_BRUSCO_S = 4;
/** Subida del peso (1/s): sigue rápido a la velocidad sin saltos. */
const SUBIDA = 18;

export type MovementCtrl = Pick<AnimationController, 'setMoveWeight'>;

export interface MovementOptions {
  ctrl: MovementCtrl;
  /** Devuelve `false` si el aviso fue rechazado: entonces no se arma el enfriamiento local. */
  onBrusco?: () => boolean | void;
  umbralBrusco?: number;
  enfriamiento?: number;
}

export class MovementController {
  private velocidad = 0;
  private pesoAbajo = 0;
  private pesoArriba = 0;
  private enviadoAbajo = 0;
  private enviadoArriba = 0;
  private enfriamiento = 0;
  private habilitado = true;
  private readonly umbral: number;
  private readonly tiempoEnfriamiento: number;

  constructor(private readonly opts: MovementOptions) {
    this.umbral = opts.umbralBrusco ?? UMBRAL_BRUSCO;
    this.tiempoEnfriamiento = opts.enfriamiento ?? ENFRIAMIENTO_BRUSCO_S;
  }

  /** Última velocidad conocida (px/s, + hacia abajo). Llamar con 0 al parar. */
  setVelocidad(v: number): void {
    this.velocidad = Number.isFinite(v) ? v : 0;
  }

  setEnabled(activo: boolean): void {
    this.habilitado = activo;
    if (!activo) this.velocidad = 0;
  }

  tick(dt: number): void {
    this.enfriamiento = Math.max(0, this.enfriamiento - dt);
    const v = this.habilitado ? this.velocidad : 0;
    this.pesoAbajo = this.seguir(this.pesoAbajo, v > 0 ? clamp01(v / VELOCIDAD_PESO_MAX) : 0, dt);
    this.pesoArriba = this.seguir(this.pesoArriba, v < 0 ? clamp01(-v / VELOCIDAD_PESO_MAX) : 0, dt);
    this.enviadoAbajo = this.enviar('Mover_Abajo', this.pesoAbajo, this.enviadoAbajo);
    this.enviadoArriba = this.enviar('Mover_Arriba', this.pesoArriba, this.enviadoArriba);

    if (this.habilitado && Math.abs(v) >= this.umbral && this.enfriamiento === 0) {
      const aceptado = this.opts.onBrusco?.();
      if (aceptado !== false) this.enfriamiento = this.tiempoEnfriamiento;
    }
  }

  pesos(): { abajo: number; arriba: number } {
    return { abajo: this.pesoAbajo, arriba: this.pesoArriba };
  }

  private seguir(actual: number, objetivo: number, dt: number): number {
    if (objetivo >= actual) return suavizar(actual, objetivo, SUBIDA, dt);
    return Math.max(objetivo, actual - dt / DECAIMIENTO_S);
  }

  /** Solo llama al controlador cuando hay peso o acaba de llegar a 0. */
  private enviar(clip: string, peso: number, previo: number): number {
    const p = peso < 0.001 ? 0 : peso;
    if (p === 0 && previo === 0) return 0;
    this.opts.ctrl.setMoveWeight(clip, p);
    return p;
  }
}
