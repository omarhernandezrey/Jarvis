/**
 * La tablet solo sale cuando se usa. El rig del portafolio descansa con la tablet en la mano
 * (Tablet_Sostener), que en Jarvis tapa el reactor y las letras del pecho: esta guarda la
 * recoge (Tablet_Guardar -> Reposo_Flotar) en cuanto el robot no la necesita, y al abrir el
 * chat la saca (Tablet_Sacar -> Tablet_Sostener) antes de lanzar el CLIC de la máquina.
 * Con el chat cerrado, mientras Jarvis ejecuta una herramienta (WORKING) también la saca y la
 * mantiene fuera; al terminar el trabajo vuelve a guardarla.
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

export interface GuardaTablet {
  abrir(): void;
  cerrar(): void;
  tick(): void;
}

export function crearGuardaTablet(ctrl: CtrlTablet, maquina: MaquinaTablet): GuardaTablet {
  let abrirPendiente = false;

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
    tick() {
      if (abrirPendiente) {
        if (ctrl.baseActiva === EN_MANO) {
          abrirPendiente = false;
          clic();
        }
        return;
      }
      const s = maquina.state;
      // Trabajando con el chat cerrado: la tablet sale (y se queda en la mano mientras dure).
      if (s.estado === 'WORKING' && !s.chatAbierto && s.secuencia === null
          && (ctrl.baseActiva === null || !FUERA.has(ctrl.baseActiva))) {
        ctrl.playBase('Tablet_Sacar');
        return;
      }
      const enUso = s.secuencia !== null || s.chatAbierto || USANDO.has(s.estado);
      if (!enUso && ctrl.baseActiva === EN_MANO) ctrl.playBase('Tablet_Guardar');
    },
  };
}
