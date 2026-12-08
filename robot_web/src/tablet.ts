/**
 * La tablet solo sale cuando se usa. El rig del portafolio descansa con la tablet en la mano
 * (Tablet_Sostener), que en Jarvis tapa el reactor y las letras del pecho: esta guarda la
 * recoge (Tablet_Guardar -> Reposo_Flotar) en cuanto el robot no la necesita, y al abrir el
 * chat la saca (Tablet_Sacar -> Tablet_Sostener) antes de lanzar el CLIC de la máquina.
 * Con el chat cerrado, mientras Jarvis ejecuta una herramienta (WORKING) también la saca y la
 * mantiene fuera; al terminar el trabajo vuelve a guardarla.
 * Un agente multipaso encadena WORKING -> THINKING -> WORKING: al salir de WORKING hacia THINKING
 * la tablet espera `GRACIA_TABLET_S` en la mano antes de guardarse; si vuelve a WORKING dentro
 * del margen no se anima nada (sin Guardar ni Sacar de nuevo). Hacia cualquier otro estado se
 * guarda al instante, como siempre. El tiempo entra por `tick(dt)`.
 */
import type { RobotEvent } from './lib/robot/robotMachine';

export interface CtrlTablet {
  readonly baseActiva: string | null;
  playBase(nombre: string, fundido?: number): void;
}

export interface MaquinaTablet {
  readonly state: { readonly estado: string; readonly secuencia: unknown; readonly chatAbierto: boolean };
  dispatch(ev: RobotEvent): void;
}

const EN_MANO = 'Tablet_Sostener';
const USANDO: ReadonlySet<string> = new Set(['INITIALIZING', 'PRESENTING_TABLET', 'INTERACTING', 'WORKING']);
/** Bases con la tablet ya fuera (o saliendo hacia la mano): no hace falta sacarla. */
const FUERA: ReadonlySet<string> = new Set(['Tablet_Sacar', 'Tablet_Sostener', 'Tablet_Presentar', 'Tablet_Conversar', 'Tablet_Retirar']);

/** Segundos que la tablet sigue en la mano al pasar de WORKING a THINKING (pasos del agente). */
export const GRACIA_TABLET_S = 2;

export interface GuardaTablet {
  abrir(): void;
  cerrar(): void;
  /** `dt`: segundos desde el fotograma anterior (la gracia solo corre pensando). */
  tick(dt?: number): void;
}

export function crearGuardaTablet(ctrl: CtrlTablet, maquina: MaquinaTablet): GuardaTablet {
  let abrirPendiente = false;
  /** Venimos de WORKING y seguimos pensando: segundos de gracia que quedan. */
  let gracia: number | null = null;

  const clic = () => maquina.dispatch({ tipo: 'CLIC', directo: true });

  return {
    abrir() {
      if (ctrl.baseActiva === EN_MANO) {
        abrirPendiente = false;
        clic();
        return;
      }
      abrirPendiente = true;
      if (ctrl.baseActiva !== 'Tablet_Sacar') ctrl.playBase('Tablet_Sacar');
    },
    cerrar() {
      abrirPendiente = false;
      maquina.dispatch({ tipo: 'INTERACCION', fase: 'fin' });
    },
    tick(dt = 0) {
      if (abrirPendiente) {
        if (ctrl.baseActiva === EN_MANO) {
          abrirPendiente = false;
          clic();
        }
        return;
      }
      const s = maquina.state;
      if (s.estado === 'WORKING') gracia = GRACIA_TABLET_S;
      else if (s.estado !== 'THINKING') gracia = null;
      // Trabajando con el chat cerrado: la tablet sale (y se queda en la mano mientras dure).
      if (s.estado === 'WORKING' && !s.chatAbierto && s.secuencia === null
          && (ctrl.baseActiva === null || !FUERA.has(ctrl.baseActiva))) {
        ctrl.playBase('Tablet_Sacar');
        return;
      }
      const enUso = s.secuencia !== null || s.chatAbierto || USANDO.has(s.estado);
      if (!enUso && ctrl.baseActiva === EN_MANO) {
        if (gracia !== null && s.estado === 'THINKING') {
          gracia -= dt;
          if (gracia > 0) return;
        }
        gracia = null;
        ctrl.playBase('Tablet_Guardar');
      }
    },
  };
}
