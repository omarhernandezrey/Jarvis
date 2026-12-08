/**
 * Desenlace de una herramienta (Python: `resultado(str)`): el cuerpo lo comunica un instante.
 *   verificado -> cara feliz + Gesto_Celebrar      fallo -> tristeza leve + Gesto_Confuso
 *   incierto   -> curiosidad (Gesto_Curioso)       (`hecho`, una lectura lograda, no llega: no se celebra)
 * Usa el MISMO EmotionController que las emociones de Claude (`rig.emotion.express`), sin sistema
 * paralelo, pero no pasa por la máquina: el resultado llega en WORKING y a los pocos ms el robot
 * pasa a THINKING (prioridad igual), donde un estado de emoción (HAPPY/SAD) no se aceptaría. Es una
 * capa encima de la cara que dura ~2 s.
 *
 * Prioridades:
 *  - SPEAKING y LISTENING mandan: si el resultado llega durante ellos se DESCARTA (es ya noticia
 *    vieja, y mientras habla manda la emoción que Claude marcó para la frase). Es lo más simple y
 *    coherente: encolarlo lo mostraría tarde y fuera de contexto.
 *  - Si empieza a hablar o a escuchar mientras la reacción dura, se corta (cualquier estado que no
 *    sea THINKING/WORKING la cancela); la emoción de Claude se aplica con su propio camino.
 *  - El director pone su cara al entrar en THINKING/WORKING: aquí se repone la del resultado, solo
 *    cara si el gesto es de disparo (no se repite el clip), hasta que venza el tiempo. Al vencer
 *    vuelve la cara del estado en curso.
 * Sin three ni DOM: se prueba con node --test.
 */
import { tipoDe } from './lib/robot/contract';
import type { ExpressOptions } from './lib/robot/emotionController';
import { definicionEmocion, type EmocionId } from './lib/robot/emotionDefs';
import type { MachineState, RobotEstado } from './lib/robot/robotMachine';

export const DESENLACES = ['verificado', 'fallo', 'incierto'] as const;
export type Desenlace = (typeof DESENLACES)[number];

export function esDesenlace(v: unknown): v is Desenlace {
  return typeof v === 'string' && (DESENLACES as readonly string[]).includes(v);
}

interface Reaccion {
  emocion: EmocionId;
  intensidad: number;
  /** Segundos que dura la reacción. */
  duracion: number;
}

export const REACCION: Readonly<Record<Desenlace, Reaccion>> = {
  verificado: { emocion: 'celebracion', intensidad: 1, duracion: 2.4 },
  fallo: { emocion: 'desconcierto', intensidad: 0.6, duracion: 2.2 },
  incierto: { emocion: 'curiosidad', intensidad: 0.8, duracion: 1.8 },
};

/** Estados en los que la reacción puede mostrarse (y sobrevivir): el resto manda sobre ella. */
const COMPATIBLES: ReadonlySet<RobotEstado> = new Set(['THINKING', 'WORKING']);
const OCUPADOS: ReadonlySet<RobotEstado> = new Set(['SPEAKING', 'LISTENING', 'TRANSCRIBING']);
/** Cara que el director pone en cada estado compatible (al vencer la reacción se repone). */
const CARA_DE_ESTADO: Readonly<Partial<Record<RobotEstado, EmocionId>>> = {
  THINKING: 'pensamiento',
  WORKING: 'concentracion',
};

export interface RigDeResultado {
  emotion: { express(id: EmocionId, opts?: ExpressOptions): void };
  machine: {
    readonly state: Pick<MachineState, 'estado' | 'entrada'>;
    subscribe(fn: (previo: MachineState, actual: MachineState) => void): () => void;
  };
}

export interface ResultadoPuente {
  /** Desenlace ya validado por el puente. Devuelve si se mostró (false: descartado). */
  poner(d: Desenlace): boolean;
  tick(dt: number): void;
  /** Para los tests y el diagnóstico. */
  estado(): { activa: Desenlace | null; restante: number };
  dispose(): void;
}

export function crearResultadoPuente(rig: RigDeResultado): ResultadoPuente {
  let activa: { d: Desenlace; restante: number } | null = null;

  const esDisparo = (id: EmocionId): boolean => {
    const gesto = definicionEmocion(id).gesto;
    return gesto ? tipoDe(gesto) === 'disparo' : true;
  };

  const desuscribir = rig.machine.subscribe((previo, actual) => {
    if (!activa || actual.estado === previo.estado) return;
    if (!COMPATIBLES.has(actual.estado)) {
      activa = null;                     // habla, escucha, reposo...: manda lo suyo
      return;
    }
    // El director acaba de poner su cara: se repone la del resultado (el clip de disparo ya
    // está en vuelo y no se relanza; uno mantenido, que el director soltó, sí).
    const r = REACCION[activa.d];
    rig.emotion.express(r.emocion, { intensidad: r.intensidad, soloCara: esDisparo(r.emocion) });
  });

  return {
    poner(d) {
      if (OCUPADOS.has(rig.machine.state.estado)) return false;
      const r = REACCION[d];
      rig.emotion.express(r.emocion, { intensidad: r.intensidad });
      activa = { d, restante: r.duracion };
      return true;
    },
    tick(dt) {
      if (!activa || !(dt > 0)) return;
      activa.restante -= dt;
      if (activa.restante > 0) return;
      activa = null;
      rig.emotion.express(CARA_DE_ESTADO[rig.machine.state.estado] ?? 'neutra');
    },
    estado: () => ({ activa: activa?.d ?? null, restante: activa?.restante ?? 0 }),
    dispose: desuscribir,
  };
}
