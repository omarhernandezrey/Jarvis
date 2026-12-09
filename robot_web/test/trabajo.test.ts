// F2: el robot muestra en TIEMPO REAL que ejecuta una herramienta (estado WORKING).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { eventosDeEstado } from '../src/estados.ts';
import { enlazar, MAX_TRABAJO } from '../src/puente.ts';
import { crearEmocionPuente } from '../src/emocion.ts';
import { crearGuardaTablet, GRACIA_TABLET_S } from '../src/tablet.ts';
import { createRobotDirector } from '../src/lib/robot/robotDirector.ts';
import {
  avanzar,
  estadoInicial,
  LIMITE_CONVERSACION_S,
  RobotMachine,
  transicion,
  type MachineState,
  type RobotEvent,
} from '../src/lib/robot/robotMachine.ts';

const reposo = (): MachineState => transicion(estadoInicial(), { tipo: 'LISTO' });
const conv = (fase: 'escuchar' | 'pensar' | 'trabajar' | 'hablar' | 'fin'): RobotEvent => ({ tipo: 'CONVERSACION', fase });
// CLIC directo: presentar -> zoom -> chat abierto (INTERACTING) tras la secuencia.
const chatAbierto = (): MachineState => avanzar(transicion(reposo(), { tipo: 'CLIC', directo: true }), 10);

test('working se traduce a la fase trabajar', () => {
  assert.deepEqual(eventosDeEstado('working'), [{ tipo: 'CONVERSACION', fase: 'trabajar' }]);
});

test('la máquina entra en WORKING desde pensar y sale a pensar, hablar, escuchar o fin', () => {
  const pensando = transicion(reposo(), conv('pensar'));
  const trabajando = transicion(pensando, conv('trabajar'));
  assert.equal(trabajando.estado, 'WORKING');
  assert.equal(transicion(trabajando, conv('pensar')).estado, 'THINKING');
  assert.equal(transicion(trabajando, conv('hablar')).estado, 'SPEAKING');
  assert.equal(transicion(trabajando, conv('escuchar')).estado, 'LISTENING');
  assert.equal(transicion(trabajando, conv('fin')).estado, 'IDLE');
  // Directo desde reposo también entra (la herramienta puede ser lo primero que ocurre).
  assert.equal(transicion(reposo(), conv('trabajar')).estado, 'WORKING');
});

test('repetir trabajar solo reinicia el watchdog; expira a los 60 s', () => {
  let s = transicion(reposo(), conv('trabajar'));
  const entrada = s.entrada;
  s = avanzar(s, 50);
  s = transicion(s, conv('trabajar'));
  assert.equal(s.entrada, entrada, 'no es una entrada nueva');
  assert.equal(s.restante, LIMITE_CONVERSACION_S.WORKING);
  assert.equal(LIMITE_CONVERSACION_S.WORKING, 60);
  assert.equal(avanzar(s, 59).estado, 'WORKING');
  assert.equal(avanzar(s, 61).estado, 'IDLE');
});

test('con el chat abierto WORKING vuelve a INTERACTING (fin y watchdog)', () => {
  const abierto = chatAbierto();
  assert.equal(abierto.estado, 'INTERACTING');
  const s = transicion(abierto, conv('trabajar'));
  assert.equal(s.estado, 'WORKING');
  assert.equal(s.chatAbierto, true);
  assert.equal(transicion(s, conv('fin')).estado, 'INTERACTING');
  assert.equal(avanzar(s, 61).estado, 'INTERACTING');
});

function directorFalso() {
  const llamadas: string[] = [];
  const ctrl = {
    baseActiva: 'Reposo_Flotar' as string | null,
    playBase: (b: string) => llamadas.push(`base:${b}`),
    hold: (c: string) => llamadas.push(`hold:${c}`),
    release: (c: string) => llamadas.push(`release:${c}`),
    releaseDisparos: () => {},
    playFace: (c: string) => llamadas.push(`face:${c}`),
    stopFace: (c: string) => llamadas.push(`stopface:${c}`),
  };
  const emotion = {
    express: (id: string) => llamadas.push(`emo:${id}`),
    clear: () => {},
    setSoloCara: () => {},
  };
  const director = createRobotDirector({
    ctrl, emotion, gaze: { setEnabled: () => {} }, movement: { setEnabled: () => {} }, idle: { interrumpir: () => {} },
  });
  return { director, llamadas };
}

test('director: WORKING con el chat cerrado = cara de concentración, sin tocar la tablet', () => {
  const { director, llamadas } = directorFalso();
  const previo = transicion(reposo(), conv('pensar'));
  const actual = transicion(previo, conv('trabajar'));
  llamadas.length = 0;
  director.alCambiar(previo, actual);
  assert.deepEqual(llamadas, ['emo:concentracion']);
});

test('director: WORKING con el chat abierto = solo cara; no suelta ni pone clips de tablet', () => {
  const { director, llamadas } = directorFalso();
  const previo = transicion(chatAbierto(), conv('pensar'));
  const actual = transicion(previo, conv('trabajar'));
  llamadas.length = 0;
  director.alCambiar(previo, actual);
  assert.ok(llamadas.includes('emo:concentracion'));
  assert.ok(!llamadas.some((l) => l.startsWith('base:')), `no debe mover la tablet: ${llamadas}`);
});

test('director: al salir de WORKING vuelve la cara de pensar', () => {
  const { director, llamadas } = directorFalso();
  const w = transicion(reposo(), conv('trabajar'));
  const t = transicion(w, conv('pensar'));
  llamadas.length = 0;
  director.alCambiar(w, t);
  assert.deepEqual(llamadas, ['emo:pensamiento']);
});

function maquinaTablet(estado: string, chatAbierto = false) {
  return { state: { estado, secuencia: null as unknown, chatAbierto }, dispatch: () => {} };
}

test('guarda de tablet: WORKING con el chat cerrado la saca, la mantiene y la guarda al terminar', () => {
  const bases: string[] = [];
  const ctrl = { baseActiva: 'Reposo_Flotar' as string | null, playBase: (b: string) => { bases.push(b); ctrl.baseActiva = b; } };
  const m = maquinaTablet('WORKING');
  const guarda = crearGuardaTablet(ctrl, m);
  guarda.tick();
  assert.deepEqual(bases, ['Tablet_Sacar']);
  guarda.tick();                                  // aún sacándola: no se repite
  assert.deepEqual(bases, ['Tablet_Sacar']);
  ctrl.baseActiva = 'Tablet_Sostener';           // el clip encadena solo
  guarda.tick();
  assert.deepEqual(bases, ['Tablet_Sacar'], 'sigue en la mano mientras trabaja');
  m.state.estado = 'THINKING';
  guarda.tick(0.1);
  assert.deepEqual(bases, ['Tablet_Sacar'], 'pensando espera la gracia');
  guarda.tick(GRACIA_TABLET_S);                   // vence la gracia (F3: antes guardaba al instante)
  assert.deepEqual(bases, ['Tablet_Sacar', 'Tablet_Guardar']);
});

function tabletEnMano(estado: string) {
  const bases: string[] = [];
  const ctrl = { baseActiva: 'Tablet_Sostener' as string | null, playBase: (b: string) => { bases.push(b); ctrl.baseActiva = b; } };
  const m = maquinaTablet(estado);
  return { bases, ctrl, m, guarda: crearGuardaTablet(ctrl, m) };
}

test('guarda de tablet: WORKING -> THINKING -> WORKING dentro de la gracia no anima nada', () => {
  const { bases, m, guarda } = tabletEnMano('WORKING');
  guarda.tick(0.03);
  m.state.estado = 'THINKING';
  for (let t = 0; t < GRACIA_TABLET_S - 0.5; t += 0.1) guarda.tick(0.1);
  m.state.estado = 'WORKING';
  guarda.tick(0.03);
  assert.deepEqual(bases, [], 'ni Guardar ni Sacar: sigue en Tablet_Sostener');
  // La gracia se rearma en cada WORKING: un segundo pensar de casi toda la gracia tampoco guarda.
  m.state.estado = 'THINKING';
  for (let t = 0; t < GRACIA_TABLET_S - 0.5; t += 0.1) guarda.tick(0.1);
  assert.deepEqual(bases, []);
});

test('guarda de tablet: pensando más allá de la gracia la guarda', () => {
  const { bases, m, guarda } = tabletEnMano('WORKING');
  guarda.tick(0.03);
  m.state.estado = 'THINKING';
  for (let t = 0; t < GRACIA_TABLET_S - 0.2; t += 0.1) guarda.tick(0.1);
  assert.deepEqual(bases, []);
  guarda.tick(0.3);
  assert.deepEqual(bases, ['Tablet_Guardar']);
});

test('guarda de tablet: a cualquier otro estado la guarda al instante (sin gracia)', () => {
  for (const estado of ['IDLE', 'SPEAKING', 'LISTENING']) {
    const { bases, m, guarda } = tabletEnMano('WORKING');
    guarda.tick(0.03);
    m.state.estado = estado;
    guarda.tick(0.03);
    assert.deepEqual(bases, ['Tablet_Guardar'], estado);
  }
});

test('guarda de tablet: THINKING sin WORKING previo la guarda al instante', () => {
  const { bases, guarda } = tabletEnMano('THINKING');
  guarda.tick(0.03);
  assert.deepEqual(bases, ['Tablet_Guardar']);
});

test('guarda de tablet: WORKING con el chat abierto no la saca (ya está en Conversar)', () => {
  const bases: string[] = [];
  const ctrl = { baseActiva: 'Tablet_Conversar' as string | null, playBase: (b: string) => bases.push(b) };
  crearGuardaTablet(ctrl, maquinaTablet('WORKING', true)).tick();
  assert.deepEqual(bases, []);
});

test('la emoción de Claude espera mientras el robot trabaja y se aplica después', () => {
  const expresadas: string[] = [];
  const oyentes: ((p: MachineState, a: MachineState) => void)[] = [];
  const rig = {
    dispatch: () => {},
    emotion: { express: (id: string) => expresadas.push(id) },
    machine: {
      state: { estado: 'WORKING', entrada: 1 } as { estado: string; entrada: number },
      subscribe: (fn: (p: MachineState, a: MachineState) => void) => { oyentes.push(fn); return () => {}; },
    },
  };
  const e = crearEmocionPuente(rig as never);
  e.poner('felicidad', 1);
  assert.deepEqual(expresadas, [], 'no pisa la cara de concentración');
  assert.equal(e.estado().pendiente, 'felicidad');
});

test('la máquina real avisa a sus oyentes al entrar en WORKING', () => {
  const m = new RobotMachine();
  m.dispatch({ tipo: 'LISTO' });
  const vistos: string[] = [];
  m.subscribe((_p, a) => vistos.push(a.estado));
  m.dispatch(conv('trabajar'));
  assert.deepEqual(vistos, ['WORKING']);
});

function senal<A extends unknown[]>() {
  const fns: ((...a: A) => void)[] = [];
  return { connect: (f: (...a: A) => void) => fns.push(f), emit: (...a: A) => fns.forEach((f) => f(...a)) };
}

test('el puente valida el estado working y la etiqueta de trabajo', () => {
  const robot = { estado: senal<[unknown]>(), nivel: senal<[unknown]>(), cursor: senal<[unknown, unknown]>(), sinCursor: senal<[]>(), trabajo: senal<[unknown]>() };
  const visto: unknown[] = [];
  enlazar(robot, {
    alEstado: (e) => visto.push(['estado', e]),
    alNivel: () => {}, alCursor: () => {}, alSinCursor: () => {}, alVuelo: () => {}, alChat: () => {},
    alMensaje: () => {}, alToken: () => {}, alFinRespuesta: () => {}, alMicrofono: () => {}, alEmocion: () => {}, alEncuadre: () => {},
    alTrabajo: (t) => visto.push(['trabajo', t]),
  });
  robot.estado.emit('working');
  robot.trabajo.emit('Abre una aplicación');
  robot.trabajo.emit('  con\x00 control\n\tes ');
  robot.trabajo.emit('x'.repeat(500));
  for (const malo of [42, null, undefined, {}, '', '   ', '\x00\x01']) robot.trabajo.emit(malo);
  assert.deepEqual(visto.slice(0, 4), [
    ['estado', 'working'],
    ['trabajo', 'Abre una aplicación'],
    ['trabajo', 'con control es'],
    ['trabajo', 'x'.repeat(MAX_TRABAJO)],
  ]);
  assert.equal(visto.length, 4, 'lo inválido se descarta');
});
