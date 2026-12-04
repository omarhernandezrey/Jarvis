/**
 * Orquesta una emoción completa: cara (FaceController) + gesto aditivo +
 * multiplicador de empuje suavizado. El tiempo avanza solo con `tick(dt)`.
 */
import type { AnimationController } from './animationController';
import { tipoDe } from './contract';
import { definicionEmocion, type EmocionId } from './emotionDefs';
import type { FaceController } from './faceController';
import { clamp01, suavizar } from './mathUtil';

/** Suavizado del empuje (1/s): ~95 % en 0.5 s, sin saltos bruscos en la luz y las partículas. */
export const SUAVIZADO_EMPUJE = 6;

export type EmotionCtrl = Pick<AnimationController, 'fire' | 'hold' | 'release' | 'playFace'>;
export type EmotionFace = Pick<FaceController, 'setEmocion'>;

export interface ExpressOptions {
  /** 0–1: escala los pesos de cara, el del gesto y el empuje. Por defecto 1. */
  intensidad?: number;
  /** Segundos hasta volver a neutra (sin valor: se queda hasta `clear` u otra emoción). */
  duracion?: number;
  /** No lanzar el gesto, solo la cara (p. ej. escucha: curiosidad solo en la cara). */
  soloCara?: boolean;
}

export interface EstadoEmocion {
  id: EmocionId;
  intensidad: number;
  /** Segundos que faltan para que expire, o `null`. */
  restante: number | null;
  empuje: number;
}

export class EmotionController {
  private id: EmocionId = 'neutra';
  private intensidad = 1;
  private restante: number | null = null;
  private gestoMantenido: string | null = null;
  private empujeObjetivo = 1;
  private empujeActual = 1;
  private soloCaraGlobal = false;

  constructor(
    private readonly ctrl: EmotionCtrl,
    private readonly face: EmotionFace,
  ) {}

  express(id: EmocionId, opts: ExpressOptions = {}): void {
    const def = definicionEmocion(id);
    const i = clamp01(opts.intensidad ?? 1);
    this.soltarGesto();
    this.face.setEmocion(id, i);
    if (def.caraClip) this.ctrl.playFace(def.caraClip);

    const peso = clamp01(def.gestoPeso * i);
    if (def.gesto && !opts.soloCara && !this.soloCaraGlobal && peso > 0) {
      if (tipoDe(def.gesto) === 'disparo') this.ctrl.fire(def.gesto, peso);
      else {
        this.ctrl.hold(def.gesto, peso);
        this.gestoMantenido = def.gesto;
      }
    }
    this.id = id;
    this.intensidad = i;
    this.restante = opts.duracion !== undefined && opts.duracion > 0 ? opts.duracion : null;
    this.empujeObjetivo = 1 + (def.empuje - 1) * i;
  }

  /** Vuelve a neutra: suelta el gesto mantenido y el empuje tiende a 1. */
  clear(): void {
    this.soltarGesto();
    this.face.setEmocion('neutra');
    this.id = 'neutra';
    this.intensidad = 1;
    this.restante = null;
    this.empujeObjetivo = 1;
  }

  /** Movimiento reducido o chat abierto: las emociones solo mueven la cara, sin gestos. */
  setSoloCara(activo: boolean): void {
    this.soloCaraGlobal = activo;
    if (activo) this.soltarGesto();
  }

  tick(dt: number): void {
    if (this.restante !== null) {
      this.restante -= dt;
      if (this.restante <= 0) this.clear();
    }
    this.empujeActual = suavizar(this.empujeActual, this.empujeObjetivo, SUAVIZADO_EMPUJE, dt);
  }

  /** Multiplicador de empuje de los propulsores (1 en neutra). */
  empuje(): number {
    return this.empujeActual;
  }

  actual(): EmocionId {
    return this.id;
  }

  estado(): EstadoEmocion {
    return { id: this.id, intensidad: this.intensidad, restante: this.restante, empuje: this.empujeActual };
  }

  private soltarGesto(): void {
    if (this.gestoMantenido) {
      this.ctrl.release(this.gestoMantenido);
      this.gestoMantenido = null;
    }
  }
}
