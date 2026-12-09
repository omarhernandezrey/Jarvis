/**
 * Controlador de la cara: escribe `morphTargetInfluences` de la malla con
 * morphs (EX_Cara). Reglas del LEEME §Cara:
 *  - un solo morph de forma de ojos y uno de boca (los demás tienden a 0);
 *  - `boca_abierta` y `boca_sonrisa` nunca a la vez: el que entra espera a que el otro baje;
 *  - `mirada_*` vienen de la mirada y se SUMAN, salvo en el eje que la emoción fija (manda la emoción);
 *  - no se escribe un morph mientras un clip de cara en curso lo anima;
 *  - mientras suena `Hablar_Boca`, los `boca_*` de la emoción van a 0;
 *  - con `setBocaVoz(p)` (sincronía labial con el audio real) se PARA `Hablar_Boca`, `boca_abierta`
 *    y `boca_o` se escriben directo con `p` (ya viene suavizado), el resto de las bocas tiende a 0 y
 *    `boca_sonrisa` va a 0 de golpe (regla abierta/sonrisa); con `p === null` todo queda como antes;
 *  - parpadeo automático cada 3–6 s.
 * El tiempo avanza solo con `apply(dt)`; el azar es inyectable.
 */
import type { AnimationController } from './animationController';
import { clipsDeCapa } from './contract';
import { BOCAS, OJOS_FORMA, definicionEmocion, type EmocionId } from './emotionDefs';
import { clamp01, entre, suavizar, type Rng } from './mathUtil';

/**
 * Constante de suavizado de la cara (1/s). `1 - exp(-15 dt)` cubre el ~95 % del
 * cambio en 0.2 s (3 / 0.2), el tiempo de interpolación que pide el LEEME.
 */
export const SUAVIZADO_CARA = 15;
/** Un morph "sigue vivo" para la regla abierta/sonrisa por encima de este peso. */
const UMBRAL_EXCLUSION = 0.02;
/** Por debajo de este valor, con objetivo 0, se fija a 0 exacto. */
const CIERRE_A_CERO = 0.005;
export const PARPADEO_MIN_S = 3;
export const PARPADEO_MAX_S = 6;
/** Formas de ojos que ya están cerradas/entrecerradas: no se parpadea encima. */
const OJOS_CERRADOS: ReadonlySet<string> = new Set(['ojos_cerrado', 'ojos_entrecerrado', 'guino_L', 'guino_R']);
const CLIP_PARPADEO = 'Parpadeo';
const CLIP_HABLAR = 'Hablar_Boca';

export interface PesosMirada {
  izquierda: number;
  derecha: number;
  arriba: number;
  abajo: number;
}
export const SIN_MIRADA: PesosMirada = { izquierda: 0, derecha: 0, arriba: 0, abajo: 0 };

/** Lo mínimo que se necesita de la malla de la cara. */
export interface CaraMalla {
  morphTargetInfluences?: number[];
  morphTargetDictionary?: { [nombre: string]: number };
}
export type FaceCtrl = Pick<AnimationController, 'playFace' | 'stopFace' | 'isFaceRunning'>;

export interface FaceOptions {
  ctrl: FaceCtrl;
  cara: CaraMalla;
  /** Morphs que anima cada clip de cara (de `prepararClips`). Sin dato, un clip activo bloquea el parpadeo. */
  morphsDeClip?: Readonly<Record<string, readonly string[]>>;
  rng?: Rng;
  parpadeoAuto?: boolean;
}

const EJE_H = ['mirada_izquierda', 'mirada_derecha'] as const;
const EJE_V = ['mirada_arriba', 'mirada_abajo'] as const;
const CLAVE_MIRADA: Record<string, { eje: 0 | 1; clave: keyof PesosMirada }> = {
  mirada_izquierda: { eje: 0, clave: 'izquierda' },
  mirada_derecha: { eje: 0, clave: 'derecha' },
  mirada_arriba: { eje: 1, clave: 'arriba' },
  mirada_abajo: { eje: 1, clave: 'abajo' },
};

/** Deja solo el morph de mayor peso del grupo (empate: el primero). */
function dejarUno(pesos: Record<string, number>, grupo: readonly string[]): void {
  let ganador: string | null = null;
  for (const m of grupo) {
    if ((pesos[m] ?? 0) > 0 && (ganador === null || pesos[m] > pesos[ganador])) ganador = m;
  }
  for (const m of grupo) if (m !== ganador) delete pesos[m];
}

export class FaceController {
  private readonly ctrl: FaceCtrl;
  private readonly infl: number[];
  private readonly indice: Record<string, number>;
  private readonly nombres: string[];
  private readonly morphsDeClip: [string, readonly string[]][];
  private readonly clipsCara = clipsDeCapa('cara');
  private readonly rng: Rng;
  private parpadeoAuto: boolean;
  /** Valor suavizado de la emoción (sin mirada) por morph. */
  private readonly valores: Record<string, number> = {};
  /** Peso con el que la mirada se suma en cada eje (0 si manda la emoción). */
  private readonly mezcla: [number, number] = [1, 1];
  private base: Record<string, number> = {};
  private id: EmocionId = 'neutra';
  private pulso: { morph: string; restante: number } | null = null;
  private espera: number;
  private bocaVoz: { abierta: number; o: number } | null = null;

  constructor(opts: FaceOptions) {
    const { cara } = opts;
    if (!cara.morphTargetInfluences || !cara.morphTargetDictionary) {
      throw new Error('FaceController: la malla de la cara no tiene morph targets');
    }
    this.ctrl = opts.ctrl;
    this.infl = cara.morphTargetInfluences;
    this.indice = cara.morphTargetDictionary;
    this.nombres = Object.keys(this.indice);
    this.morphsDeClip = Object.entries(opts.morphsDeClip ?? {});
    this.rng = opts.rng ?? Math.random;
    this.parpadeoAuto = opts.parpadeoAuto ?? true;
    for (const n of this.nombres) this.valores[n] = 0;
    this.espera = entre(this.rng, PARPADEO_MIN_S, PARPADEO_MAX_S);
  }

  get emocion(): EmocionId {
    return this.id;
  }

  setParpadeoAuto(activo: boolean): void {
    this.parpadeoAuto = activo;
  }

  /** Fija la emoción de la cara (los pesos se escalan por `intensidad`, 0–1). */
  setEmocion(id: EmocionId, intensidad = 1): void {
    const def = definicionEmocion(id);
    const k = clamp01(intensidad);
    const pesos: Record<string, number> = {};
    for (const [m, w] of Object.entries(def.morphs)) {
      if (m in this.indice) pesos[m] = clamp01(w * k);
    }
    dejarUno(pesos, OJOS_FORMA);
    dejarUno(pesos, BOCAS);
    this.base = pesos;
    this.id = id;
    this.pulso = def.pulso ? { morph: def.pulso.morph, restante: def.pulso.duracion } : null;
  }

  /**
   * Forma de la boca medida sobre el audio real (null = sin datos: sigue el bucle `Hablar_Boca`).
   * Llamar cada fotograma antes de `apply`.
   */
  setBocaVoz(p: { abierta: number; o: number } | null): void {
    this.bocaVoz = p ? { abierta: clamp01(p.abierta), o: clamp01(p.o) } : null;
    if (this.bocaVoz && this.ctrl.isFaceRunning(CLIP_HABLAR)) this.ctrl.stopFace(CLIP_HABLAR);
  }

  /** Valor suavizado actual de un morph (sin la mirada). Para el lab y los tests. */
  valor(morph: string): number {
    return this.valores[morph] ?? 0;
  }

  apply(dt: number, mirada: PesosMirada = SIN_MIRADA): void {
    this.avanzarPulso(dt);
    this.parpadear(dt);

    const voz = this.bocaVoz;
    const hablando = voz !== null || this.ctrl.isFaceRunning(CLIP_HABLAR);
    const bloqueados = this.morphsBloqueados();
    // Un clip de cara mueve la boca (boca_abierta/boca_o) vía mixer: la sonrisa se corta ya,
    // sin esperar al suavizado, para que la malla nunca muestre abierta + sonrisa a la vez.
    const clipMueveBoca = hablando || bloqueados.has('boca_abierta') || bloqueados.has('boca_o');
    const objetivo = this.objetivos(hablando);
    this.mezclarMirada(dt);
    this.suavizarValores(objetivo, dt);
    if (voz) {
      if ('boca_abierta' in this.valores) this.valores.boca_abierta = voz.abierta;
      if ('boca_o' in this.valores) this.valores.boca_o = voz.o;
    }
    if (clipMueveBoca && 'boca_sonrisa' in this.valores) {
      this.valores.boca_sonrisa = 0;
      bloqueados.delete('boca_sonrisa');
    }

    for (const n of this.nombres) {
      if (bloqueados.has(n)) continue;
      let v = this.valores[n];
      if (clipMueveBoca && n === 'boca_sonrisa') v = 0;
      const info = CLAVE_MIRADA[n];
      if (info) v += mirada[info.clave] * this.mezcla[info.eje];
      this.infl[this.indice[n]] = clamp01(v);
    }
  }

  // ---------- internos ----------

  private avanzarPulso(dt: number): void {
    if (!this.pulso) return;
    this.pulso.restante -= dt;
    if (this.pulso.restante <= 0) this.pulso = null;
  }

  private objetivos(hablando: boolean): Record<string, number> {
    const t: Record<string, number> = {};
    for (const n of this.nombres) t[n] = this.base[n] ?? 0;
    if (this.pulso) {
      for (const o of OJOS_FORMA) t[o] = 0;
      t[this.pulso.morph] = 1;
    }
    if (hablando) for (const b of BOCAS) t[b] = 0;
    // abierta/sonrisa: el que entra espera a que el otro haya bajado
    if (t.boca_abierta > 0 && this.valores.boca_sonrisa > UMBRAL_EXCLUSION) t.boca_abierta = 0;
    if (t.boca_sonrisa > 0 && this.valores.boca_abierta > UMBRAL_EXCLUSION) t.boca_sonrisa = 0;
    return t;
  }

  private mezclarMirada(dt: number): void {
    const manda = (ejes: readonly string[]) => ejes.some((m) => (this.base[m] ?? 0) > 0);
    this.mezcla[0] = suavizar(this.mezcla[0], manda(EJE_H) ? 0 : 1, SUAVIZADO_CARA, dt);
    this.mezcla[1] = suavizar(this.mezcla[1], manda(EJE_V) ? 0 : 1, SUAVIZADO_CARA, dt);
  }

  private suavizarValores(objetivo: Record<string, number>, dt: number): void {
    for (const n of this.nombres) {
      const v = suavizar(this.valores[n], objetivo[n], SUAVIZADO_CARA, dt);
      this.valores[n] = objetivo[n] === 0 && v < CIERRE_A_CERO ? 0 : v;
    }
  }

  /** Morphs que un clip de cara en curso está animando: no se escriben a mano. */
  private morphsBloqueados(): Set<string> {
    const s = new Set<string>();
    for (const [clip, morphs] of this.morphsDeClip) {
      if (this.ctrl.isFaceRunning(clip)) for (const m of morphs) s.add(m);
    }
    return s;
  }

  private parpadear(dt: number): void {
    this.espera -= dt;
    if (this.espera > 0) return;
    this.espera = entre(this.rng, PARPADEO_MIN_S, PARPADEO_MAX_S);
    if (this.puedeParpadear()) this.ctrl.playFace(CLIP_PARPADEO);
  }

  private puedeParpadear(): boolean {
    if (!this.parpadeoAuto || this.pulso) return false;
    if (OJOS_FORMA.some((o) => OJOS_CERRADOS.has(o) && (this.base[o] ?? 0) > 0.3)) return false;
    const mios = new Map(this.morphsDeClip);
    for (const clip of this.clipsCara) {
      if (!this.ctrl.isFaceRunning(clip)) continue;
      if (clip === CLIP_PARPADEO) return false;
      const morphs = mios.get(clip);
      // Hablar_Boca solo mueve la boca: se puede parpadear. Sin datos, otro clip de cara bloquea.
      if (!morphs || morphs.length === 0 || morphs.some((m) => (OJOS_FORMA as readonly string[]).includes(m))) return false;
    }
    return true;
  }
}
