/**
 * Emoción que Python manda por el puente (`emocion(nombre, intensidad)`): la traduce al evento
 * EMOCION de la máquina del robot y al gesto (`Gesto_*`) y la cara del contrato.
 * Sin three ni DOM: se prueba con node --test.
 *
 * La emoción de una respuesta suele llegar mientras el robot piensa, y la máquina ignora EMOCION
 * (prioridad 3) durante la conversación (prioridad 4). Por eso aquí:
 *  - pensando o trabajando (WORKING), en la secuencia de la tablet o arrancando: se GUARDA y se aplica al empezar a
 *    hablar o al volver al reposo;
 *  - hablando: gesto y cara encima del gesto de hablar, sin tocar la máquina;
 *  - en reposo: evento EMOCION (si la emoción tiene estado propio) y gesto con su intensidad;
 *  - al volver a escuchar o a pensar (turno nuevo) se descarta.
 * Con el chat abierto o movimiento reducido el `EmotionController` ya está en «solo cara»: la
 * emoción se ve en la cara y el cuerpo sigue quieto (decisión de diseño de la tablet, no se fuerza).
 */
import { contrato, tipoDe, type EmocionName } from './lib/robot/contract';
import type { ExpressOptions } from './lib/robot/emotionController';
import {
  DURACION_ESTADO,
  type EstadoEmocion,
  type MachineState,
  type RobotEstado,
  type RobotEvent,
} from './lib/robot/robotMachine';

/** Las emociones que Python puede pedir: las del contrato (no las compuestas ni `neutra`). */
export const EMOCIONES = Object.keys(contrato.emociones) as EmocionName[];

export function esEmocionDeContrato(v: unknown): v is EmocionName {
  return typeof v === 'string' && Object.prototype.hasOwnProperty.call(contrato.emociones, v);
}

/** Emociones con estado propio en la máquina; el resto solo son gesto + cara. */
export const ESTADO_DE_EMOCION: Readonly<Partial<Record<EmocionName, EstadoEmocion>>> = {
  felicidad: 'HAPPY',
  sorpresa: 'SURPRISED',
  tristeza: 'SAD',
  sueno: 'SLEEPY',
  coqueteria: 'PLAYFUL',
};

/** Segundos que se sostiene una emoción sin estado propio (o aplicada mientras habla). */
export const DURACION_EMOCION_S = 2.5;
/** Segundos que una emoción guardada espera a poder mostrarse antes de descartarse. */
export const ESPERA_MAXIMA_S = 30;

const ESPERAR: ReadonlySet<RobotEstado> = new Set(['INITIALIZING', 'TRANSCRIBING', 'THINKING', 'WORKING', 'PRESENTING_TABLET']);
const TURNO_NUEVO: ReadonlySet<RobotEstado> = new Set(['LISTENING', 'THINKING']);
const REPOSO: ReadonlySet<RobotEstado> = new Set(['IDLE', 'OBSERVING', 'CURIOUS']);

export interface RigDeEmocion {
  dispatch(ev: RobotEvent): void;
  emotion: { express(id: EmocionName, opts?: ExpressOptions): void };
  machine: {
    readonly state: Pick<MachineState, 'estado' | 'entrada'>;
    subscribe(fn: (previo: MachineState, actual: MachineState) => void): () => void;
  };
}

export interface EmocionPuente {
  /** Emoción ya validada por el puente. */
  poner(nombre: EmocionName, intensidad: number): void;
  tick(dt: number): void;
  /** Para los tests y el diagnóstico. */
  estado(): { pendiente: EmocionName | null; activa: EmocionName | null; restante: number };
  dispose(): void;
}

interface Pedido {
  nombre: EmocionName;
  intensidad: number;
  restante: number;
}

export function crearEmocionPuente(rig: RigDeEmocion): EmocionPuente {
  let pendiente: Pedido | null = null;
  /** Emoción que sostiene este módulo (la máquina no la conoce) y segundos que le quedan. */
  let activa: Pedido | null = null;
  /** Mientras se aplica, los cambios de la máquina que provoca el propio EMOCION no cuentan. */
  let aplicando = false;

  const esDisparo = (nombre: EmocionName): boolean => {
    const gesto = contrato.emociones[nombre]?.gesto;
    return gesto ? tipoDe(gesto) === 'disparo' : true;
  };

  function aplicar(p: Pedido): void {
    pendiente = null;
    activa = null;
    const destino = ESTADO_DE_EMOCION[p.nombre];
    let aceptada = false;
    if (destino && REPOSO.has(rig.machine.state.estado)) {
      aplicando = true;
      const antes = rig.machine.state.entrada;
      rig.dispatch({ tipo: 'EMOCION', estado: destino });
      aplicando = false;
      aceptada = rig.machine.state.estado === destino && rig.machine.state.entrada !== antes;
    }
    if (aceptada) {
      // La máquina marca la duración (al expirar vuelve al reposo y la cara a neutra). El director
      // ya lanzó el gesto; aquí se repite con la intensidad pedida.
      rig.emotion.express(p.nombre, { intensidad: p.intensidad });
      activa = { ...p, restante: DURACION_ESTADO[destino as RobotEstado] ?? DURACION_EMOCION_S };
      return;
    }
    rig.emotion.express(p.nombre, { intensidad: p.intensidad, duracion: DURACION_EMOCION_S });
    activa = { ...p, restante: DURACION_EMOCION_S };
  }

  function intentar(): void {
    if (pendiente && !ESPERAR.has(rig.machine.state.estado) && rig.machine.state.estado !== 'LISTENING') {
      aplicar(pendiente);
    }
  }

  const desuscribir = rig.machine.subscribe((previo, actual) => {
    if (aplicando) return;
    const mismo = actual.estado === previo.estado;
    // Pensar/escuchar se reenvían cada pocos segundos (vigilante): eso no es un turno nuevo.
    if (mismo && TURNO_NUEVO.has(actual.estado)) return;
    if (TURNO_NUEVO.has(actual.estado)) {
      // El usuario vuelve a hablar o Jarvis piensa otra respuesta: la emoción anterior ya no toca.
      pendiente = null;
      activa = null;
      return;
    }
    if (pendiente) {
      intentar();
      return;
    }
    // El director pone la cara neutra al entrar en cada estado: si la emoción sigue vigente
    // (p. ej. llegó en reposo y enseguida empezó a hablar) se repone. El gesto de disparo ya
    // está en vuelo y no se relanza; uno mantenido sí, porque el director lo soltó.
    const estadoPropio = ESTADO_DE_EMOCION[activa?.nombre as EmocionName];
    if (activa && activa.restante > 0.2 && actual.estado !== estadoPropio && !ESPERAR.has(actual.estado)) {
      // Salió de su propio estado (HAPPY -> IDLE): la máquina la dio por terminada.
      if (estadoPropio && previo.estado === estadoPropio && REPOSO.has(actual.estado)) {
        activa = null;
        return;
      }
      rig.emotion.express(activa.nombre, {
        intensidad: activa.intensidad,
        duracion: activa.restante,
        soloCara: esDisparo(activa.nombre),
      });
    }
  });

  return {
    poner(nombre, intensidad) {
      pendiente = { nombre, intensidad, restante: ESPERA_MAXIMA_S };
      intentar();
    },
    tick(dt) {
      if (!(dt > 0)) return;
      if (pendiente) {
        pendiente.restante -= dt;
        if (pendiente.restante <= 0) pendiente = null;
      }
      if (activa) {
        activa.restante -= dt;
        if (activa.restante <= 0) activa = null;
      }
    },
    estado: () => ({
      pendiente: pendiente?.nombre ?? null,
      activa: activa?.nombre ?? null,
      restante: activa?.restante ?? 0,
    }),
    dispose: desuscribir,
  };
}
