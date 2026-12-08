/**
 * Sincronía labial: recibe (apertura, redondez) 0..1 medidas por Python sobre el audio que SUENA
 * y entrega la forma de la boca ya suavizada (ataque rápido, caída más lenta).
 * Si el último dato tiene más de `CADUCIDAD_MS`, devuelve `null` (la cara vuelve al bucle `Hablar_Boca`).
 * Pura: el reloj entra por parámetro.
 */
import { clamp01, suavizar } from './mathUtil';

export const ATAQUE = 40; // 1/s
export const CAIDA = 18; // 1/s
export const CADUCIDAD_MS = 150;

export interface FormaBoca {
  /** Peso de `boca_abierta`. */
  abierta: number;
  /** Peso de `boca_o`. */
  o: number;
}

export class BocaVoz {
  private apertura = 0;
  private redondez = 0;
  private ultimoMs = Number.NEGATIVE_INFINITY;
  private abierta = 0;
  private o = 0;

  poner(apertura: number, redondez: number, ahoraMs: number): void {
    if (!Number.isFinite(apertura) || !Number.isFinite(redondez) || !Number.isFinite(ahoraMs)) return;
    this.apertura = clamp01(apertura);
    this.redondez = clamp01(redondez);
    this.ultimoMs = ahoraMs;
  }

  muestra(ahoraMs: number, dt: number): FormaBoca | null {
    if (ahoraMs - this.ultimoMs > CADUCIDAD_MS) {
      this.abierta = 0;
      this.o = 0;
      return null;
    }
    const objA = this.apertura * (1 - 0.6 * this.redondez);
    const objO = this.apertura * this.redondez;
    this.abierta = suavizar(this.abierta, objA, objA > this.abierta ? ATAQUE : CAIDA, dt);
    this.o = suavizar(this.o, objO, objO > this.o ? ATAQUE : CAIDA, dt);
    return { abierta: this.abierta, o: this.o };
  }
}
