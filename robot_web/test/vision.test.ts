// F7: ver la pantalla = OBSERVING (no WORKING): mira al escritorio, sin tablet, y vuelve al terminar.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { esEstadoJarvis, eventosDeEstado } from '../src/estados.ts';
import { enlazar } from '../src/puente.ts';
import { crearGuardaTablet } from '../src/tablet.ts';
import { createRobotDirector, MIRADA_ESCRITORIO } from '../src/lib/robot/robotDirector.ts';
import {
  avanzar,
  estadoInicial,
  LIMITE_OBSERVAR_S,
  transicion,
  type MachineState,
  type RobotEvent,
} from '../src/lib/robot/robotMachine.ts';

const reposo = (): MachineState => transicion(estadoInicial(), { tipo: 'LISTO' });
type Fase = 'escuchar' | 'pensar' | 'trabajar' | 'hablar' | 'observar' | 'fin';
const conv = (fase: Fase): RobotEvent => ({ tipo: 'CONVERSACION', fase });
const chatAbierto = (): MachineState => avanzar(transicion(reposo(), { tipo: 'CLIC', directo: true }), 10);

test('observing es un estado válido y se traduce a la fase observar', () => {
  assert.ok(esEstadoJarvis('observing'));
  assert.deepEqual(eventosDeEstado('observing'), [{ tipo: 'CONVERSACION', fase: 'observar' }]);
});

test('observar desde pensar entra en OBSERVING y pensar de nuevo vuelve a THINKING', () => {
  const pensando = transicion(reposo(), conv('pensar'));
  const viendo = transicion(pensando, conv('observar'));
  assert.equal(viendo.estado, 'OBSERVING');
  assert.equal(viendo.viendo, true);
  const vuelta = transicion(viendo, conv('pensar'));
  assert.equal(vuelta.estado, 'THINKING');
  assert.equal(vuelta.viendo, false);
  assert.equal(transicion(viendo, conv('fin')).estado, 'IDLE');
  assert.equal(transicion(viendo, conv('fin')).viendo, false);
});

test('observar desde reposo entra, y repetirlo solo reinicia el watchdog (60 s)', () => {
  let s = transicion(reposo(), conv('observar'));
  assert.equal(s.estado, 'OBSERVING');
  const entrada = s.entrada;
  s = avanzar(s, 50);
  s = transicion(s, conv('observar'));
  assert.equal(s.entrada, entrada);
  assert.equal(s.restante, LIMITE_OBSERVAR_S);
  assert.equal(LIMITE_OBSERVAR_S, 60);
  assert.equal(avanzar(s, 59).estado, 'OBSERVING');
  const fin = avanzar(s, 61);
  assert.equal(fin.estado, 'IDLE');
  assert.equal(fin.viendo, false);
});

test('mientras ve, ni una emoción, ni el cursor inactivo, ni dormir lo desplazan', () => {
  const v = transicion(reposo(), conv('observar'));
  for (const ev of [
    { tipo: 'EMOCION', estado: 'SLEEPY' },
    { tipo: 'EMOCION', estado: 'HAPPY' },
    { tipo: 'CURSOR_INACTIVO' },
    { tipo: 'DORMIR' },
  ] as RobotEvent[]) {
    const s = transicion(v, ev);
    assert.equal(s.estado, 'OBSERVING', JSON.stringify(ev));
    assert.equal(s.viendo, true);
  }
});

test('la visión pedida es conversación como WORKING (misma prioridad); la continua no pisa SPEAKING/LISTENING desde Python', () => {
  assert.equal(transicion(transicion(reposo(), conv('hablar')), conv('observar')).estado, 'OBSERVING');
  // Una emoción de prioridad menor no la desplaza, como en cualquier estado de conversación.
  assert.equal(transicion(transicion(reposo(), conv('observar')), { tipo: 'CURSOR_ACTIVO' }).estado, 'OBSERVING');
});

test('con el chat abierto entra y al terminar vuelve a INTERACTING (fin y watchdog)', () => {
  const s = transicion(chatAbierto(), conv('observar'));
  assert.equal(s.estado, 'OBSERVING');
  assert.equal(s.chatAbierto, true);
  assert.equal(transicion(s, conv('fin')).estado, 'INTERACTING');
  assert.equal(avanzar(s, 61).estado, 'INTERACTING');
});

function directorFalso(miradaEscritorio?: () => { x: number; y: number } | null | undefined) {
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
  const emotion = { express: (id: string) => llamadas.push(`emo:${id}`), clear: () => {}, setSoloCara: () => {} };
  const gaze = {
    setEnabled: () => {},
    setReposo: (x: number, y: number) => llamadas.push(`mirar:${x},${y}`),
    clearReposo: () => llamadas.push('mirar:libre'),
  };
  const director = createRobotDirector({
    ctrl, emotion, gaze, movement: { setEnabled: () => {} }, idle: { interrumpir: () => llamadas.push('idle:cortar') },
    miradaEscritorio,
  });
  return { director, llamadas };
}

test('director: OBSERVING por visión corta el idle, mira al escritorio y pone cara de curiosidad, sin tablet', () => {
  const { director, llamadas } = directorFalso();
  const previo = transicion(reposo(), conv('pensar'));
  const actual = transicion(previo, conv('observar'));
  llamadas.length = 0;
  director.alCambiar(previo, actual);
  assert.deepEqual(llamadas, ['idle:cortar', `mirar:${MIRADA_ESCRITORIO.x},${MIRADA_ESCRITORIO.y}`, 'emo:curiosidad']);
  assert.ok(MIRADA_ESCRITORIO.x < 0 && MIRADA_ESCRITORIO.y < 0, 'arriba-izquierda: la ventana está abajo a la derecha');
});

test('director: al observar mira hacia donde Python dice que está el escritorio', () => {
  const { director, llamadas } = directorFalso(() => ({ x: 0.7, y: 0.3 }));   // ventana arriba a la izquierda
  const previo = transicion(reposo(), conv('pensar'));
  llamadas.length = 0;
  director.alCambiar(previo, transicion(previo, conv('observar')));
  assert.ok(llamadas.includes('mirar:0.7,0.3'), llamadas.join());
  assert.ok(!llamadas.includes(`mirar:${MIRADA_ESCRITORIO.x},${MIRADA_ESCRITORIO.y}`));
});

test('director: sin dirección de Python (o inválida) cae a la constante MIRADA_ESCRITORIO', () => {
  const casos: (() => { x: number; y: number } | null | undefined)[] = [
    () => null, () => undefined, () => ({ x: Number.NaN, y: 0.2 }), () => ({ x: 0.1, y: Number.POSITIVE_INFINITY }),
  ];
  for (const dir of casos) {
    const { director, llamadas } = directorFalso(dir);
    const previo = transicion(reposo(), conv('pensar'));
    llamadas.length = 0;
    director.alCambiar(previo, transicion(previo, conv('observar')));
    assert.ok(llamadas.includes(`mirar:${MIRADA_ESCRITORIO.x},${MIRADA_ESCRITORIO.y}`), llamadas.join());
  }
});

test('puente: miradaEscritorio llega acotada y lo no numérico se descarta', () => {
  const fns: ((...a: unknown[]) => void)[] = [];
  const sen = { connect: (f: (...a: unknown[]) => void) => fns.push(f) };
  const nada = { connect: () => {} };
  const robot = { estado: nada, nivel: nada, cursor: nada, sinCursor: nada, miradaEscritorio: sen };
  const vistos: [number, number][] = [];
  enlazar(robot as never, {
    alEstado: () => {}, alNivel: () => {}, alCursor: () => {}, alSinCursor: () => {}, alVuelo: () => {}, alChat: () => {},
    alMensaje: () => {}, alToken: () => {}, alFinRespuesta: () => {}, alMicrofono: () => {}, alEmocion: () => {}, alEncuadre: () => {},
    alMiradaEscritorio: (x, y) => vistos.push([x, y]),
  });
  for (const [x, y] of [[-0.85, -0.42], [5, -5], [Number.NaN, 0], ['1', 0], [null, undefined], [0, Number.POSITIVE_INFINITY]]) {
    fns.forEach((f) => f(x, y));
  }
  assert.deepEqual(vistos, [[-0.85, -0.42], [1, -1]]);
});

test('director: al terminar la visión suelta la mirada y vuelve la cara de pensar', () => {
  const { director, llamadas } = directorFalso();
  const viendo = transicion(transicion(reposo(), conv('pensar')), conv('observar'));
  const pensando = transicion(viendo, conv('pensar'));
  llamadas.length = 0;
  director.alCambiar(viendo, pensando);
  assert.ok(llamadas.includes('mirar:libre'));
  assert.ok(llamadas.includes('emo:pensamiento'));
  assert.ok(!llamadas.some((l) => l.startsWith('base:')));
});

test('director: con el chat abierto la cara cambia pero no se mueve la mirada ni la tablet', () => {
  const { director, llamadas } = directorFalso();
  const previo = transicion(chatAbierto(), conv('pensar'));
  const actual = transicion(previo, conv('observar'));
  llamadas.length = 0;
  director.alCambiar(previo, actual);
  assert.ok(llamadas.includes('emo:curiosidad'));
  assert.ok(!llamadas.some((l) => l.startsWith('mirar:') || l.startsWith('base:')), llamadas.join());
  llamadas.length = 0;
  director.alCambiar(actual, transicion(actual, conv('pensar')));
  assert.ok(!llamadas.some((l) => l.startsWith('base:')), 'no retira la tablet con el chat abierto');
});

test('director: el OBSERVING de reposo (sin visión) sigue siendo neutro y no toca la mirada', () => {
  const { director, llamadas } = directorFalso();
  const idle = reposo();
  const obs = transicion(idle, { tipo: 'CURSOR_ACTIVO' });
  llamadas.length = 0;
  director.alCambiar(idle, obs);
  assert.ok(!llamadas.some((l) => l.startsWith('mirar:') || l === 'emo:curiosidad'), llamadas.join());
});

test('guarda de tablet: no saca la tablet en OBSERVING por visión', () => {
  const bases: string[] = [];
  const ctrl = { baseActiva: 'Reposo_Flotar' as string | null, playBase: (b: string) => bases.push(b) };
  const m = { state: transicion(reposo(), conv('observar')), dispatch: () => {} };
  const guarda = crearGuardaTablet(ctrl, m);
  guarda.tick(0.1);
  guarda.tick(5);
  assert.deepEqual(bases, []);
});
