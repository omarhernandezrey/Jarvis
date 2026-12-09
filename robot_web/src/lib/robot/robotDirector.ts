/**
 * Director: traduce cada transición de la máquina a llamadas sobre el
 * controlador de animación y el de emociones. Sin React ni tiempo propio.
 *
 * | Estado             | Acciones al entrar                                                        |
 * |--------------------|---------------------------------------------------------------------------|
 * | INITIALIZING       | nada (RobotModel arranca en Tablet_Sostener: tablet en la mano izquierda)  |
 * | IDLE               | emoción neutra                                                            |
 * | OBSERVING          | emoción neutra (la mirada de cursor ya está activa)                       |
 * | OBSERVING (viendo) | ver_pantalla en curso: emoción curiosidad + mirada de reposo hacia el escritorio (MIRADA_ESCRITORIO); sin tablet |
 * | CURIOUS            | emoción curiosidad                                                        |
 * | SURPRISED          | emoción sorpresa                                                          |
 * | HAPPY              | emoción felicidad                                                         |
 * | GREETING / GOODBYE | emoción felicidad + playFace('Guino') (la base no cambia)                 |
 * | THINKING           | emoción pensamiento                                                       |
 * | WORKING            | emoción concentración (ejecutando una herramienta; la tablet la saca la guarda de tablet.ts) |
 * | TRANSCRIBING       | hold Gesto_Escuchar (no con chat abierto) + ojos entrecerrados (sueno, solo cara) |
 * | LISTENING          | hold Gesto_Escuchar (no con chat abierto) + curiosidad solo en la cara    |
 * | SPEAKING           | hold Gesto_Hablar (no con chat abierto) + playFace('Hablar_Boca') + neutra |
 * | PLAYFUL            | emoción coqueteria                                                        |
 * | SLEEPY             | emoción sueno (4 s); con `dormido` (descanso) emoción dormido: ojos cerrados + Gesto_Sueno + base a ritmo lento |
 * | SAD                | emoción tristeza con intensidad 0.5                                       |
 * | PRESENTING_TABLET  | según `secuencia.fase` (ver abajo) + cara neutra                          |
 * | INTERACTING        | cara neutra; si la tablet no estaba presentada, la presenta               |
 *
 * PRESENTING_TABLET por fase (cada fase es una entrada nueva):
 *   presentar -> playBase('Tablet_Presentar') (encadena Tablet_Conversar)
 *   zoom, ocultar, alejar -> nada (solo cámara y UI)
 *   retirar   -> playBase('Tablet_Retirar') (encadena Tablet_Sostener, el reposo)
 * Sin secuencia (entrada manual del lab) se presenta con Tablet_Presentar.
 * En reposo el robot sostiene la tablet con una mano y de vez en cuando la toca (Tablet_Sostener).
 * `tabletPresentada` (a dos manos) es true desde `presentar` hasta `retirar`. Cancelar en
 * SURPRISED/HAPPY no toca la tablet (sigue en una mano).
 * Con secuencia en curso o chat abierto (y con reducir) la mirada no sigue al cursor
 * (mira al frente) y el scroll no mueve al robot; al volver al reposo se restauran.
 *
 * Quietud en el chat: con `chatAbierto` LISTENING y SPEAKING no mantienen gestos de cuerpo (y
 * abrir el chat suelta los que hubiera); solo se anima la cara (Hablar_Boca y parpadeo).
 * Al salir: LISTENING suelta Gesto_Escuchar; SPEAKING suelta Gesto_Hablar y para Hablar_Boca.
 * Movimiento reducido: sin fases; el chat abierto corta a Tablet_Conversar y cerrar corta a
 * Tablet_Sostener, sin gestos, sin movimiento por scroll ni mirada; la cara sigue funcionando.
 */
import type { AnimationController } from './animationController';
import type { EmotionController } from './emotionController';
import type { GazeController } from './gazeController';
import type { Idle } from './idle';
import type { MovementController } from './movementController';
import { enSecuencia, type MachineState, type RobotEstado } from './robotMachine';

export type DirectorCtrl = Pick<AnimationController, 'playBase' | 'hold' | 'release' | 'releaseDisparos' | 'playFace' | 'stopFace' | 'baseActiva'> &
  /** Solo el descanso las usa: opcionales para no obligar a los dobles de otras pruebas. */
  Partial<Pick<AnimationController, 'fire' | 'setRitmoBase'>>;

/** Estados en los que el robot mantiene el Gesto_Escuchar. */
const ESCUCHANDO: ReadonlySet<RobotEstado> = new Set(['LISTENING', 'TRANSCRIBING']);

/**
 * Hacia dónde mira el robot mientras observa la pantalla (-1..1; x + = derecha, y + = abajo). La ventana
 * vive en la esquina inferior derecha del monitor (`ventana._colocar_en_esquina`), así que el escritorio
 * queda hacia arriba y a la izquierda: la cabeza gira a ese lado, hacia fuera de la ventana.
 */
export const MIRADA_ESCRITORIO = { x: -0.85, y: -0.35 } as const;

export interface DirectorDeps {
  ctrl: DirectorCtrl;
  emotion: Pick<EmotionController, 'express' | 'clear' | 'setSoloCara'>;
  gaze: Pick<GazeController, 'setEnabled'> & Partial<Pick<GazeController, 'setReposo' | 'clearReposo'>>;
  movement?: Pick<MovementController, 'setEnabled'>;
  idle?: Pick<Idle, 'interrumpir'>;
  /** Hacia dónde mira al observar la pantalla (la calcula Python desde la posición real de la ventana). Sin ella o inválida: `MIRADA_ESCRITORIO`. */
  miradaEscritorio?: () => { x: number; y: number } | null | undefined;
}

export interface RobotDirector {
  alCambiar(previo: MachineState, actual: MachineState): void;
}

const REPOSO: ReadonlySet<RobotEstado> = new Set(['IDLE', 'OBSERVING']);
/** Velocidad de la base (flotación) mientras el robot descansa. */
export const RITMO_DORMIDO = 0.5;

export function createRobotDirector(deps: DirectorDeps): RobotDirector {
  const { ctrl, emotion, gaze, movement, idle, miradaEscritorio } = deps;
  let tabletPresentada = false;
  /** Mirada y movimiento por scroll bloqueados (secuencia, chat abierto o reducir). */
  let controlesBloqueados = false;
  /** Emociones solo en la cara (reducir o chat abierto): sin gestos de cuerpo. */
  let soloCara = false;

  const BASES_PRESENTADA: ReadonlySet<string> = new Set(['Tablet_Presentar', 'Tablet_Conversar']);
  const estaPresentada = () => tabletPresentada || (ctrl.baseActiva !== null && BASES_PRESENTADA.has(ctrl.baseActiva));

  const presentar = () => {
    ctrl.playBase('Tablet_Presentar');
    tabletPresentada = true;
  };

  function sincronizarControles(m: MachineState): void {
    // Con el chat abierto el cuerpo queda quieto: se sueltan los gestos de conversación en curso.
    if (m.chatAbierto) soltarGestosPropios();
    // Las emociones (p. ej. «pensar» al recibir un mensaje) siguen en la cara, no en el cuerpo.
    const cara = m.reducir || m.chatAbierto;
    if (cara !== soloCara) {
      soloCara = cara;
      emotion.setSoloCara(cara);
    }
    // Dormido tampoco mira al cursor: la cabeza no sigue al ratón con los ojos cerrados.
    const bloquear = m.reducir || m.secuencia !== null || m.chatAbierto || m.dormido;
    if (bloquear === controlesBloqueados) return;
    controlesBloqueados = bloquear;
    gaze.setEnabled(!bloquear);
    movement?.setEnabled(!bloquear);
  }

  function soltarGestosPropios(): void {
    ctrl.release('Gesto_Escuchar');
    ctrl.release('Gesto_Hablar');
  }

  /** Fundido corto (s) con el que se retiran los disparos en vuelo al activar reducir. */
  const FUNDIDO_REDUCIR_S = 0.2;
  function pararDisparos(): void {
    ctrl.releaseDisparos(FUNDIDO_REDUCIR_S);
  }

  /** Corte directo a una base (sin fundido) si no es ya la activa. */
  function cortarA(base: string): void {
    if (ctrl.baseActiva !== base) ctrl.playBase(base, 0);
  }

  function aplicarReduccion(actual: MachineState): void {
    if (!actual.reducir) return;
    idle?.interrumpir();
    soltarGestosPropios();
    pararDisparos();
    emotion.clear();
    tabletPresentada = actual.chatAbierto;
    cortarA(actual.chatAbierto ? 'Tablet_Conversar' : 'Tablet_Sostener');
  }

  /** Fin del descanso (cualquiera que sea la causa): ritmo normal y un empujón de propulsores. */
  function despertar(actual: MachineState): void {
    ctrl.setRitmoBase?.(1);
    // Superpuesto (aditivo): no retrasa la escucha ni el chat. Sin él con movimiento reducido o chat abierto.
    if (!actual.reducir && !actual.chatAbierto) ctrl.fire?.('Propulsion_Inicio');
  }

  /** Estados de conversación, incluida la observación por visión (que cuenta como tal con el chat abierto). */
  const conversando = (m: MachineState): boolean => enSecuencia(m.estado) || m.viendo;

  function salir(previo: RobotEstado, siguiente: RobotEstado, reducido: boolean, antes: boolean, ahora: boolean): void {
    // LISTENING <-> TRANSCRIBING comparten el Gesto_Escuchar: solo se suelta al salir del par.
    if (ESCUCHANDO.has(previo) && !ESCUCHANDO.has(siguiente)) ctrl.release('Gesto_Escuchar');
    if (previo === 'SPEAKING' && siguiente !== 'SPEAKING') {
      ctrl.release('Gesto_Hablar');
      ctrl.stopFace('Hablar_Boca');
    }
    // Respaldo: se sale de la interacción con la tablet presentada sin haber pasado por retirar.
    if (antes && !ahora && estaPresentada()) {
      tabletPresentada = false;
      if (reducido) cortarA('Tablet_Sostener');
      else ctrl.playBase('Tablet_Retirar');
    }
  }

  /** ver_pantalla: cara de atención y mirada hacia el escritorio (no con chat abierto ni reducir: cuerpo quieto). */
  function observarPantalla(actual: MachineState): void {
    // Antes de fijar la mirada: una micro-acción de reposo en curso (mirar la tablet) la borraría al cortarse.
    idle?.interrumpir();
    if (!actual.reducir && !actual.chatAbierto) {
      const m = miradaEscritorio?.();
      const valida = m && Number.isFinite(m.x) && Number.isFinite(m.y) ? m : MIRADA_ESCRITORIO;
      gaze.setReposo?.(valida.x, valida.y);
    }
    emotion.express('curiosidad');
  }

  /** PRESENTING_TABLET: la acción depende de la fase de la secuencia. */
  function entrarPresentando(actual: MachineState): void {
    if (actual.reducir) return;
    switch (actual.secuencia?.fase) {
      case 'presentar':
        presentar();
        return;
      case 'retirar':
        ctrl.playBase('Tablet_Retirar');
        tabletPresentada = false;
        return;
      case undefined:
        if (!estaPresentada()) presentar();
        return;
      default: // zoom, ocultar, alejar: solo cámara y UI
        return;
    }
  }

  function entrar(estado: RobotEstado, actual: MachineState, previo: RobotEstado): void {
    const reducido = actual.reducir;
    const yaEscuchaba = ESCUCHANDO.has(previo);
    switch (estado) {
      case 'OBSERVING':
        if (actual.viendo) return observarPantalla(actual);
        return emotion.express('neutra');
      case 'IDLE':
        return emotion.express('neutra');
      case 'CURIOUS':
        return emotion.express('curiosidad');
      case 'SURPRISED':
        return emotion.express('sorpresa');
      case 'HAPPY':
        return emotion.express('felicidad');
      case 'GREETING':
      case 'GOODBYE':
        emotion.express('felicidad');
        return ctrl.playFace('Guino');
      case 'THINKING':
        return emotion.express('pensamiento');
      case 'WORKING':
        return emotion.express('concentracion');
      case 'TRANSCRIBING':
        // Sigue «oyendo» (Gesto_Escuchar mantenido, como en LISTENING) pero con los ojos entrecerrados.
        if (!reducido && !actual.chatAbierto && !yaEscuchaba) ctrl.hold('Gesto_Escuchar');
        return emotion.express('sueno', { soloCara: true });
      case 'LISTENING':
        if (!reducido && !actual.chatAbierto && !yaEscuchaba) ctrl.hold('Gesto_Escuchar');
        return emotion.express('curiosidad', { soloCara: true });
      case 'SPEAKING':
        if (!reducido && !actual.chatAbierto) ctrl.hold('Gesto_Hablar');
        ctrl.playFace('Hablar_Boca');
        return emotion.express('neutra');
      case 'PLAYFUL':
        return emotion.express('coqueteria');
      case 'SLEEPY':
        if (!actual.dormido) return emotion.express('sueno');
        ctrl.setRitmoBase?.(RITMO_DORMIDO);
        return emotion.express('dormido');
      case 'SAD':
        return emotion.express('tristeza', { intensidad: 0.5 });
      case 'PRESENTING_TABLET':
        entrarPresentando(actual);
        return emotion.express('neutra');
      case 'INTERACTING':
        if (!estaPresentada()) {
          if (reducido) {
            cortarA('Tablet_Conversar');
            tabletPresentada = true;
          } else presentar();
        }
        return emotion.express('neutra');
      case 'INITIALIZING':
        return;
    }
  }

  return {
    alCambiar(previo, actual) {
      sincronizarControles(actual);
      if (actual.reducir !== previo.reducir) aplicarReduccion(actual);
      if (actual.entrada === previo.entrada) return;
      if (!REPOSO.has(actual.estado)) idle?.interrumpir();
      if (previo.viendo && !(actual.viendo && actual.estado === 'OBSERVING')) gaze.clearReposo?.();
      salir(previo.estado, actual.estado, actual.reducir, conversando(previo), conversando(actual));
      if (previo.dormido && !actual.dormido) despertar(actual);
      entrar(actual.estado, actual, previo.estado);
    },
  };
}
