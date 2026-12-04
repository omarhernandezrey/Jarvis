/**
 * Vuelo por la pantalla: Python mueve la ventana y manda la velocidad (-1..1, y hacia abajo).
 * Aquí se traduce a los pesos de Mover_* (el cuerpo se inclina hacia donde va) y a los
 * disparos de propulsión al arrancar y al parar.
 */
export interface CtrlVuelo {
  setMoveWeight(nombre: string, peso: number): void;
  fire(nombre: string, peso?: number): void;
}

/** Rapidez (1/s) con la que el cuerpo sigue a la velocidad. */
const SUAVIZADO = 6;
const ARRANQUE = 0.05;
const PARADA = 0.01;

export interface Vuelo {
  poner(vx: number, vy: number): void;
  tick(dt: number): void;
  readonly volando: boolean;
}

export function crearVuelo(ctrl: CtrlVuelo): Vuelo {
  let objetivoX = 0;
  let objetivoY = 0;
  let x = 0;
  let y = 0;
  let volando = false;
  const enviados = new Map<string, number>();

  const enviar = (clip: string, peso: number) => {
    const p = peso < 0.001 ? 0 : peso;
    if (p === 0 && (enviados.get(clip) ?? 0) === 0) return;
    enviados.set(clip, p);
    ctrl.setMoveWeight(clip, p);
  };

  return {
    get volando() {
      return volando;
    },
    poner(vx, vy) {
      objetivoX = Number.isFinite(vx) ? Math.min(Math.max(vx, -1), 1) : 0;
      objetivoY = Number.isFinite(vy) ? Math.min(Math.max(vy, -1), 1) : 0;
    },
    tick(dt) {
      const k = 1 - Math.exp(-SUAVIZADO * Math.max(dt, 0));
      x += (objetivoX - x) * k;
      y += (objetivoY - y) * k;
      enviar('Mover_Derecha', Math.max(x, 0));
      enviar('Mover_Izquierda', Math.max(-x, 0));
      enviar('Mover_Abajo', Math.max(y, 0));
      enviar('Mover_Arriba', Math.max(-y, 0));
      const rapidez = Math.hypot(objetivoX, objetivoY);
      if (!volando && rapidez > ARRANQUE) {
        volando = true;
        ctrl.fire('Propulsion_Inicio');
      } else if (volando && rapidez < PARADA) {
        volando = false;
        ctrl.fire('Propulsion_Fin');
      }
    },
  };
}
