/**
 * Contrato del GLB de Robotcito (`contrato.json`, generado por la exportación
 * de Blender). Se valida con Zod al importar este módulo: si el archivo no
 * cumple, falla con un mensaje claro en vez de producir animaciones rotas.
 */
import { z } from 'zod';
import raw from './contrato.json';

export const CAPAS = ['base', 'movimiento', 'gesto', 'cara'] as const;
export const TIPOS_CLIP = ['bucle', 'una_vez', 'mantener', 'disparo'] as const;

export type Capa = (typeof CAPAS)[number];
export type TipoClip = (typeof TIPOS_CLIP)[number];

/** Nombres literales derivados del propio JSON: si Blender renombra algo, tsc lo avisa. */
export type ClipName = keyof (typeof raw)['clips'] & string;
export type EmocionName = keyof (typeof raw)['emociones'] & string;
export type MorphName = (typeof raw)['morph_targets'][number];

const nombre = z.string().min(1);

const clipSchema = z.object({
  segundos: z.number().positive(),
  fotogramas: z.number().int().positive(),
  capa: z.enum(CAPAS),
  tipo: z.enum(TIPOS_CLIP),
});

const emocionSchema = z.object({
  morphs: z.record(nombre, z.number().min(0).max(1)),
  gesto: nombre.nullable(),
  empuje: z.number().nonnegative(),
  cara_clip: nombre.optional(),
});

const tabletSchema = z.object({
  ancho: z.number().positive(),
  alto: z.number().positive(),
  grosor: z.number().positive(),
  display_ancho: z.number().positive(),
  display_alto: z.number().positive(),
  z_max_decorados_frontales: z.number().positive(),
});

export const contratoSchema = z
  .object({
    /** Medidas de la tablet en metros (v10+). */
    tablet: tabletSchema.optional(),
    archivo: z.string().regex(/^[\w.-]+\.glb$/),
    fps: z.number().positive(),
    clips: z.record(nombre, clipSchema),
    siguiente: z.record(nombre, nombre),
    referencia_aditiva: z.record(nombre, z.number().int().nonnegative()),
    canales_aditivos: z.record(nombre, z.array(nombre)),
    emociones: z.record(nombre, emocionSchema),
    bases_dos_manos: z.array(nombre),
    huesos_mano_ocupada: z.array(nombre).min(1),
    propulsores: z.array(nombre).min(1),
    morph_targets: z.array(nombre).min(1),
    limites: z.object({
      cabeza_giro: z.number().positive(),
      cabeza_inclinacion: z.number().positive(),
      ojos: z.number().positive().max(1),
    }),
  })
  .superRefine((c, ctx) => {
    const problema = (message: string) => ctx.addIssue({ code: 'custom', message });
    const existe = (n: string) => n in c.clips;
    const esBase = (n: string) => c.clips[n]?.capa === 'base';

    for (const [de, a] of Object.entries(c.siguiente)) {
      if (!esBase(de) || !esBase(a)) problema(`siguiente: "${de}" -> "${a}" debe unir dos clips de la capa base`);
    }
    for (const n of c.bases_dos_manos) {
      if (!esBase(n)) problema(`bases_dos_manos: "${n}" no es un clip base del contrato`);
    }
    for (const n of Object.keys(c.referencia_aditiva)) {
      if (!existe(n)) problema(`referencia_aditiva: clip "${n}" no existe`);
    }
    for (const [e, def] of Object.entries(c.emociones)) {
      if (def.gesto && !existe(def.gesto)) problema(`emociones.${e}: gesto "${def.gesto}" no existe`);
      if (def.cara_clip && c.clips[def.cara_clip]?.capa !== 'cara') {
        problema(`emociones.${e}: cara_clip "${def.cara_clip}" no es un clip de cara`);
      }
      for (const m of Object.keys(def.morphs)) {
        if (!c.morph_targets.includes(m)) problema(`emociones.${e}: morph "${m}" no existe`);
      }
    }
  });

export type Contrato = z.infer<typeof contratoSchema>;

function validar(datos: unknown): Contrato {
  const r = contratoSchema.safeParse(datos);
  if (!r.success) {
    const detalle = r.error.issues
      .slice(0, 5)
      .map((i) => `${i.path.join('.') || '(raíz)'}: ${i.message}`)
      .join('; ');
    throw new Error(`contrato.json del robot inválido: ${detalle}`);
  }
  return r.data;
}

/** Valida un contrato arbitrario (útil en tests y al actualizar el GLB). */
export function parseContrato(datos: unknown): Contrato {
  return validar(datos);
}

export const contrato: Contrato = validar(raw);

// ---------- helpers ----------

export function capaDe(clip: string, c: Contrato = contrato): Capa {
  const info = c.clips[clip];
  if (!info) throw new Error(`Clip "${clip}" no está en el contrato`);
  return info.capa;
}

export function tipoDe(clip: string, c: Contrato = contrato): TipoClip {
  const info = c.clips[clip];
  if (!info) throw new Error(`Clip "${clip}" no está en el contrato`);
  return info.tipo;
}

/** Clip al que se encadena un `una_vez` de la capa base, o `null`. */
export function siguienteDe(clip: string, c: Contrato = contrato): string | null {
  return c.siguiente[clip] ?? null;
}

/** Los clips de movimiento y gesto son aditivos; nunca se usan como base. */
export function esAditivo(clip: string, c: Contrato = contrato): boolean {
  const capa = capaDe(clip, c);
  return capa === 'movimiento' || capa === 'gesto';
}

/** Nombres de los clips de una capa, en el orden del contrato. */
export function clipsDeCapa(capa: Capa, c: Contrato = contrato): string[] {
  return Object.keys(c.clips).filter((n) => c.clips[n].capa === capa);
}
