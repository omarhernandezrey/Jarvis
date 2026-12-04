import { test } from 'node:test';
import assert from 'node:assert/strict';
import { ESTADOS_JARVIS, esEstadoJarvis, eventosDeEstado } from '../src/estados.ts';
import { factorReactor } from '../src/reactor.ts';
import { enlazar } from '../src/puente.ts';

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
