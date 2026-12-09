/**
 * Reactor del pecho: los materiales `JV_Reactor` y `JV_Reactor_Nucleo` (etapa 7 de Blender)
 * laten en reposo y siguen el nivel de la voz cuando Jarvis escucha o habla.
 */
import type { Material, MeshStandardMaterial, Object3D } from 'three';
import type { EstadoJarvis } from './estados';

export const MATERIALES_REACTOR = ['JV_Reactor', 'JV_Reactor_Nucleo'] as const;

/** Multiplicador del brillo base (1 = el del GLB). Puro: lo prueban los tests. */
export function factorReactor(t: number, estado: EstadoJarvis, nivel: number): number {
  const n = Number.isFinite(nivel) ? Math.min(Math.max(nivel, 0), 1) : 0;
  switch (estado) {
    case 'speaking':
      return 0.8 + 1.4 * n;
    case 'listening':
      return 0.85 + 1.0 * n + 0.05 * Math.sin(t * 6);
    case 'transcribing':
      return 0.88 + 0.6 * (0.5 + 0.5 * Math.sin(t * 5));
    case 'thinking':
      return 0.9 + 0.35 * (0.5 + 0.5 * Math.sin(t * 7));
    case 'working':
      return 0.95 + 0.4 * (0.5 + 0.5 * Math.sin(t * 10));
    case 'observing':
      return 0.9 + 0.3 * (0.5 + 0.5 * Math.sin(t * 4));
    case 'idle':
      return 0.8 + 0.2 * (0.5 + 0.5 * Math.sin(t * 1.6));
  }
}

export interface Reactor {
  actualizar(t: number, estado: EstadoJarvis, nivel: number): void;
  readonly materiales: number;
}

export function crearReactor(escena: Object3D): Reactor {
  const encontrados = new Map<string, { mat: MeshStandardMaterial; base: number }>();
  escena.traverse((o) => {
    const mats = (o as { material?: Material | Material[] }).material;
    for (const m of Array.isArray(mats) ? mats : mats ? [mats] : []) {
      const std = m as MeshStandardMaterial;
      if ((MATERIALES_REACTOR as readonly string[]).includes(m.name) && 'emissiveIntensity' in std && !encontrados.has(m.uuid)) {
        encontrados.set(m.uuid, { mat: std, base: std.emissiveIntensity });
      }
    }
  });
  if (encontrados.size === 0) console.warn('[robot] El GLB no trae los materiales del reactor (JV_Reactor)');
  let suave = 1;
  return {
    materiales: encontrados.size,
    actualizar(t, estado, nivel) {
      const objetivo = factorReactor(t, estado, nivel);
      suave += (objetivo - suave) * 0.35;
      for (const { mat, base } of encontrados.values()) mat.emissiveIntensity = base * suave;
    },
  };
}
