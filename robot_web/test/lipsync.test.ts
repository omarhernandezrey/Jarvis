import { test } from 'node:test';
import assert from 'node:assert/strict';
import { BocaVoz, CADUCIDAD_MS } from '../src/lib/robot/lipsync.ts';
import { FaceController, type FaceCtrl } from '../src/lib/robot/faceController.ts';
import { BOCAS } from '../src/lib/robot/emotionDefs.ts';
import { enlazar, type Manejadores } from '../src/puente.ts';

const DT = 1 / 60;

test('BocaVoz: sin datos o con datos caducados devuelve null', () => {
  const b = new BocaVoz();
  assert.equal(b.muestra(1000, DT), null);
  b.poner(1, 0, 1000);
  assert.notEqual(b.muestra(1000 + CADUCIDAD_MS, DT), null);
  assert.equal(b.muestra(1000 + CADUCIDAD_MS + 1, DT), null);
});

test('BocaVoz: el ataque es más rápido que la caída', () => {
  const sube = new BocaVoz();
  sube.poner(1, 0, 0);
  const alSubir = sube.muestra(0, DT)!.abierta;

  const baja = new BocaVoz();
  baja.poner(1, 0, 0);
  for (let i = 0; i < 60; i++) baja.muestra(0, DT); // ya abierta del todo
  const abierta = baja.muestra(0, DT)!.abierta;
  baja.poner(0, 0, 0);
  const alBajar = abierta - baja.muestra(0, DT)!.abierta;
  assert.ok(alSubir > alBajar, `subida ${alSubir} vs bajada ${alBajar}`);
  assert.ok(alSubir > 0.4 && alBajar > 0);
});

test('BocaVoz: mapeo abierta = a(1-0.6r), o = a*r, y descarta valores no finitos', () => {
  const b = new BocaVoz();
  b.poner(0.8, 0.5, 0);
  let m = b.muestra(0, DT)!;
  for (let i = 0; i < 120; i++) m = b.muestra(0, DT)!;
  assert.ok(Math.abs(m.abierta - 0.8 * (1 - 0.3)) < 1e-3);
  assert.ok(Math.abs(m.o - 0.4) < 1e-3);
  b.poner(Number.NaN, 1, 0);
  m = b.muestra(0, DT)!;
  assert.ok(Math.abs(m.o - 0.4) < 1e-3, 'el NaN no pisó el dato anterior');
});

function cara() {
  const nombres = [...BOCAS, 'ojos_cerrado', 'mirada_izquierda'];
  const dict: Record<string, number> = {};
  nombres.forEach((n, i) => (dict[n] = i));
  return { morphTargetInfluences: nombres.map(() => 0), morphTargetDictionary: dict };
}
function ctrl() {
  const corriendo = new Set<string>(['Hablar_Boca']);
  const llamadas: string[] = [];
  const c: FaceCtrl = {
    playFace: (n) => { corriendo.add(n); llamadas.push(`play:${n}`); },
    stopFace: (n) => { corriendo.delete(n); llamadas.push(`stop:${n}`); },
    isFaceRunning: (n) => corriendo.has(n),
  };
  return { c, corriendo, llamadas };
}

test('cara con setBocaVoz: para Hablar_Boca, escribe los morphs y deja la sonrisa a 0', () => {
  const m = cara();
  const { c, corriendo } = ctrl();
  const f = new FaceController({ ctrl: c, cara: m, parpadeoAuto: false });
  f.setEmocion('felicidad', 1); // trae boca_sonrisa
  for (let i = 0; i < 30; i++) f.apply(DT);
  f.setBocaVoz({ abierta: 0.7, o: 0.2 });
  assert.equal(corriendo.has('Hablar_Boca'), false);
  f.apply(DT);
  const v = (n: string) => m.morphTargetInfluences[m.morphTargetDictionary[n]];
  assert.ok(Math.abs(v('boca_abierta') - 0.7) < 1e-9);
  assert.ok(Math.abs(v('boca_o') - 0.2) < 1e-9);
  assert.equal(v('boca_sonrisa'), 0);
  for (let i = 0; i < 60; i++) f.apply(DT);
  for (const b of ['boca_neutra', 'boca_triste', 'boca_lado', 'boca_sonrisa']) assert.ok(v(b) < 0.01, b);
});

test('cara con setBocaVoz(null): comportamiento previo (Hablar_Boca manda y no se toca el clip)', () => {
  const m = cara();
  const { c, corriendo, llamadas } = ctrl();
  const f = new FaceController({ ctrl: c, cara: m, parpadeoAuto: false });
  f.setBocaVoz({ abierta: 1, o: 0 });
  f.setBocaVoz(null);
  corriendo.add('Hablar_Boca');
  llamadas.length = 0;
  f.setBocaVoz(null);
  f.apply(DT);
  assert.equal(corriendo.has('Hablar_Boca'), true);
  assert.deepEqual(llamadas, []);
  assert.equal(m.morphTargetInfluences[m.morphTargetDictionary.boca_abierta], 0);
});

function senal<A extends unknown[]>() {
  const fns: ((...a: A) => void)[] = [];
  return { connect: (f: (...a: A) => void) => fns.push(f), emit: (...a: A) => fns.forEach((f) => f(...a)) };
}

test('puente: boca válida llega acotada; NaN o tipos raros se descartan', () => {
  const robot = { estado: senal<[unknown]>(), nivel: senal<[unknown]>(), cursor: senal<[unknown, unknown]>(), sinCursor: senal<[]>(), boca: senal<[unknown, unknown]>() };
  const nada = () => {};
  const visto: [number, number][] = [];
  const m: Manejadores = {
    alEstado: nada, alNivel: nada, alCursor: nada, alSinCursor: nada, alVuelo: nada, alChat: nada,
    alEncuadre: nada, alMensaje: nada, alToken: nada, alFinRespuesta: nada, alMicrofono: nada, alEmocion: nada,
    alBoca: (a, r) => visto.push([a, r]),
  };
  enlazar(robot, m);
  robot.boca.emit(0.5, 0.25);
  robot.boca.emit(3, -2);
  robot.boca.emit(Number.NaN, 0.5);
  robot.boca.emit(0.5, Number.POSITIVE_INFINITY);
  robot.boca.emit('x', null);
  assert.deepEqual(visto, [[0.5, 0.25], [1, 0]]);
});
