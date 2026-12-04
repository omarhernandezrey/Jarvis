/**
 * Puente con Python por QWebChannel. La ventana Qt registra el objeto `robot` con las
 * señales `estado(str)`, `nivel(float)`, `cursor(float, float)` y `sinCursor()`.
 * Todo lo que llega se valida: un valor raro se descarta, no rompe la escena.
 */
import { esEstadoJarvis, type EstadoJarvis } from './estados.ts';

export type { EstadoJarvis };

export interface Manejadores {
  alEstado(e: EstadoJarvis): void;
  alNivel(n: number): void;
  alCursor(x: number, y: number): void;
  alSinCursor(): void;
}

interface Senal<A extends unknown[]> {
  connect(fn: (...args: A) => void): void;
}
interface ObjetoRobot {
  estado: Senal<[unknown]>;
  nivel: Senal<[unknown]>;
  cursor: Senal<[unknown, unknown]>;
  sinCursor: Senal<[]>;
  listo?: () => void;
}
declare global {
  interface Window {
    QWebChannel?: new (transporte: unknown, alListo: (canal: { objects: Record<string, unknown> }) => void) => unknown;
    qt?: { webChannelTransport: unknown };
  }
}

const finito = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v);

/** Conecta los manejadores a las señales del objeto `robot`. Exportada para los tests. */
export function enlazar(robot: ObjetoRobot, m: Manejadores): void {
  robot.estado.connect((e) => {
    if (esEstadoJarvis(e)) m.alEstado(e);
  });
  robot.nivel.connect((n) => {
    if (finito(n)) m.alNivel(Math.min(Math.max(n, 0), 1));
  });
  robot.cursor.connect((x, y) => {
    if (finito(x) && finito(y)) m.alCursor(Math.min(Math.max(x, -1), 1), Math.min(Math.max(y, -1), 1));
  });
  robot.sinCursor.connect(() => m.alSinCursor());
  robot.listo?.();
}

/** Fuera de Qt (abrir index.html en un navegador) la escena funciona sola, sin puente. */
export function conectarPuente(m: Manejadores): boolean {
  if (!window.QWebChannel || !window.qt) {
    console.info('[robot] Sin QWebChannel: modo demostración');
    return false;
  }
  new window.QWebChannel(window.qt.webChannelTransport, (canal) => {
    const robot = canal.objects.robot as ObjetoRobot | undefined;
    if (robot) enlazar(robot, m);
    else console.error('[robot] El canal no expone el objeto `robot`');
  });
  return true;
}
