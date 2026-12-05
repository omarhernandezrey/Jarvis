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
  type Object3D,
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

/**
 * Une las cajas de `raiz` en las poses de cada muestra. Deja la escena como estaba (los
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
  total.setFromObject(raiz);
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
      total.union(caja.setFromObject(raiz));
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

/** Cámara frontal que deja toda la caja dentro del lienzo con `margen` (1.2 = 20% de holgura). */
export function vistaDeCaja(caja: Box3, aspecto: number, fovGrados: number, margen: number, bajar = 0): VistaCamara {
  const tam = caja.getSize(new Vector3());
  const centro = caja.getCenter(new Vector3());
  const altoVisible = Math.max(tam.y, tam.x / aspecto) * margen;
  return { x: centro.x, y: centro.y - tam.y * bajar, z: centro.z + distanciaPara(altoVisible, fovGrados) };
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

/**
 * Con el chat abierto el robot se ve ENTERO sosteniendo la tablet (cabeza, manos y propulsor):
 * el alto visible son `ALTO_EN_PANTALLAS` anchos de la pantalla de la tablet y el centro de la
 * vista sube `SUBIR_ENTERO` altos de vista sobre la pantalla. La legibilidad la da el tamaño de
 * la ventana (TAMANO_CHAT en ventana.py, cabe en monitores de 768 px) y CHAT_ANCHO.
 */
export const ALTO_EN_PANTALLAS = 3.6;
export const SUBIR_ENTERO = 0.275;

export function vistaChatEntera(centroPantalla: Vector3, aspecto: number, fovGrados: number): VistaCamara {
  const altoVisible = PANTALLA.width * ALTO_EN_PANTALLAS;
  const fraccion = PANTALLA.width / (altoVisible * Math.max(aspecto, 0.1));
  return vistaDePantalla(centroPantalla, PANTALLA.width, aspecto, fovGrados, fraccion, SUBIR_ENTERO);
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
export function centroDePantalla(matrizMundo: import('three').Matrix4): Vector3 {
  const c = new Vector3();
  const v = new Vector3();
  for (const p of esquinasLocales()) c.add(v.set(p[0], p[1], p[2]).applyMatrix4(matrizMundo));
  return c.divideScalar(4);
}
