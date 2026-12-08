/**
 * Definición de las emociones: las 11 del contrato más 7 compuestas que se
 * construyen SOLO con los 18 morph targets reales (no se inventa ninguno).
 */
import { contrato, type EmocionName } from './contract';

export const EMOCIONES_EXTRA = ['timidez', 'concentracion', 'guino_izq', 'guino_der', 'neutra', 'celebracion', 'desconcierto', 'dormido'] as const;
export type EmocionExtra = (typeof EMOCIONES_EXTRA)[number];
export type EmocionId = EmocionName | EmocionExtra;

/** Morphs que definen la FORMA de los ojos: solo uno a la vez (LEEME §Cara). */
export const OJOS_FORMA = [
  'ojos_abierto',
  'ojos_cerrado',
  'guino_L',
  'guino_R',
  'ojos_sorpresa',
  'ojos_triste',
  'ojos_entrecerrado',
  'ojo_chico_L',
] as const;
/** Morphs de boca: solo uno a la vez. */
export const BOCAS = ['boca_neutra', 'boca_abierta', 'boca_o', 'boca_triste', 'boca_sonrisa', 'boca_lado'] as const;
/** Desplazan los ojos sobre el visor; se suman a cualquier expresión. */
export const MIRADAS = ['mirada_izquierda', 'mirada_derecha', 'mirada_arriba', 'mirada_abajo'] as const;

export interface DefEmocion {
  morphs: Readonly<Record<string, number>>;
  gesto: string | null;
  /** Peso 0–1 con el que se lanza el gesto (antes de multiplicar por la intensidad). */
  gestoPeso: number;
  /** Multiplicador de empuje de los propulsores (1 = flotación). */
  empuje: number;
  caraClip?: string;
  /** Morph de ojos que se pulsa un rato (guiños) y luego vuelve a la forma de la emoción. */
  pulso?: { morph: string; duracion: number };
}

/** Duración del pulso de guiño (s). */
export const DURACION_GUINO = 0.5;

const pensamiento = contrato.emociones.pensamiento;

const EXTRAS: Record<EmocionExtra, DefEmocion> = {
  neutra: { morphs: {}, gesto: null, gestoPeso: 1, empuje: 1 },
  timidez: {
    morphs: { mirada_abajo: 1, boca_sonrisa: 0.6 },
    gesto: 'Gesto_Curioso',
    gestoPeso: 0.35,
    empuje: 1,
  },
  concentracion: {
    morphs: { ...pensamiento.morphs, ojos_entrecerrado: 1 },
    gesto: 'Gesto_Pensar',
    gestoPeso: 1,
    empuje: pensamiento.empuje,
  },
  // Resultado de una herramienta (resultado.ts): `felicidad` con el clip Celebrar, y tristeza leve
  // con el clip Confuso. No son del contrato: Python no las pide, las dispara la escena.
  celebracion: {
    morphs: contrato.emociones.felicidad.morphs,
    gesto: 'Gesto_Celebrar',
    gestoPeso: 1,
    empuje: contrato.emociones.felicidad.empuje,
  },
  desconcierto: {
    morphs: contrato.emociones.tristeza.morphs,
    gesto: 'Gesto_Confuso',
    gestoPeso: 1,
    empuje: 0.9,
  },
  // Descanso por inactividad (descanso.ts): ojos CERRADOS (la emoción `sueno` del contrato solo los
  // entrecierra), el mismo gesto y propulsores todavía más flojos. Python no la pide.
  dormido: {
    morphs: { ojos_cerrado: 1, boca_neutra: 1 },
    gesto: contrato.emociones.sueno.gesto,
    gestoPeso: 1,
    empuje: 0.4,
  },
  guino_izq: {
    morphs: { boca_sonrisa: 0.6 },
    gesto: null,
    gestoPeso: 1,
    empuje: 1,
    pulso: { morph: 'guino_L', duracion: DURACION_GUINO },
  },
  guino_der: {
    morphs: { boca_sonrisa: 0.6 },
    gesto: null,
    gestoPeso: 1,
    empuje: 1,
    pulso: { morph: 'guino_R', duracion: DURACION_GUINO },
  },
};

/** Todas las emociones disponibles: las del contrato primero y luego las compuestas. */
export const EMOCIONES: readonly EmocionId[] = [
  ...(Object.keys(contrato.emociones) as EmocionName[]),
  ...EMOCIONES_EXTRA,
];

export function esEmocion(id: string): id is EmocionId {
  return (EMOCIONES as readonly string[]).includes(id);
}

export function definicionEmocion(id: EmocionId): DefEmocion {
  if ((EMOCIONES_EXTRA as readonly string[]).includes(id)) return EXTRAS[id as EmocionExtra];
  const def = contrato.emociones[id];
  if (!def) throw new Error(`Emoción desconocida: "${id}"`);
  return { morphs: def.morphs, gesto: def.gesto, gestoPeso: 1, empuje: def.empuje, caraClip: def.cara_clip };
}
