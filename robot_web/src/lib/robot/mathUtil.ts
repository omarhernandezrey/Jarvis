/** Utilidades numéricas puras compartidas por los controladores del robot. */

export const clamp = (n: number, min: number, max: number): number => Math.min(max, Math.max(min, n));
export const clamp01 = (n: number): number => clamp(n, 0, 1);

/**
 * Suavizado exponencial independiente de los fps:
 * `valor += (objetivo - valor) * (1 - exp(-k * dt))`. `k` en 1/s.
 */
export function suavizar(valor: number, objetivo: number, k: number, dt: number): number {
  return valor + (objetivo - valor) * (1 - Math.exp(-k * (Number.isFinite(dt) ? Math.max(0, dt) : 0)));
}

export type Rng = () => number;

/** Número aleatorio en [min, max) con `rng` inyectable. */
export const entre = (rng: Rng, min: number, max: number): number => min + rng() * (max - min);
