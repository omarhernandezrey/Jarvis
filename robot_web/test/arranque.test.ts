import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  crearEncendido, DURACION_LUCES_S, DURACION_SALUDO_S, empujeEncendido, factorLuz,
} from '../src/arranque.ts';

function ctrlFalso(inicial: string | null) {
  let base = inicial;
  const llamadas: string[] = [];
  return {
    llamadas,
    poner(b: string | null) { base = b; },
    get baseActiva() { return base; },
    playBase(n: string) { base = n; llamadas.push(n); },
  };
}

test('el fundido de luces sube de 0 a 1 de forma monótona', () => {
  assert.equal(factorLuz(-1), 0);
  assert.equal(factorLuz(Number.NaN), 0);
  assert.equal(factorLuz(DURACION_LUCES_S), 1);
  assert.equal(factorLuz(99), 1);
  let previo = 0;
  for (let t = 0; t <= DURACION_LUCES_S; t += 0.1) {
    const f = factorLuz(t);
    assert.ok(f >= previo);
    previo = f;
  }
});

test('el empuje de los propulsores sube, baja y vuelve a 0', () => {
  assert.equal(empujeEncendido(0), 0);
  assert.ok(empujeEncendido(0.5) > 0.9);
  assert.equal(empujeEncendido(5), 0);
});

test('saluda cuando el robot está en reposo y luego vuelve al reposo', () => {
  const luces: number[] = [];
  const ctrl = ctrlFalso('Reposo_Flotar');
  const enc = crearEncendido(ctrl, (f) => luces.push(f));
  enc.iniciar();
  assert.equal(luces[0], 0);
  assert.equal(enc.activo, true);
  for (let i = 0; i < 20; i++) enc.tick(0.1);
  assert.deepEqual(ctrl.llamadas, ['Saludo']);
  assert.equal(luces.at(-1), 1);
  for (let i = 0; i < DURACION_SALUDO_S * 10 + 5; i++) enc.tick(0.1);
  assert.deepEqual(ctrl.llamadas, ['Saludo', 'Reposo_Flotar']);
  assert.equal(enc.activo, false);
  assert.equal(enc.luz, 1);
});

test('espera a que se guarde la tablet antes de saludar', () => {
  const ctrl = ctrlFalso('Tablet_Sostener');
  const enc = crearEncendido(ctrl, () => {});
  enc.iniciar();
  for (let i = 0; i < 30; i++) enc.tick(0.1);
  assert.deepEqual(ctrl.llamadas, []);
  ctrl.poner('Reposo_Flotar');
  enc.tick(0.1);
  assert.deepEqual(ctrl.llamadas, ['Saludo']);
});

test('con la tablet en uso pasado el plazo no la interrumpe', () => {
  const ctrl = ctrlFalso('Tablet_Conversar');
  const enc = crearEncendido(ctrl, () => {});
  enc.iniciar();
  for (let i = 0; i < 80; i++) enc.tick(0.1);
  assert.deepEqual(ctrl.llamadas, []);
  assert.equal(enc.activo, false);
});
