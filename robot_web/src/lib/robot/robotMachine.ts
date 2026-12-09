/**
 * Máquina de estados del robot: reductor PURO (`transicion`, `avanzar`) más un
 * envoltorio mínimo (`RobotMachine`). Sin React, sin temporizadores: el tiempo
 * entra solo por `tick(dt)`.
 *
 * Prioridad (mayor gana; un evento de menor prioridad que el estado activo se
 * ignora; a igual prioridad el nuevo reemplaza al actual):
 *   interacción (PRESENTING_TABLET, INTERACTING)                         5
 *   conversación (LISTENING, TRANSCRIBING, THINKING, WORKING, SPEAKING)  4
 *   emociones (SURPRISED, HAPPY, SAD, SLEEPY, PLAYFUL, GREETING, GOODBYE) 3
 *   gesto contextual (CURIOUS)                                           2
 *   movimiento contextual (OBSERVING)                                    1
 *   IDLE                                                                 0
 *
 * El robot lleva siempre la tablet en la mano izquierda (Tablet_Sostener); no hay fase de sacarla
 * ni de guardarla.
 * Secuencia de apertura (CLIC): sorpresa -> alegria -> presentar -> zoom -> chat
 * abierto (INTERACTING). Mientras `secuencia !== null` o `chatAbierto`, la prioridad efectiva
 * del estado actual es 5: nada de menor prioridad lo interrumpe.
 * Secuencia de cierre (`INTERACCION fin`: cancelar/cerrar): ocultar -> alejar -> retirar ->
 * reposo. Cancelar en sorpresa/alegria vuelve directo al reposo (la tablet sigue en una mano);
 * desde presentar, zoom o el chat abierto entra en la fase de cierre que corresponde (retirar,
 * alejar, ocultar) para que la tablet siempre vuelva a una mano.
 * Un CLIC durante el cierre reabre desde presentar.
 * Con el chat abierto, la conversación (escuchar/pensar/hablar) entra igualmente y
 * su `fin` vuelve a INTERACTING. Con movimiento reducido no hay fases intermedias: el clic salta
 * directo al chat y el cierre vuelve directo al reposo.
 * Durante una fase el tiempo corre en `secuencia.restante` (no en `restante`) y cada cambio de
 * fase cuenta como nueva entrada (el director distingue por `secuencia.fase`).
 * WORKING: Jarvis está ejecutando una herramienta (aviso en tiempo real desde Python); se entra
 * y se sale como en THINKING (se puede ir a pensar/hablar/escuchar/fin).
 * OBSERVING por visión (`CONVERSACION observar`, flag `viendo`): Jarvis captura la pantalla y la analiza
 * (ver_pantalla). Es el OBSERVING de reposo pero con prioridad de conversación (4) mientras `viendo`: no lo
 * pisan emociones, scroll ni el cursor, no deja dormir, y no saca la tablet (no es WORKING). Se sale como de
 * THINKING (pensar/hablar/escuchar/fin) y expira a los `LIMITE_OBSERVAR_S`.
 * TRANSCRIBING: la escucha ya terminó y el STT trabaja sobre la frase (aún no hay texto); se entra
 * y se sale como en THINKING (fase `procesar_voz`).
 * Descanso (inactividad): `DORMIR` lo manda `descanso.ts` tras N minutos sin interacción y solo
 * entra desde IDLE/OBSERVING: SLEEPY sin plazo (`dormido`, no expira solo). Lo despierta `DESPERTAR`
 * (vuelve al reposo) o cualquier estado de mayor prioridad (conversación, CLIC, emoción: `entrar`
 * apaga `dormido`). El SLEEPY de la emoción `sueno` de Python sigue siendo temporal (4 s).
 * Watchdog: LISTENING/TRANSCRIBING/THINKING/WORKING/SPEAKING expiran (`LIMITE_CONVERSACION_S`), con el plazo
 * reiniciado por cada CONVERSACION; el resto de estados no temporales no expira.
 */

export const ESTADOS = [
  'INITIALIZING',
  'IDLE',
  'OBSERVING',
  'CURIOUS',
  'GREETING',
  'SURPRISED',
  'HAPPY',
  'THINKING',
  'TRANSCRIBING',
  'WORKING',
  'LISTENING',
  'SPEAKING',
  'PRESENTING_TABLET',
  'INTERACTING',
  'PLAYFUL',
  'SLEEPY',
  'SAD',
  'GOODBYE',
] as const;
export type RobotEstado = (typeof ESTADOS)[number];

export const ESTADOS_EMOCION = ['SURPRISED', 'HAPPY', 'SAD', 'SLEEPY', 'PLAYFUL', 'GREETING', 'GOODBYE'] as const;
export type EstadoEmocion = (typeof ESTADOS_EMOCION)[number];
export const ESTADOS_CONVERSACION = ['LISTENING', 'TRANSCRIBING', 'THINKING', 'WORKING', 'SPEAKING'] as const;
export const ESTADOS_INTERACCION = ['PRESENTING_TABLET', 'INTERACTING'] as const;

export type FaseConversacion = 'escuchar' | 'procesar_voz' | 'pensar' | 'trabajar' | 'observar' | 'hablar' | 'fin';
export type FaseInteraccion = 'presentar' | 'interactuar' | 'fin';
export type FaseSecuencia =
  | 'sorpresa'
  | 'alegria'
  | 'presentar'
  | 'zoom'
  | 'ocultar'
  | 'alejar'
  | 'retirar';
export type SentidoSecuencia = 'apertura' | 'cierre';

/** Orden de las fases de la secuencia de apertura (CLIC). */
const ORDEN_APERTURA: readonly FaseSecuencia[] = ['sorpresa', 'alegria', 'presentar', 'zoom'];
/** Orden de las fases de la secuencia de cierre. */
const ORDEN_CIERRE: readonly FaseSecuencia[] = ['ocultar', 'alejar', 'retirar'];

/** Segundos que dura cada fase (presentar y retirar igualan al clip de la tablet). */
export const DURACION_FASE: Readonly<Record<FaseSecuencia, number>> = {
  sorpresa: 0.6,
  alegria: 0.7,
  presentar: 1.5,
  zoom: 0.5,
  ocultar: 0.25,
  alejar: 0.5,
  retirar: 1.5,
};

/** Estado visible de cada fase (todas las de la tablet comparten PRESENTING_TABLET). */
const ESTADO_DE_FASE: Readonly<Record<FaseSecuencia, RobotEstado>> = {
  sorpresa: 'SURPRISED',
  alegria: 'HAPPY',
  presentar: 'PRESENTING_TABLET',
  zoom: 'PRESENTING_TABLET',
  ocultar: 'PRESENTING_TABLET',
  alejar: 'PRESENTING_TABLET',
  retirar: 'PRESENTING_TABLET',
};

export const esFaseCierre = (fase: FaseSecuencia): boolean => ORDEN_CIERRE.includes(fase);

export type RobotEvent =
  | { tipo: 'LISTO' }
  | { tipo: 'CURSOR_ACTIVO' }
  | { tipo: 'CURSOR_INACTIVO' }
  | { tipo: 'SECCION'; id: string }
  | { tipo: 'SCROLL_BRUSCO' }
  | { tipo: 'EMOCION'; estado: EstadoEmocion }
  | { tipo: 'CONVERSACION'; fase: FaseConversacion }
  | { tipo: 'INTERACCION'; fase: FaseInteraccion }
  | { tipo: 'CLIC'; directo?: boolean }
  | { tipo: 'DORMIR' }
  | { tipo: 'DESPERTAR' }
  | { tipo: 'REDUCIR_MOVIMIENTO'; activo: boolean };

export const PRIORIDAD: Readonly<Record<RobotEstado, number>> = {
  INITIALIZING: -1,
  IDLE: 0,
  OBSERVING: 1,
  CURIOUS: 2,
  GREETING: 3,
  SURPRISED: 3,
  HAPPY: 3,
  SAD: 3,
  SLEEPY: 3,
  PLAYFUL: 3,
  GOODBYE: 3,
  LISTENING: 4,
  TRANSCRIBING: 4,
  THINKING: 4,
  WORKING: 4,
  SPEAKING: 4,
  PRESENTING_TABLET: 5,
  INTERACTING: 5,
};

/** Segundos que dura cada estado temporal antes de volver al reposo (los demás no expiran). */
export const DURACION_ESTADO: Readonly<Partial<Record<RobotEstado, number>>> = {
  CURIOUS: 2,
  SURPRISED: 1.2,
  HAPPY: 1.5,
  GREETING: 2.5,
  GOODBYE: 2.5,
  SAD: 3,
  SLEEPY: 4,
  PLAYFUL: 2.5,
};

/**
 * Watchdog de conversación (s): ninguno de estos estados puede quedarse colgado. El plazo se
 * reinicia con cada nuevo evento CONVERSACION; al expirar se vuelve a INTERACTING (chat abierto)
 * o al reposo. Si el chat se cuelga (red, pestaña oculta) el robot no se queda hablando para siempre.
 */
export const LIMITE_CONVERSACION_S: Readonly<Record<'LISTENING' | 'TRANSCRIBING' | 'THINKING' | 'WORKING' | 'SPEAKING', number>> = {
  LISTENING: 30,
  TRANSCRIBING: 30,
  THINKING: 25,
  WORKING: 60,
  SPEAKING: 45,
};

/** Watchdog (s) del OBSERVING por visión: captura + consulta a Claude, con margen. */
export const LIMITE_OBSERVAR_S = 60;

/** Tras una SURPRISED por scroll brusco, no se vuelve a aceptar otra en este tiempo (s). */
export const ENFRIAMIENTO_SORPRESA_S = 4;

export interface MachineState {
  estado: RobotEstado;
  /** Segundos que faltan para expirar, o `null` si el estado no expira. */
  restante: number | null;
  /** Se incrementa en cada entrada a un estado (también si se repite el mismo). */
  entrada: number;
  cursor: boolean;
  reducir: boolean;
  seccion: string | null;
  enfriamiento: number;
  /** Fase de la secuencia (apertura o cierre) en curso y segundos que le faltan, o `null`. */
  secuencia: { fase: FaseSecuencia; restante: number; sentido: SentidoSecuencia } | null;
  /** El chat está abierto (INTERACTING y los estados de conversación dentro de él). */
  chatAbierto: boolean;
  /** OBSERVING por visión (ver_pantalla en curso): prioridad de conversación, sin tablet. */
  viendo: boolean;
  /** SLEEPY por inactividad (sin plazo). Cualquier otra entrada a un estado lo apaga. */
  dormido: boolean;
  /** CLIC recibido durante INITIALIZING: se aplica al llegar LISTO (el último gana). */
  pendiente: { directo: boolean } | null;
}

export const estadoInicial = (): MachineState => ({
  estado: 'INITIALIZING',
  restante: null,
  entrada: 0,
  cursor: false,
  reducir: false,
  seccion: null,
  enfriamiento: 0,
  secuencia: null,
  chatAbierto: false,
  dormido: false,
  viendo: false,
  pendiente: null,
});

const esConversacion = (e: RobotEstado) => (ESTADOS_CONVERSACION as readonly string[]).includes(e);
const esInteraccion = (e: RobotEstado) => (ESTADOS_INTERACCION as readonly string[]).includes(e);
export const enSecuencia = (e: RobotEstado): boolean => esConversacion(e) || esInteraccion(e);

/** Segundos tras los que expira un estado (temporal o de conversación), o `null` si no expira. */
function plazoDe(estado: RobotEstado): number | null {
  if (estado === 'LISTENING' || estado === 'TRANSCRIBING' || estado === 'THINKING' || estado === 'WORKING' || estado === 'SPEAKING') return LIMITE_CONVERSACION_S[estado];
  return DURACION_ESTADO[estado] ?? null;
}

function entrar(s: MachineState, estado: RobotEstado): MachineState {
  return { ...s, estado, restante: plazoDe(estado), entrada: s.entrada + 1, dormido: false, viendo: false };
}

/** Estado al que se vuelve al expirar o salir de una secuencia. */
function reposo(s: MachineState): RobotEstado {
  return s.cursor && !s.reducir ? 'OBSERVING' : 'IDLE';
}

/** Con secuencia en curso o chat abierto el estado actual cuenta como prioridad 5. */
function prioridadEfectiva(s: MachineState): number {
  if (s.secuencia !== null || s.chatAbierto) return 5;
  return s.viendo ? PRIORIDAD.THINKING : PRIORIDAD[s.estado];
}

function puedeEntrar(s: MachineState, destino: RobotEstado): boolean {
  return s.estado !== 'INITIALIZING' && PRIORIDAD[destino] >= prioridadEfectiva(s);
}

/** Entra en una fase de la secuencia (cada fase cuenta como nueva entrada). */
function entrarFase(s: MachineState, fase: FaseSecuencia): MachineState {
  const sentido: SentidoSecuencia = esFaseCierre(fase) ? 'cierre' : 'apertura';
  const secuencia = { fase, restante: DURACION_FASE[fase], sentido };
  return { ...entrar(s, ESTADO_DE_FASE[fase]), restante: null, secuencia, chatAbierto: false };
}

/** Termina la secuencia (o salta a ella con reducir): chat abierto en INTERACTING. */
function abrirChat(s: MachineState): MachineState {
  return entrar({ ...s, secuencia: null, chatAbierto: true }, 'INTERACTING');
}

/** Sin secuencia ni chat: de vuelta al reposo (la tablet ya está en una mano o no llegó a presentarse). */
function reposar(s: MachineState): MachineState {
  return entrar({ ...s, secuencia: null, chatAbierto: false }, reposo(s));
}

/** Fase de cierre que corresponde a cancelar desde cada fase de apertura (`null`: directo al reposo). */
const CIERRE_DESDE: Readonly<Partial<Record<FaseSecuencia, FaseSecuencia | null>>> = {
  sorpresa: null,
  alegria: null,
  presentar: 'retirar',
  zoom: 'alejar',
};

/** Cancela o cierra: con la tablet fuera, arranca el cierre; con movimiento reducido, corta al reposo. */
function cerrar(s: MachineState): MachineState {
  if (s.reducir) return reposar(s);
  if (s.secuencia !== null) {
    if (s.secuencia.sentido === 'cierre') return s; // ya se está cerrando
    const destino = CIERRE_DESDE[s.secuencia.fase] ?? null;
    return destino === null ? reposar(s) : entrarFase(s, destino);
  }
  // Sin secuencia: chat abierto (hay que ocultar la UI) o tablet presentada a mano.
  return entrarFase(s, s.chatAbierto ? 'ocultar' : 'retirar');
}

/** 0..1: cuánto debe acercarse la cámara. 1 en la fase zoom, en ocultar y con el chat abierto. */
export function zoomObjetivo(s: MachineState): number {
  const fase = s.secuencia?.fase;
  return fase === 'zoom' || fase === 'ocultar' || s.chatAbierto ? 1 : 0;
}

const aEstado = (s: MachineState, destino: RobotEstado): MachineState => (puedeEntrar(s, destino) ? entrar(s, destino) : s);

const FASE_CONVERSACION: Record<Exclude<FaseConversacion, 'fin' | 'observar'>, RobotEstado> = {
  escuchar: 'LISTENING',
  procesar_voz: 'TRANSCRIBING',
  pensar: 'THINKING',
  trabajar: 'WORKING',
  hablar: 'SPEAKING',
};

/** CONVERSACION observar: OBSERVING con prioridad de conversación (ver `viendo`). */
function observar(s: MachineState): MachineState {
  if (s.estado === 'INITIALIZING') return s;
  if (s.viendo) return { ...s, restante: LIMITE_OBSERVAR_S }; // repetir solo reinicia el watchdog
  // Con el chat abierto la conversación entra aunque su prioridad (4) sea menor que la del chat (5).
  const entra = s.chatAbierto && s.secuencia === null ? true : PRIORIDAD.THINKING >= prioridadEfectiva(s);
  return entra ? { ...entrar(s, 'OBSERVING'), viendo: true, restante: LIMITE_OBSERVAR_S } : s;
}

export function transicion(s: MachineState, ev: RobotEvent): MachineState {
  switch (ev.tipo) {
    case 'LISTO': {
      if (s.estado !== 'INITIALIZING') return s;
      const reposado = entrar({ ...s, pendiente: null }, reposo(s));
      return s.pendiente ? transicion(reposado, { tipo: 'CLIC', directo: s.pendiente.directo }) : reposado;
    }

    case 'CLIC':
      if (s.estado === 'INITIALIZING') return { ...s, pendiente: { directo: ev.directo === true } };
      // Durante el cierre reabre presentando de nuevo (la tablet nunca deja la mano).
      if (s.secuencia?.sentido === 'cierre') return entrarFase(s, 'presentar');
      if (s.secuencia !== null || s.chatAbierto) return s;
      // Con reducir, o con la tablet ya presentada a mano, se abre el chat sin repetir la secuencia.
      if (s.reducir || esInteraccion(s.estado)) return abrirChat(s);
      return entrarFase(s, ev.directo === true ? 'presentar' : 'sorpresa');

    case 'DORMIR':
      // Solo desde el reposo, sin tablet ni conversación: nunca interrumpe nada.
      if ((s.estado !== 'IDLE' && s.estado !== 'OBSERVING') || s.viendo || s.secuencia !== null || s.chatAbierto) return s;
      return { ...entrar(s, 'SLEEPY'), restante: null, dormido: true };

    case 'DESPERTAR':
      return s.dormido ? entrar(s, reposo(s)) : s;

    case 'CURSOR_ACTIVO': {
      if (s.cursor && s.estado !== 'IDLE') return s;
      const n = { ...s, cursor: true };
      return n.estado === 'IDLE' && !n.reducir ? entrar(n, 'OBSERVING') : n;
    }
    case 'CURSOR_INACTIVO': {
      const n = { ...s, cursor: false };
      return n.estado === 'OBSERVING' && !n.viendo ? entrar(n, 'IDLE') : n;
    }
    case 'SECCION': {
      if (ev.id === s.seccion) return s;
      // La primera sección observada es el punto de partida, no un cambio.
      const cambia = s.seccion !== null && !s.reducir;
      const n = { ...s, seccion: ev.id };
      return cambia ? aEstado(n, 'CURIOUS') : n;
    }
    case 'SCROLL_BRUSCO':
      if (s.reducir || s.enfriamiento > 0 || !puedeEntrar(s, 'SURPRISED')) return s;
      return { ...entrar(s, 'SURPRISED'), enfriamiento: ENFRIAMIENTO_SORPRESA_S };

    case 'EMOCION':
      return (ESTADOS_EMOCION as readonly string[]).includes(ev.estado) ? aEstado(s, ev.estado) : s;

    case 'CONVERSACION':
      if (ev.fase === 'observar') return observar(s);
      if (ev.fase === 'fin') {
        if (!esConversacion(s.estado) && !s.viendo) return s;
        return s.chatAbierto ? entrar(s, 'INTERACTING') : entrar(s, reposo(s));
      }
      {
        const destino = FASE_CONVERSACION[ev.fase];
        // Repetir la fase en curso solo reinicia el watchdog (sin nueva entrada: el director no re-entra).
        if (s.estado === destino) return { ...s, restante: plazoDe(destino) };
        // Con el chat abierto la conversación entra aunque su prioridad (4) sea menor que la del chat (5).
        if (s.chatAbierto && s.secuencia === null) return entrar(s, destino);
        return aEstado(s, destino);
      }

    case 'INTERACCION': {
      if (ev.fase === 'fin') {
        if (s.estado === 'INITIALIZING') return s.pendiente ? { ...s, pendiente: null } : s;
        return s.secuencia !== null || s.chatAbierto || esInteraccion(s.estado) ? cerrar(s) : s;
      }
      if (!puedeEntrar(s, ev.fase === 'presentar' ? 'PRESENTING_TABLET' : 'INTERACTING')) return s;
      // Entrada manual (lab): sustituye a la secuencia; 'interactuar' equivale a abrir el chat.
      if (ev.fase === 'interactuar') return abrirChat(s);
      return entrar({ ...s, secuencia: null, chatAbierto: false }, 'PRESENTING_TABLET');
    }

    case 'REDUCIR_MOVIMIENTO': {
      if (s.reducir === ev.activo) return s;
      const n = { ...s, reducir: ev.activo };
      // Recuperable: la secuencia en curso termina al instante, sin animación (abre el chat o cierra).
      if (ev.activo && n.secuencia !== null) return n.secuencia.sentido === 'cierre' ? reposar(n) : abrirChat(n);
      return ev.activo && ((n.estado === 'OBSERVING' && !n.viendo) || n.estado === 'CURIOUS') ? entrar(n, 'IDLE') : n;
    }
    default:
      // Evento desconocido (p. ej. llegado sin tipar desde fuera): se ignora sin romper la máquina.
      return s;
  }
}

/** Fase siguiente de la secuencia; tras 'zoom' se abre el chat y tras 'retirar' se vuelve al reposo. */
function siguienteFase(s: MachineState, fase: FaseSecuencia): MachineState {
  const cierre = esFaseCierre(fase);
  const orden = cierre ? ORDEN_CIERRE : ORDEN_APERTURA;
  const sig = orden[orden.indexOf(fase) + 1];
  if (sig) return entrarFase(s, sig);
  return cierre ? reposar(s) : abrirChat(s);
}

/** Avanza el tiempo: la secuencia (apertura o cierre), los estados temporales y el enfriamiento. */
export function avanzar(s: MachineState, dt: number): MachineState {
  let n = s;
  if (s.enfriamiento > 0) n = { ...n, enfriamiento: Math.max(0, s.enfriamiento - dt) };
  if (n.secuencia !== null) {
    // Un dt grande recorre varias fases (sin saltarse ninguna) y acaba en el chat abierto o en el reposo.
    let resto = dt > 0 ? dt : 0;
    while (n.secuencia !== null && resto >= n.secuencia.restante) {
      resto -= n.secuencia.restante;
      n = siguienteFase(n, n.secuencia.fase);
    }
    return n.secuencia === null ? n : { ...n, secuencia: { ...n.secuencia, restante: n.secuencia.restante - resto } };
  }
  if (n.restante !== null) {
    const restante = n.restante - dt;
    // Un estado de conversación que expira (watchdog) vuelve a INTERACTING si el chat sigue abierto.
    const destino: RobotEstado = (esConversacion(n.estado) || n.viendo) && n.chatAbierto ? 'INTERACTING' : reposo(n);
    n = restante <= 0 ? entrar({ ...n, restante: null }, destino) : { ...n, restante };
  }
  return n;
}

export type MachineListener = (previo: MachineState, actual: MachineState) => void;

/** Envoltorio con suscripciones. Avisa solo si hay una nueva entrada a un estado o cambia `reducir`. */
export class RobotMachine {
  private s: MachineState = estadoInicial();
  private readonly oyentes = new Set<MachineListener>();

  get state(): MachineState {
    return this.s;
  }

  dispatch(ev: RobotEvent): void {
    this.aplicar(transicion(this.s, ev));
  }

  tick(dt: number): void {
    this.aplicar(avanzar(this.s, dt));
  }

  subscribe(fn: MachineListener): () => void {
    this.oyentes.add(fn);
    return () => this.oyentes.delete(fn);
  }

  private aplicar(siguiente: MachineState): void {
    const previo = this.s;
    if (!siguiente || siguiente === previo) return;
    this.s = siguiente;
    if (siguiente.entrada !== previo.entrada || siguiente.reducir !== previo.reducir) {
      for (const fn of [...this.oyentes]) fn(previo, siguiente);
    }
  }
}
