import { test } from 'node:test';
import assert from 'node:assert/strict';
import { ESTADOS_JARVIS, esEstadoJarvis, eventosDeEstado } from '../src/estados.ts';
import { factorReactor } from '../src/reactor.ts';
import { enlazar, MAX_TEXTO } from '../src/puente.ts';
import { crearGuardaTablet } from '../src/tablet.ts';
import { crearVuelo } from '../src/vuelo.ts';

test('cada estado de Jarvis se traduce a su fase de conversación', () => {
  assert.deepEqual(eventosDeEstado('listening'), [{ tipo: 'CONVERSACION', fase: 'escuchar' }]);
  assert.deepEqual(eventosDeEstado('thinking'), [{ tipo: 'CONVERSACION', fase: 'pensar' }]);
  assert.deepEqual(eventosDeEstado('speaking'), [{ tipo: 'CONVERSACION', fase: 'hablar' }]);
  assert.deepEqual(eventosDeEstado('idle'), [{ tipo: 'CONVERSACION', fase: 'fin' }]);
});

test('esEstadoJarvis rechaza lo desconocido', () => {
  for (const e of ESTADOS_JARVIS) assert.ok(esEstadoJarvis(e));
  for (const e of ['', 'IDLE', 'hablando', null, 3, undefined]) assert.equal(esEstadoJarvis(e), false);
});

test('el reactor sigue la voz al hablar y late suave en reposo', () => {
  assert.ok(factorReactor(0, 'speaking', 1) > factorReactor(0, 'speaking', 0) + 1);
  for (let t = 0; t < 10; t += 0.37) {
    const f = factorReactor(t, 'idle', 1);
    assert.ok(f >= 0.8 && f <= 1.0, `reposo fuera de rango: ${f}`);
  }
  assert.equal(factorReactor(0, 'speaking', Number.NaN), factorReactor(0, 'speaking', 0));
  assert.equal(factorReactor(0, 'speaking', 7), factorReactor(0, 'speaking', 1));
});

function senal<A extends unknown[]>() {
  const fns: ((...a: A) => void)[] = [];
  return { connect: (f: (...a: A) => void) => fns.push(f), emit: (...a: A) => fns.forEach((f) => f(...a)) };
}

test('el puente valida y acota lo que llega de Python', () => {
  const robot = { estado: senal<[unknown]>(), nivel: senal<[unknown]>(), cursor: senal<[unknown, unknown]>(), sinCursor: senal<[]>(), listo: () => (avisado = true) };
  let avisado = false;
  const visto: unknown[] = [];
  enlazar(robot, {
    alEstado: (e) => visto.push(['estado', e]),
    alNivel: (n) => visto.push(['nivel', n]),
    alCursor: (x, y) => visto.push(['cursor', x, y]),
    alSinCursor: () => visto.push(['sin']),
    alVuelo: () => {},
    alChat: () => {},
    alMensaje: () => {},
    alToken: () => {},
    alFinRespuesta: () => {},
    alMicrofono: () => {},
    alEmocion: () => {},
    alEncuadre: () => {},
  });
  assert.ok(avisado, 'debe avisar a Python con listo()');
  robot.estado.emit('raro');
  robot.estado.emit('speaking');
  robot.nivel.emit('0.5');
  robot.nivel.emit(3);
  robot.cursor.emit(-5, 0.2);
  robot.cursor.emit(Number.NaN, 0);
  robot.sinCursor.emit();
  assert.deepEqual(visto, [['estado', 'speaking'], ['nivel', 1], ['cursor', -1, 0.2], ['sin']]);
});

function robotCompleto() {
  const llamadas: unknown[] = [];
  return {
    llamadas,
    robot: {
      estado: senal<[unknown]>(), nivel: senal<[unknown]>(), cursor: senal<[unknown, unknown]>(), sinCursor: senal<[]>(),
      vuelo: senal<[unknown, unknown]>(), chat: senal<[unknown]>(), mensaje: senal<[unknown, unknown]>(),
      token: senal<[unknown]>(), finRespuesta: senal<[unknown]>(), microfono: senal<[unknown]>(),
      encuadre: senal<[unknown, unknown, unknown, unknown]>(), alejado: () => llamadas.push('alejado'),
      clic: () => llamadas.push('clic'),
      arrastrar: () => llamadas.push('arrastrar'),
      enviar: (t: string) => llamadas.push(['enviar', t]),
      alternarMicrofono: () => llamadas.push('mic'),
      cerrarChat: () => llamadas.push('cerrar'),
    },
  };
}

test('el puente valida chat, vuelo y micrófono, y limpia lo que se envía', () => {
  const { robot, llamadas } = robotCompleto();
  const visto: unknown[] = [];
  const acciones = enlazar(robot, {
    alEstado: () => {}, alNivel: () => {}, alCursor: () => {}, alSinCursor: () => {},
    alVuelo: (x, y) => visto.push(['vuelo', x, y]),
    alChat: (a) => visto.push(['chat', a]),
    alMensaje: (r, t) => visto.push(['msg', r, t]),
    alToken: (t) => visto.push(['tok', t]),
    alFinRespuesta: (t) => visto.push(['fin', t]),
    alMicrofono: (e) => visto.push(['mic', e]),
    alEmocion: () => {},
    alEncuadre: (e) => visto.push(['enc', e]),
  });
  robot.vuelo.emit(4, -0.5);
  robot.vuelo.emit('x', 0);
  robot.chat.emit('true');
  robot.chat.emit(true);
  robot.mensaje.emit('sistema', 'hola');
  robot.mensaje.emit('jarvis', '');
  robot.mensaje.emit('jarvis', '<b>hola</b>');
  robot.token.emit(3);
  robot.token.emit('ho');
  robot.finRespuesta.emit('');
  robot.microfono.emit('grabando');
  robot.microfono.emit('listening');
  assert.deepEqual(visto, [
    ['vuelo', 1, -0.5], ['chat', true], ['msg', 'jarvis', '<b>hola</b>'], ['tok', 'ho'], ['fin', ''], ['mic', 'listening'],
  ]);
  robot.encuadre.emit(300, 360, 130, -40);
  robot.encuadre.emit(0, 360, 1, 1);
  robot.encuadre.emit('a', 360, 1, 1);
  assert.deepEqual(visto.slice(-1), [['enc', { ancho: 300, alto: 360, dx: 130, dy: -40 }]]);
  acciones.enviar('   ');
  acciones.enviar('  qué hora es  ');
  acciones.enviar('x'.repeat(MAX_TEXTO + 50));
  acciones.clic();
  acciones.arrastrar();
  acciones.alternarMicrofono();
  acciones.cerrarChat();
  assert.deepEqual(llamadas.slice(0, 1), [['enviar', 'qué hora es']]);
  assert.equal((llamadas[1] as [string, string])[1].length, MAX_TEXTO);
  assert.deepEqual(llamadas.slice(2), ['clic', 'arrastrar', 'mic', 'cerrar']);
});

function maquinaFalsa(estado = 'IDLE') {
  const eventos: unknown[] = [];
  return {
    eventos,
    state: { estado, secuencia: null as unknown, chatAbierto: false },
    dispatch(ev: unknown) {
      eventos.push(ev);
    },
  };
}

test('la tablet se guarda en reposo (el reactor queda a la vista)', () => {
  const bases: string[] = [];
  const ctrl = { baseActiva: 'Tablet_Sostener' as string | null, playBase: (b: string) => { bases.push(b); ctrl.baseActiva = b; } };
  const m = maquinaFalsa('INITIALIZING');
  const guarda = crearGuardaTablet(ctrl, m);
  guarda.tick();
  assert.deepEqual(bases, [], 'arrancando no se toca: LISTO necesita la tablet en la mano');
  m.state.estado = 'IDLE';
  guarda.tick();
  assert.deepEqual(bases, ['Tablet_Guardar']);
  m.state.estado = 'INTERACTING';
  ctrl.baseActiva = 'Tablet_Sostener';
  guarda.tick();
  assert.deepEqual(bases, ['Tablet_Guardar'], 'con el chat en uso la tablet sigue fuera');
});

test('abrir el chat saca la tablet y después lanza el CLIC', () => {
  const ctrl = { baseActiva: 'Reposo_Flotar' as string | null, playBase: (b: string) => { ctrl.baseActiva = b; } };
  const m = maquinaFalsa();
  const guarda = crearGuardaTablet(ctrl, m);
  guarda.abrir();
  assert.equal(ctrl.baseActiva, 'Tablet_Sacar');
  guarda.tick();
  assert.deepEqual(m.eventos, [], 'todavía la está sacando');
  ctrl.baseActiva = 'Tablet_Sostener'; // el clip encadena solo
  guarda.tick();
  assert.deepEqual(m.eventos, [{ tipo: 'CLIC', directo: true }]);
  guarda.cerrar();
  assert.deepEqual(m.eventos.at(-1), { tipo: 'INTERACCION', fase: 'fin' });
});

test('cerrar mientras la saca cancela la apertura', () => {
  const ctrl = { baseActiva: 'Reposo_Flotar' as string | null, playBase: (b: string) => { ctrl.baseActiva = b; } };
  const m = maquinaFalsa();
  const guarda = crearGuardaTablet(ctrl, m);
  guarda.abrir();
  guarda.cerrar();
  ctrl.baseActiva = 'Tablet_Sostener';
  guarda.tick();
  assert.ok(!m.eventos.some((e) => (e as { tipo: string }).tipo === 'CLIC'));
  assert.equal(ctrl.baseActiva, 'Tablet_Guardar');
});

test('el vuelo inclina hacia donde va y dispara la propulsión al arrancar y parar', () => {
  const pesos = new Map<string, number>();
  const disparos: string[] = [];
  const vuelo = crearVuelo({ setMoveWeight: (c, p) => pesos.set(c, p), fire: (c) => disparos.push(c) });
  vuelo.tick(1 / 30);
  assert.equal(pesos.size, 0, 'quieto no toca los pesos');
  vuelo.poner(1, -0.5);
  for (let i = 0; i < 60; i++) vuelo.tick(1 / 30);
  assert.ok((pesos.get('Mover_Derecha') ?? 0) > 0.9);
  assert.ok((pesos.get('Mover_Arriba') ?? 0) > 0.4);
  assert.equal(pesos.get('Mover_Izquierda') ?? 0, 0);
  assert.deepEqual(disparos, ['Propulsion_Inicio']);
  vuelo.poner(0, 0);
  for (let i = 0; i < 90; i++) vuelo.tick(1 / 30);
  assert.deepEqual(disparos, ['Propulsion_Inicio', 'Propulsion_Fin']);
  assert.ok((pesos.get('Mover_Derecha') ?? 1) < 0.01);
  vuelo.poner(Number.NaN, 7);
  vuelo.tick(1 / 30);
  assert.ok(vuelo.volando, 'NaN cuenta como 0 y 7 se acota a 1');
});
