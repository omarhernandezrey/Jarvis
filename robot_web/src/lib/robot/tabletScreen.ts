/**
 * Geometría de la pantalla de la tablet y proyección de una superficie HTML sobre ella.
 * Lógica pura (sin three ni DOM): las esquinas proyectadas a píxeles se convierten en una
 * homografía rectángulo W×H -> cuadrilátero, expresada como CSS `matrix3d` (transform-origin 0 0).
 */

/** Pantalla en el espacio local del hueso `tablet`: plano XY, +Z hacia fuera. */
export const PANTALLA = {
  bone: 'tablet',
  /** `TB_Fondo` (display) de robotcito_v10: 0.4984 x 0.2884 m, con bisel visible alrededor. */
  width: 0.4984,
  height: 0.2884,
  /** Z de la superficie HTML: decorados frontales de v10 (z máx. 0.0112) + 0.0005. */
  z: 0.0117,
} as const;

export const ASPECTO_PANTALLA = PANTALLA.width / PANTALLA.height;

export interface Punto {
  x: number;
  y: number;
}
/** Cuadrilátero en orden TL, TR, BR, BL. */
export type Cuadrilatero = readonly [Punto, Punto, Punto, Punto];
export type Punto3 = readonly [number, number, number];

/** Esquinas TL, TR, BR, BL en el espacio local del hueso `tablet`. */
export function esquinasLocales(): readonly [Punto3, Punto3, Punto3, Punto3] {
  const hx = PANTALLA.width / 2;
  const hy = PANTALLA.height / 2;
  return [
    [-hx, hy, PANTALLA.z],
    [hx, hy, PANTALLA.z],
    [hx, -hy, PANTALLA.z],
    [-hx, -hy, PANTALLA.z],
  ];
}

/** Coordenadas normalizadas de dispositivo (-1..1, y arriba) a píxeles del canvas (y abajo). */
export function ndcAPixeles(x: number, y: number, ancho: number, alto: number): Punto {
  return { x: (x * 0.5 + 0.5) * ancho, y: (-y * 0.5 + 0.5) * alto };
}

/**
 * Homografía del rectángulo (0,0)-(w,h) al cuadrilátero, como `matrix3d(...)` de CSS.
 * Devuelve `null` si es degenerada o no finita.
 */
export function homografiaMatrix3d(w: number, h: number, quad: Cuadrilatero): string | null {
  if (!(w > 0) || !(h > 0)) return null;
  const [p0, p1, p2, p3] = quad;
  const sx = p0.x - p1.x + p2.x - p3.x;
  const sy = p0.y - p1.y + p2.y - p3.y;
  let a: number;
  let b: number;
  let d: number;
  let e: number;
  let g = 0;
  let k = 0;
  if (Math.abs(sx) < 1e-9 && Math.abs(sy) < 1e-9) {
    a = p1.x - p0.x;
    b = p3.x - p0.x;
    d = p1.y - p0.y;
    e = p3.y - p0.y;
  } else {
    const dx1 = p1.x - p2.x;
    const dx2 = p3.x - p2.x;
    const dy1 = p1.y - p2.y;
    const dy2 = p3.y - p2.y;
    const den = dx1 * dy2 - dx2 * dy1;
    if (Math.abs(den) < 1e-12) return null;
    g = (sx * dy2 - dx2 * sy) / den;
    k = (dx1 * sy - sx * dy1) / den;
    a = p1.x - p0.x + g * p1.x;
    b = p3.x - p0.x + k * p3.x;
    d = p1.y - p0.y + g * p1.y;
    e = p3.y - p0.y + k * p3.y;
  }
  // H en píxeles fuente (u en 0..w, v en 0..h); filas del producto H·[u v 1].
  const h11 = a / w;
  const h12 = b / h;
  const h13 = p0.x;
  const h21 = d / w;
  const h22 = e / h;
  const h23 = p0.y;
  const h31 = g / w;
  const h32 = k / h;
  const h33 = 1;
  const m = [h11, h21, 0, h31, h12, h22, 0, h32, 0, 0, 1, 0, h13, h23, 0, h33];
  if (!m.every(Number.isFinite)) return null;
  // El determinante del bloque 3x3 detecta el colapso del cuadrilátero.
  const det = h11 * (h22 * h33 - h23 * h32) - h12 * (h21 * h33 - h23 * h31) + h13 * (h21 * h32 - h22 * h31);
  if (!Number.isFinite(det) || Math.abs(det) < 1e-12) return null;
  return `matrix3d(${m.join(',')})`;
}

/** Área con signo (shoelace) del cuadrilátero en píxeles con y hacia abajo. */
function areaConSigno(quad: Cuadrilatero): number {
  let suma = 0;
  for (let i = 0; i < 4; i++) {
    const a = quad[i];
    const b = quad[(i + 1) % 4];
    suma += a.x * b.y - b.x * a.y;
  }
  return suma / 2;
}

/** Área mínima (px²) para considerar visible la pantalla: por debajo está de canto o degenerada. */
const AREA_MINIMA_PX2 = 1;

/** `true` si el cuadrilátero TL,TR,BR,BL mira a cámara (orden horario en pantalla, y abajo). */
export function estaDeFrente(quad: Cuadrilatero): boolean {
  return areaConSigno(quad) > AREA_MINIMA_PX2;
}

export interface TamanoPantalla {
  width: number;
  height: number;
}

/** Tamaño natural del div: ancho = media de los bordes superior e inferior, alto con el aspecto real. */
export function tamanoNatural(quad: Cuadrilatero): TamanoPantalla {
  const largo = (a: Punto, b: Punto) => Math.hypot(b.x - a.x, b.y - a.y);
  const width = (largo(quad[0], quad[1]) + largo(quad[3], quad[2])) / 2;
  return { width, height: width / ASPECTO_PANTALLA };
}
