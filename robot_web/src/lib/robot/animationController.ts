/**
 * Controlador de animación de Robotcito: UN solo AnimationMixer.
 * Porta la lógica verificada de `export/visor.html` (reproducir, lanzar, soltar,
 * pesoMovimiento, caraClip) con las reglas del contrato:
 *  - un clip aditivo nunca se reproduce como base;
 *  - nunca hay dos bases con peso fuera del fundido;
 *  - con una base de dos manos se usa la variante `@sinBrazo` de los aditivos.
 */
import {
  type AnimationAction,
  type AnimationClip,
  AnimationMixer,
  LoopOnce,
  LoopRepeat,
  type Object3D,
} from 'three';
import { type Contrato, capaDe, tipoDe } from './contract';
import { nombreBase, nombreSinBrazo } from './clipPrep';
import type { ClipsPreparados } from './clipPrep';

const FUNDIDO_BASE = 0.25;
const FUNDIDO_SALIDA = 0.3;
/** Disparos que terminan "apagados" y no se retiran solos: los retira el siguiente (`Propulsion_Inicio`). */
const SE_QUEDAN_AL_TERMINAR: ReadonlySet<string> = new Set(['Propulsion_Fin']);
/**
 * Bases de una mano en las que el brazo derecho manipula la tablet (el reposo la toca con el
 * índice): igual que las de dos manos, los aditivos no deben tocar ese brazo.
 */
const BASES_BRAZO_DERECHO: ReadonlySet<string> = new Set(['Tablet_Sostener']);

export interface ControllerEvents {
  /** Una base `una_vez` llegó a su final (antes de encadenar con `siguiente`). */
  onBaseFinished?: (clip: string) => void;
}

export interface ActionSnapshot {
  clip: string;
  capa: string;
  peso: number;
  tiempo: number;
  /** Usa la variante sin brazo derecho. */
  sinBrazo: boolean;
}

export interface ControllerSnapshot {
  base: string | null;
  manoOcupada: boolean;
  tiempo: number;
  acciones: ActionSnapshot[];
}

const clamp01 = (n: number) => Math.min(1, Math.max(0, n));

export class AnimationController {
  readonly mixer: AnimationMixer;
  private readonly acciones = new Map<string, AnimationAction>();
  /** Aditivos en curso: nombre lógico del clip -> acción (normal o @sinBrazo). */
  private readonly activos = new Map<string, AnimationAction>();
  /** Acciones en fundido de salida: se detienen cuando se agota su tiempo. */
  private readonly saliendo = new Map<AnimationAction, number>();
  /** Clips de cara de una sola vez que acabaron en este fotograma: se sueltan tras el mixer. */
  private readonly caraTerminada = new Set<AnimationAction>();
  private base: AnimationAction | null = null;
  private baseNombre: string | null = null;
  private disposed = false;
  private readonly alTerminar: (e: { action: AnimationAction }) => void;

  constructor(
    private readonly root: Object3D,
    preparados: Pick<ClipsPreparados, 'clips'> | ReadonlyMap<string, AnimationClip>,
    private readonly contrato: Contrato,
    private readonly eventos: ControllerEvents = {},
  ) {
    this.mixer = new AnimationMixer(root);
    const clips = 'clips' in preparados ? preparados.clips : preparados;
    for (const [nombre, clip] of clips) this.acciones.set(nombre, this.mixer.clipAction(clip));
    this.alTerminar = (e) => this.manejarFin(e.action);
    this.mixer.addEventListener('finished', this.alTerminar as never);
  }

  // ---------- consultas ----------

  get baseActiva(): string | null {
    return this.baseNombre;
  }

  /**
   * El brazo derecho está ocupado con la tablet (presentándola a dos manos o tocándola en el
   * reposo de Tablet_Sostener): los aditivos usan la variante sin brazo.
   */
  get manoOcupada(): boolean {
    const base = this.baseNombre;
    return base !== null && (this.contrato.bases_dos_manos.includes(base) || BASES_BRAZO_DERECHO.has(base));
  }

  isActive(clip: string): boolean {
    return this.activos.has(clip);
  }

  isFaceRunning(clip: string): boolean {
    return this.acciones.get(clip)?.isRunning() ?? false;
  }

  snapshot(): ControllerSnapshot {
    const acciones: ActionSnapshot[] = [];
    for (const [nombre, accion] of this.acciones) {
      if (!accion.isScheduled() || accion.getEffectiveWeight() <= 0) continue;
      const clip = nombreBase(nombre);
      acciones.push({
        clip,
        capa: capaDe(clip, this.contrato),
        peso: accion.getEffectiveWeight(),
        tiempo: accion.time,
        sinBrazo: nombre !== clip,
      });
    }
    return { base: this.baseNombre, manoOcupada: this.manoOcupada, tiempo: this.mixer.time, acciones };
  }

  // ---------- capa base ----------

  /** Solo clips de la capa base. `una_vez` se reproduce con LoopOnce+clamp y encadena `siguiente`. */
  playBase(nombre: string, fundido: number = FUNDIDO_BASE): void {
    this.assertVivo();
    if (capaDe(nombre, this.contrato) !== 'base') {
      throw new Error(`"${nombre}" no es un clip base (capa ${capaDe(nombre, this.contrato)}): un aditivo nunca se reproduce como base`);
    }
    const accion = this.accion(nombre);
    // Garantía: solo la base saliente puede seguir con peso; cualquier fundido anterior se corta.
    for (const [a] of this.saliendo) {
      if (a !== this.base && this.esBase(a)) this.cortar(a);
    }
    const saliente = this.base;
    accion.reset();
    accion.timeScale = 1; // el ritmo lento del descanso no se hereda a la base siguiente
    accion.setLoop(tipoDe(nombre, this.contrato) === 'bucle' ? LoopRepeat : LoopOnce, Infinity);
    accion.clampWhenFinished = true;
    accion.play();
    if (saliente && saliente !== accion) {
      if (fundido > 0) {
        accion.crossFadeFrom(saliente, fundido, false);
        this.saliendo.set(saliente, fundido);
      } else {
        this.cortar(saliente);
      }
    }
    this.base = accion;
    this.baseNombre = nombre;
    this.sincronizarVariantes();
  }

  /** Velocidad de la base en curso (1 = normal, <1 = más lenta): la flotación del descanso. Se acota a 0.1..2. */
  setRitmoBase(escala: number): void {
    this.assertVivo();
    if (this.base && Number.isFinite(escala)) this.base.timeScale = Math.min(Math.max(escala, 0.1), 2);
  }

  // ---------- capas aditivas ----------

  /** Disparo (movimiento o gesto): empieza y acaba neutro; se retira solo. */
  fire(nombre: string, peso = 1): void {
    this.assertVivo();
    this.validarAditivo(nombre, ['disparo']);
    this.lanzar(nombre, peso);
  }

  /** `mantener` o `bucle` aditivo: entra en pose y se queda hasta `release`. */
  hold(nombre: string, peso = 1): void {
    this.assertVivo();
    this.validarAditivo(nombre, ['mantener', 'bucle']);
    this.lanzar(nombre, peso);
  }

  release(nombre: string, fundido: number = FUNDIDO_SALIDA): void {
    this.assertVivo();
    const accion = this.activos.get(nombre);
    if (!accion) return;
    this.activos.delete(nombre);
    if (fundido <= 0) {
      this.cortar(accion);
      return;
    }
    accion.fadeOut(fundido);
    this.saliendo.set(accion, fundido);
  }

  /** Retira con fundido todos los aditivos de tipo `disparo` en vuelo (p. ej. al activar reducir movimiento). */
  releaseDisparos(fundido: number = FUNDIDO_SALIDA): void {
    this.assertVivo();
    for (const nombre of [...this.activos.keys()]) {
      if (tipoDe(nombre, this.contrato) === 'disparo') this.release(nombre, fundido);
    }
  }

  /** Cambia el peso de un aditivo en curso (0 = lo retira sin fundido). */
  setWeight(nombre: string, peso: number): void {
    this.assertVivo();
    this.validarAditivo(nombre, ['mantener', 'bucle']);
    const w = clamp01(peso);
    if (w <= 0) return this.release(nombre, 0);
    const accion = this.activos.get(nombre);
    if (accion) accion.setEffectiveWeight(w);
    else this.lanzar(nombre, w);
  }

  /** Peso 0–1 de un `Mover_*`: en la web sigue a la velocidad de scroll o desplazamiento. */
  setMoveWeight(nombre: string, peso: number): void {
    if (capaDe(nombre, this.contrato) !== 'movimiento' || tipoDe(nombre, this.contrato) !== 'mantener') {
      throw new Error(`"${nombre}" no es un clip de movimiento de tipo mantener`);
    }
    this.setWeight(nombre, peso);
  }

  // ---------- cara ----------

  playFace(nombre: string): void {
    this.assertVivo();
    if (capaDe(nombre, this.contrato) !== 'cara') throw new Error(`"${nombre}" no es un clip de cara`);
    const accion = this.accion(nombre);
    this.caraTerminada.delete(accion);
    accion.stop();
    accion.reset();
    accion.setLoop(tipoDe(nombre, this.contrato) === 'bucle' ? LoopRepeat : LoopOnce, Infinity);
    accion.clampWhenFinished = true;
    accion.play();
  }

  stopFace(nombre: string): void {
    this.assertVivo();
    if (capaDe(nombre, this.contrato) !== 'cara') throw new Error(`"${nombre}" no es un clip de cara`);
    this.accion(nombre).stop();
  }

  // ---------- ciclo de vida ----------

  update(dt: number): void {
    if (this.disposed) return;
    this.mixer.update(dt);
    // Un clip de cara no-bucle queda clamped en su último fotograma: seguiría escribiendo sus morphs
    // (y `isFaceRunning` bloquearía a la emoción/parpadeo). Se suelta fuera del bucle del mixer.
    for (const accion of this.caraTerminada) accion.stop();
    this.caraTerminada.clear();
    for (const [accion, restante] of this.saliendo) {
      const r = restante - dt;
      if (r <= 0) this.cortar(accion);
      else this.saliendo.set(accion, r);
    }
  }

  dispose(): void {
    if (this.disposed) return;
    this.disposed = true;
    this.mixer.removeEventListener('finished', this.alTerminar as never);
    this.mixer.stopAllAction();
    this.mixer.uncacheRoot(this.root);
    this.activos.clear();
    this.saliendo.clear();
    this.caraTerminada.clear();
    this.acciones.clear();
    this.base = null;
    this.baseNombre = null;
  }

  // ---------- internos ----------

  private assertVivo(): void {
    if (this.disposed) throw new Error('AnimationController ya fue liberado (dispose)');
  }

  private accion(nombre: string): AnimationAction {
    const a = this.acciones.get(nombre);
    if (!a) throw new Error(`Clip "${nombre}" no está cargado en el controlador`);
    return a;
  }

  private esBase(accion: AnimationAction): boolean {
    return this.contrato.clips[nombreBase(accion.getClip().name)]?.capa === 'base';
  }

  private validarAditivo(nombre: string, tipos: string[]): void {
    const capa = capaDe(nombre, this.contrato);
    if (capa !== 'movimiento' && capa !== 'gesto') throw new Error(`"${nombre}" no es un clip aditivo (capa ${capa})`);
    const tipo = tipoDe(nombre, this.contrato);
    if (!tipos.includes(tipo)) throw new Error(`"${nombre}" es de tipo ${tipo}; aquí solo se admite ${tipos.join(' o ')}`);
  }

  private variante(nombre: string): AnimationAction {
    return this.accion(this.manoOcupada ? nombreSinBrazo(nombre) : nombre);
  }

  /** Detiene la acción y la saca de cualquier registro de fundido. */
  private cortar(accion: AnimationAction): void {
    this.saliendo.delete(accion);
    accion.stop();
  }

  private lanzar(nombre: string, peso: number): void {
    const previa = this.activos.get(nombre);
    if (previa) this.cortar(previa);
    if (nombre === 'Propulsion_Inicio' && this.activos.has('Propulsion_Fin')) this.release('Propulsion_Fin', 0);
    const accion = this.variante(nombre);
    this.cortar(accion);
    accion.reset();
    accion.setLoop(tipoDe(nombre, this.contrato) === 'bucle' ? LoopRepeat : LoopOnce, Infinity);
    accion.clampWhenFinished = true;
    accion.setEffectiveWeight(clamp01(peso));
    accion.play();
    this.activos.set(nombre, accion);
  }

  /** Al cambiar de base, pasa los aditivos en curso a la variante con o sin brazo derecho. */
  private sincronizarVariantes(): void {
    for (const [nombre, accion] of this.activos) {
      const nueva = this.variante(nombre);
      if (nueva === accion) continue;
      this.cortar(nueva);
      nueva.reset();
      nueva.setLoop(accion.loop, Infinity);
      nueva.clampWhenFinished = true;
      nueva.time = accion.time;
      nueva.setEffectiveWeight(accion.getEffectiveWeight());
      nueva.play();
      this.cortar(accion);
      this.activos.set(nombre, nueva);
    }
  }

  private manejarFin(accion: AnimationAction): void {
    const nombre = nombreBase(accion.getClip().name);
    if (accion === this.base) {
      this.eventos.onBaseFinished?.(nombre);
      const siguiente = this.contrato.siguiente[nombre];
      if (siguiente && accion === this.base) this.playBase(siguiente, 0);
      return;
    }
    if (capaDe(nombre, this.contrato) === 'cara' && tipoDe(nombre, this.contrato) !== 'bucle') {
      this.caraTerminada.add(accion);
      return;
    }
    // Un disparo acaba neutro: se retira sin fundido.
    if (
      this.activos.get(nombre) === accion &&
      tipoDe(nombre, this.contrato) === 'disparo' &&
      !SE_QUEDAN_AL_TERMINAR.has(nombre)
    ) {
      this.release(nombre, 0);
    }
  }
}
