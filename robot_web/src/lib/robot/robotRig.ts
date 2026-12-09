/**
 * Ensambla todos los controladores del robot sobre una escena ya cargada y los
 * conecta al bucle por fotograma. Sin React: lo usa `RobotModel` y los tests.
 *
 * Orden en cada fotograma (ver frameLoop): máquina -> idle -> movimiento ->
 * emoción -> mirada -> cara (onMorphs) -> mixer -> cabeza y empuje (onRetoques).
 */
import type { Object3D } from 'three';
import { AnimationController } from './animationController';
import type { ClipsPreparados } from './clipPrep';
import { contrato, type Contrato } from './contract';
import { createRobotDirector } from './robotDirector';
import { EmotionController } from './emotionController';
import { FaceController, type CaraMalla } from './faceController';
import { createFrameLoop } from './frameLoop';
import { GazeController } from './gazeController';
import { Idle } from './idle';
import { clamp, type Rng } from './mathUtil';
import { MovementController } from './movementController';
import { RobotMachine, type RobotEvent } from './robotMachine';

export interface RigOptions {
  escena: Object3D;
  preparados: Pick<ClipsPreparados, 'clips' | 'morphsDeClip'>;
  cara: CaraMalla;
  cabeza: Object3D;
  /** En el orden del contrato: el primero es el canal de empuje. */
  propulsores: readonly Object3D[];
  rng?: Rng;
  contrato?: Contrato;
  /** Movimiento reducido desde el arranque: la base nace en Tablet_Sostener. */
  reducir?: boolean;
  /** Hacia dónde mira al observar la pantalla (lo calcula Python); sin valor, la constante del director. */
  miradaEscritorio?: () => { x: number; y: number } | null | undefined;
}

export interface RobotRig {
  ctrl: AnimationController;
  face: FaceController;
  gaze: GazeController;
  emotion: EmotionController;
  movement: MovementController;
  machine: RobotMachine;
  idle: Idle;
  /** Avanza un fotograma y devuelve el empuje final (clip x emoción). */
  step(dt: number): number;
  dispatch(ev: RobotEvent): void;
  dispose(): void;
}

export function createRobotRig(opts: RigOptions): RobotRig {
  const { escena, preparados, cara, cabeza, propulsores } = opts;
  const rng = opts.rng ?? Math.random;
  const ctrl = new AnimationController(escena, preparados, opts.contrato ?? contrato);
  const machine = new RobotMachine();
  const face = new FaceController({ ctrl, cara, morphsDeClip: preparados.morphsDeClip, rng });
  const gaze = new GazeController();
  const emotion = new EmotionController(ctrl, face);
  const movement = new MovementController({ ctrl, onBrusco: () => {
      // Solo se arma el enfriamiento local si la máquina aceptó la sorpresa.
      const previo = machine.state.entrada;
      machine.dispatch({ tipo: 'SCROLL_BRUSCO' });
      return machine.state.estado === 'SURPRISED' && machine.state.entrada !== previo;
    } });
  const idle = new Idle({ ctrl, gaze, rng });
  const director = createRobotDirector({ ctrl, emotion, gaze, movement, idle, miradaEscritorio: opts.miradaEscritorio });
  const desuscribir = machine.subscribe((previo, actual) => director.alCambiar(previo, actual));

  // Reducir inicial: RobotModel deja la base en Tablet_Sostener y el primer fotograma despacha LISTO.
  if (opts.reducir) machine.dispatch({ tipo: 'REDUCIR_MOVIMIENTO', activo: true });

  let cursorPrevio = false;
  const loop = createFrameLoop({
    controller: ctrl,
    cabeza,
    propulsores,
    onMorphs: (dt) => {
      // Tablet_Sostener activo (tablet en la mano) = robot listo.
      if (machine.state.estado === 'INITIALIZING' && ctrl.baseActiva === 'Tablet_Sostener') {
        machine.dispatch({ tipo: 'LISTO' });
      }
      machine.tick(dt);
      idle.tick(dt, machine.state.estado, machine.state.reducir || machine.state.viendo);
      movement.tick(dt);
      emotion.tick(dt);
      gaze.tick(dt);
      const cursor = gaze.cursorActivo();
      if (cursor !== cursorPrevio) {
        cursorPrevio = cursor;
        machine.dispatch({ tipo: cursor ? 'CURSOR_ACTIVO' : 'CURSOR_INACTIVO' });
      }
      face.apply(dt, gaze.eyeWeights());
    },
    onRetoques: (_dt, empuje) => {
      gaze.applyHead(cabeza);
      // Con el chat abierto el empuje queda fijo en 1: el cuerpo no se mueve mientras se lee.
      const k = machine.state.chatAbierto ? 1 : emotion.empuje();
      for (const p of propulsores) p.scale.multiplyScalar(k);
      return empuje * k;
    },
  });

  return {
    ctrl,
    face,
    gaze,
    emotion,
    movement,
    machine,
    idle,
    step: (dt) => loop.step(Number.isFinite(dt) ? clamp(dt, 0, 0.1) : 0),
    dispatch: (ev) => machine.dispatch(ev),
    dispose: () => {
      desuscribir();
      ctrl.dispose();
    },
  };
}
