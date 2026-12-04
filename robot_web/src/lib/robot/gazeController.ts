/**
 * Mirada: objetivo normalizado (-1..1, relativo al robot; x positivo = derecha
 * de la pantalla, y positivo = abajo) -> giro/inclinación de la cabeza (rad) y
 * pesos `mirada_*` de los ojos. La cabeza se retoca DESPUÉS del mixer
 * (`applyHead`) y `frameLoop` la restaura cada fotograma: nada se acumula.
 */
import { Euler, Quaternion, type Object3D } from 'three';
import { contrato } from './contract';
import { clamp, suavizar } from './mathUtil';
import type { PesosMirada } from './faceController';

/** Suavizado de la cabeza (1/s), del LEEME: `v += (obj - v) * (1 - exp(-8 dt))`. */
export const SUAVIZADO_CABEZA = 8;
/** Los ojos llegan antes que la cabeza. */
export const SUAVIZADO_OJOS = 14;
/** Sin movimiento de cursor durante este tiempo (s) el objetivo vuelve a 0. */
export const SIN_CURSOR_S = 4;

const GRAD = Math.PI / 180;

export interface Limites {
  cabeza_giro: number;
  cabeza_inclinacion: number;
  ojos: number;
}

/** Cursor (px) -> objetivo -1..1 relativo al centro del robot; ±1 en el borde más lejano de la ventana. */
export function normalizarCursor(
  clientX: number,
  clientY: number,
  centro: { x: number; y: number },
  viewport: { ancho: number; alto: number },
): { x: number; y: number } {
  const radioX = Math.max(centro.x, viewport.ancho - centro.x, 1);
  const radioY = Math.max(centro.y, viewport.alto - centro.y, 1);
  return { x: clamp((clientX - centro.x) / radioX, -1, 1), y: clamp((clientY - centro.y) / radioY, -1, 1) };
}

export class GazeController {
  private objX = 0;
  private objY = 0;
  private tieneObjetivo = false;
  private sinCursor = Infinity;
  /** Mirada de reposo (p. ej. "mirar la tablet"): no cuenta como cursor. */
  private reposo: { x: number; y: number } | null = null;
  private habilitado = true;
  private giro = 0;
  private inclinacion = 0;
  private ojosX = 0;
  private ojosY = 0;
  private readonly euler = new Euler(0, 0, 0, 'YXZ');
  private readonly q = new Quaternion();

  constructor(private readonly limites: Limites = contrato.limites) {}

  setTarget(x: number, y: number): void {
    if (!Number.isFinite(x) || !Number.isFinite(y)) return;
    this.objX = clamp(x, -1, 1);
    this.objY = clamp(y, -1, 1);
    this.tieneObjetivo = true;
    this.sinCursor = 0;
  }

  /** Objetivo 0 (modo táctil, cursor fuera de la ventana). */
  clearTarget(): void {
    this.objX = 0;
    this.objY = 0;
    this.tieneObjetivo = false;
    this.sinCursor = Infinity;
  }

  /** Objetivo propio del robot cuando no hay cursor (lo usa `idle`). No dispara CURSOR_ACTIVO. */
  setReposo(x: number, y: number): void {
    this.reposo = { x: clamp(x, -1, 1), y: clamp(y, -1, 1) };
  }

  clearReposo(): void {
    this.reposo = null;
  }

  setEnabled(activo: boolean): void {
    this.habilitado = activo;
    if (!activo) {
      this.clearTarget();
      this.reposo = null;
    }
  }

  /** Hay un cursor reciente que se está siguiendo. */
  cursorActivo(): boolean {
    return this.habilitado && this.tieneObjetivo && this.sinCursor < SIN_CURSOR_S;
  }

  tick(dt: number): void {
    this.sinCursor += dt;
    const activo = this.cursorActivo();
    if (!activo) this.tieneObjetivo = false;
    const x = activo ? this.objX : (this.reposo?.x ?? 0);
    const y = activo ? this.objY : (this.reposo?.y ?? 0);
    this.giro = suavizar(this.giro, x * this.limites.cabeza_giro * GRAD, SUAVIZADO_CABEZA, dt);
    this.inclinacion = suavizar(this.inclinacion, y * this.limites.cabeza_inclinacion * GRAD, SUAVIZADO_CABEZA, dt);
    this.ojosX = suavizar(this.ojosX, x, SUAVIZADO_OJOS, dt);
    this.ojosY = suavizar(this.ojosY, y, SUAVIZADO_OJOS, dt);
  }

  /** Multiplica el cuaternión de la cabeza (ya con lo que dejó el mixer). */
  applyHead(cabeza: Pick<Object3D, 'quaternion'>): void {
    this.euler.set(this.inclinacion, this.giro, 0, 'YXZ');
    cabeza.quaternion.multiply(this.q.setFromEuler(this.euler));
  }

  eyeWeights(): PesosMirada {
    const m = this.limites.ojos;
    return {
      derecha: Math.max(0, this.ojosX) * m,
      izquierda: Math.max(0, -this.ojosX) * m,
      abajo: Math.max(0, this.ojosY) * m,
      arriba: Math.max(0, -this.ojosY) * m,
    };
  }

  /** Giro/inclinación actuales en radianes (y en grados para el lab). */
  estado(): { giro: number; inclinacion: number; giroGrados: number; inclinacionGrados: number } {
    return {
      giro: this.giro,
      inclinacion: this.inclinacion,
      giroGrados: this.giro / GRAD,
      inclinacionGrados: this.inclinacion / GRAD,
    };
  }
}
