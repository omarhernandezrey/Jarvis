/**
 * Encuadre de la cámara. El robot no cabe en la caja del GLB en reposo: con los brazos, la
 * tablet y los propulsores en movimiento se sale de la ventana. Aquí se recorren UNA vez las
 * poses extremas de los clips y se une su caja; el encuadre se calcula con esa unión y queda
 * fijo (la cámara no salta cuando el robot se mueve). También calcula el acercamiento para
 * leer el chat en la pantalla de la tablet y el suavizado de la transición.
 */
import {
  type AnimationClip,
  AnimationMixer,
  Box3,
  type Camera,
  LoopOnce,
  type Mesh,
  type Object3D,
  type SkinnedMesh,
  Vector3,
} from 'three';
import { esquinasLocales, ndcAPixeles, PANTALLA, type Cuadrilatero } from './lib/robot/tabletScreen';

export interface MuestraPose {
  /** Clip que se reproduce solo (bases) o encima de `fondo` (movimiento y gestos aditivos). */
  clip: AnimationClip;
  /** Pose base bajo un clip aditivo; sin él, `clip` va solo. */
  fondo?: AnimationClip;
  /** Cuántos instantes del clip se visitan (>= 2: incluye el primero y el último). */
  muestras: number;
}

/** Vértices que se muestrean por malla al medir una pose (reparto uniforme: mide en ms, no en s). */
export const VERTICES_POR_MALLA = 150;

/**
 * Caja de `raiz` con los vértices YA deformados por el esqueleto. `Box3.setFromObject` sin
 * `precise` usa la caja cacheada de la geometría en reposo (idéntica en todas las poses de una
 * SkinnedMesh) y con `precise` recorre todos los vértices (segundos por pose): aquí se muestrean.
 */
export function cajaDeMallas(raiz: Object3D, destino: Box3 = new Box3()): Box3 {
  destino.makeEmpty();
  const p = new Vector3();
  raiz.traverseVisible((o) => {
    const malla = o as Mesh;
    if (!malla.isMesh) return;
    (o as SkinnedMesh).skeleton?.update();
    const pos = malla.geometry.getAttribute('position');
    if (!pos) return;
    const paso = Math.max(1, Math.floor(pos.count / VERTICES_POR_MALLA));
    for (let i = 0; i < pos.count; i += paso) {
      malla.getVertexPosition(i, p).applyMatrix4(malla.matrixWorld);
      destino.expandByPoint(p);
    }
  });
  return destino;
}

/**
 * Une las cajas de `raiz` en las poses de cada muestra (caja de vértices deformados, ver `cajaDeMallas`). Deja la escena como estaba (los
 * mixers temporales restauran el estado original). `alMuestrear` ve cada pose ya aplicada.
 */
export function cajaDePoses(
  raiz: Object3D,
  poses: readonly MuestraPose[],
  alMuestrear?: (clip: string, tiempo: number) => void,
): Box3 {
  const total = new Box3();
  const caja = new Box3();
  raiz.updateMatrixWorld(true);
  cajaDeMallas(raiz, total);
  for (const pose of poses) {
    const mixer = new AnimationMixer(raiz);
    if (pose.fondo) {
      // Se queda en su última pose: un clip que solo anima algunos huesos hereda el resto de
      // la pose anterior (p. ej. Tablet_Conversar sobre el final de Tablet_Presentar).
      const accionFondo = mixer.clipAction(pose.fondo);
      accionFondo.setLoop(LoopOnce, 1);
      accionFondo.clampWhenFinished = true;
      accionFondo.play();
    }
    mixer.clipAction(pose.clip).play();
    const n = Math.max(2, Math.floor(pose.muestras));
    for (let i = 0; i < n; i++) {
      const t = (pose.clip.duration * i) / (n - 1);
      mixer.setTime(t);
      raiz.updateMatrixWorld(true);
      total.union(cajaDeMallas(raiz, caja));
      alMuestrear?.(pose.clip.name, t);
    }
    mixer.stopAllAction();
    mixer.uncacheRoot(raiz);
  }
  raiz.updateMatrixWorld(true);
  return total;
}

export interface VistaCamara {
  x: number;
  y: number;
  z: number;
}

/** Distancia a la que un alto `altoVisible` llena el campo vertical de la cámara. */
export function distanciaPara(altoVisible: number, fovGrados: number): number {
  return altoVisible / 2 / Math.tan((fovGrados * Math.PI) / 360);
}

/**
 * Cámara frontal que deja toda la caja dentro del lienzo con `margen` (1.2 = 20% de holgura).
 * La distancia se mide desde el FRENTE de la caja (max.z, p. ej. la tablet extendida): por
 * perspectiva lo más cercano a la cámara se ve más grande que el centro y es lo que se recortaría.
 */
export function vistaDeCaja(caja: Box3, aspecto: number, fovGrados: number, margen: number, bajar = 0): VistaCamara {
  const tam = caja.getSize(new Vector3());
  const centro = caja.getCenter(new Vector3());
  const altoVisible = Math.max(tam.y, tam.x / aspecto) * margen;
  return { x: centro.x, y: centro.y - tam.y * bajar, z: caja.max.z + distanciaPara(altoVisible, fovGrados) };
}

/**
 * Cámara frontal para leer la pantalla de la tablet: `anchoMundo` (ancho real de la pantalla)
 * ocupa `fraccion` del ancho del lienzo y el centro de la vista se baja `subir` alturas de
 * pantalla hacia arriba (para que asome el robot que la sostiene).
 */
export function vistaDePantalla(
  centro: Vector3,
  anchoMundo: number,
  aspecto: number,
  fovGrados: number,
  fraccion: number,
  subir: number,
): VistaCamara {
  const anchoVisible = anchoMundo / fraccion;
  const altoVisible = anchoVisible / aspecto;
  return { x: centro.x, y: centro.y + subir * altoVisible, z: centro.z + distanciaPara(altoVisible, fovGrados) };
}

export interface TamanoPx {
  ancho: number;
  alto: number;
}

/** Ventana pequeña (encuadre normal) respecto a la grande: tamaño y desplazamiento de su centro. */
export interface Encuadre extends TamanoPx {
  /** Centro de la ventana pequeña menos centro de la grande, en píxeles de pantalla (y hacia abajo). */
  dx: number;
  dy: number;
}

/**
 * Encuadre normal visto desde la ventana GRANDE: el robot conserva el tamaño en píxeles y el
 * sitio de pantalla que tendría en la ventana pequeña `peq`. Así, al abrir o cerrar el chat el
 * cambio de tamaño de la ventana no mueve ni recorta al robot; la cámara se acerca (o se aleja)
 * después, suave. `vN` es la vista normal calculada con el aspecto de la ventana pequeña.
 */
export function vistaNormalEnVentana(
  caja: Box3,
  peq: Encuadre,
  grande: TamanoPx,
  fovGrados: number,
  margen: number,
  bajar = 0,
): VistaCamara {
  const v = vistaDeCaja(caja, peq.ancho / peq.alto, fovGrados, margen, bajar);
  const frente = caja.max.z;
  const dist = v.z - frente;
  const tan = Math.tan((fovGrados * Math.PI) / 360);
  const pxPorMetro = peq.alto / (2 * dist * tan);
  return {
    x: v.x - peq.dx / pxPorMetro,
    y: v.y + peq.dy / pxPorMetro,
    z: frente + dist * (grande.alto / peq.alto),
  };
}

/**
 * Anchos (px) de desvanecido de los bordes del lienzo. Una ventana transparente deja ver como
 * un tajo recto cualquier parte del robot que toque el borde: con el chat abierto (primer
 * plano, el casco se sale por arriba) los bordes se desvanecen a transparente. `progreso` 0 =
 * encuadre normal (franja mínima), 1 = primer plano. Nunca excede la mitad del lienzo.
 */
export interface Bordes {
  lado: number;
  arriba: number;
  abajo: number;
}
export const BORDES_NORMAL: Bordes = { lado: 8, arriba: 8, abajo: 8 };
export const BORDES_CHAT: Bordes = { lado: 8, arriba: 8, abajo: 8 };

export function mascaraBordes(progreso: number, ancho: number, alto: number): Bordes {
  const t = Number.isFinite(progreso) ? Math.min(Math.max(progreso, 0), 1) : 0;
  const mezcla = (a: number, b: number) => Math.round(a + (b - a) * t);
  const tope = (v: number, dim: number) => Math.min(v, Math.floor(Math.max(dim, 0) / 2));
  return {
    lado: tope(mezcla(BORDES_NORMAL.lado, BORDES_CHAT.lado), ancho),
    arriba: tope(mezcla(BORDES_NORMAL.arriba, BORDES_CHAT.arriba), alto),
    abajo: tope(mezcla(BORDES_NORMAL.abajo, BORDES_CHAT.abajo), alto),
  };
}

/** Acerca `actual` a `objetivo` con un filtro exponencial independiente de los fps. */
export function suavizar(actual: number, objetivo: number, dt: number, tau: number): number {
  if (!(tau > 0) || !(dt > 0)) return objetivo;
  return objetivo + (actual - objetivo) * Math.exp(-dt / tau);
}

/** Esquinas TL,TR,BR,BL de la pantalla de la tablet proyectadas a píxeles del lienzo. */
export function proyectarPantalla(
  matrizMundo: import('three').Matrix4,
  camara: Camera,
  ancho: number,
  alto: number,
): Cuadrilatero | null {
  const v = new Vector3();
  const pts = esquinasLocales().map((p) => {
    v.set(p[0], p[1], p[2]).applyMatrix4(matrizMundo).project(camara);
    return { ndcZ: v.z, ...ndcAPixeles(v.x, v.y, ancho, alto) };
  });
  // z de NDC fuera de [-1, 1]: la pantalla está detrás de la cámara o más allá del plano lejano.
  if (pts.some((p) => !Number.isFinite(p.x) || !Number.isFinite(p.y) || p.ndcZ < -1 || p.ndcZ > 1)) return null;
  const [a, b, c, d] = pts.map(({ x, y }) => ({ x, y }));
  return [a, b, c, d];
}

/** Centro de la pantalla de la tablet en el espacio del mundo (media de sus 4 esquinas). */
export function centroDePantalla(matrizMundo: import('three').Matrix4, salida: Vector3 = new Vector3()): Vector3 {
  const c = salida.set(0, 0, 0);
  const v = new Vector3();
  for (const p of esquinasLocales()) c.add(v.set(p[0], p[1], p[2]).applyMatrix4(matrizMundo));
  return c.divideScalar(4);
}

/** Tiempo máximo (ms) que un aviso de cambio de ventana espera a su ResizeObserver. */
export const CAMBIO_TOPE_MS = 600;

/** Marca "la ventana va a cambiar de tamaño": caduca sola si el cambio nunca llega. */
export function crearCambioPendiente(tope = CAMBIO_TOPE_MS) {
  let hasta = -Infinity;
  return {
    marcar(ahora: number): void {
      hasta = ahora + tope;
    },
    /** true una sola vez, y solo si la marca no caducó. */
    consumir(ahora: number): boolean {
      const vigente = ahora <= hasta;
      hasta = -Infinity;
      return vigente;
    },
    limpiar(): void {
      hasta = -Infinity;
    },
  };
}

/** Metros del mundo que mide un píxel de pantalla a la distancia `dist` de la cámara. */
export function metrosPorPixel(dist: number, fovGrados: number, altoPx: number): number {
  return (2 * dist * Math.tan((fovGrados * Math.PI) / 360)) / altoPx;
}

export interface RectPx {
  x: number;
  y: number;
  ancho: number;
  alto: number;
}

const ESQUINA = new Vector3();

/** Rectángulo de pantalla (px del lienzo) que ocupa una caja del mundo vista por la cámara, con `relleno` px de holgura. */
export function rectDeCaja(caja: Box3, camara: import('three').Camera, anchoPx: number, altoPx: number, relleno = 0): RectPx {
  let x0 = Infinity;
  let y0 = Infinity;
  let x1 = -Infinity;
  let y1 = -Infinity;
  for (const x of [caja.min.x, caja.max.x]) {
    for (const y of [caja.min.y, caja.max.y]) {
      for (const z of [caja.min.z, caja.max.z]) {
        ESQUINA.set(x, y, z).project(camara);
        const px = ((ESQUINA.x + 1) / 2) * anchoPx;
        const py = ((1 - ESQUINA.y) / 2) * altoPx;
        x0 = Math.min(x0, px);
        x1 = Math.max(x1, px);
        y0 = Math.min(y0, py);
        y1 = Math.max(y1, py);
      }
    }
  }
  return { x: x0 - relleno, y: y0 - relleno, ancho: x1 - x0 + 2 * relleno, alto: y1 - y0 + 2 * relleno };
}

/**
 * Hasta dónde se puede arrastrar al robot grande dentro de la ventana (que ocupa toda la
 * pantalla). A lo ancho el robot no se sale de la pantalla; en vertical, si es más alto que
 * ella, se puede subir y bajar para verlo de pies a cabeza, y un poco más allá (hueco vacío).
 * `desp` es el desplazamiento del centro del robot respecto al centro de la ventana (y hacia abajo).
 */
export function limitarDesplazamiento(
  desp: { x: number; y: number },
  anchoRobot: number,
  altoRobot: number,
  anchoVentana: number,
  altoVentana: number,
): { x: number; y: number } {
  const mx = Math.max((anchoVentana - anchoRobot) / 2, 0);
  const sobra = Math.max((altoRobot - altoVentana) / 2, 0);
  const holgura = 0.15 * altoVentana;
  const lim = (v: number, min: number, max: number) => Math.min(Math.max(v, min), max);
  return {
    x: lim(desp.x, -mx, mx),
    y: lim(desp.y, -(sobra + holgura), sobra + holgura),
  };
}

/** Desplazamiento vertical en reposo: la cabeza entera a la vista y los pies (si no caben) fuera. */
export function reposoVertical(altoRobot: number, altoVentana: number): number {
  return Math.max((altoRobot - altoVentana) / 2, 0);
}
