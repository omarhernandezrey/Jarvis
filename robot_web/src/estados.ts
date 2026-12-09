/**
 * Traducción de los estados de Jarvis (los del HUD: idle, listening, thinking,
 * working, observing (mira la pantalla), speaking, más `transcribing`: el STT trabaja) a eventos de la máquina del robot. Sin three ni DOM: se prueba con node --test.
 */
import type { RobotEvent } from './lib/robot/robotMachine';

export const ESTADOS_JARVIS = ['idle', 'listening', 'transcribing', 'thinking', 'working', 'observing', 'speaking'] as const;
export type EstadoJarvis = (typeof ESTADOS_JARVIS)[number];

/** Cada cuántos segundos se repite el evento de conversación (el vigilante corta a los 25-60 s). */
export const REENVIO_CONVERSACION_S = 10;

export function esEstadoJarvis(v: unknown): v is EstadoJarvis {
  return typeof v === 'string' && (ESTADOS_JARVIS as readonly string[]).includes(v);
}

export function eventosDeEstado(estado: EstadoJarvis): RobotEvent[] {
  switch (estado) {
    case 'listening':
      return [{ tipo: 'CONVERSACION', fase: 'escuchar' }];
    case 'transcribing':
      return [{ tipo: 'CONVERSACION', fase: 'procesar_voz' }];
    case 'thinking':
      return [{ tipo: 'CONVERSACION', fase: 'pensar' }];
    case 'working':
      return [{ tipo: 'CONVERSACION', fase: 'trabajar' }];
    case 'observing':
      return [{ tipo: 'CONVERSACION', fase: 'observar' }];
    case 'speaking':
      return [{ tipo: 'CONVERSACION', fase: 'hablar' }];
    case 'idle':
      return [{ tipo: 'CONVERSACION', fase: 'fin' }];
  }
}
