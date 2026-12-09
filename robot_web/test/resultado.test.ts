// F3: el desenlace de una herramienta se comunica con el cuerpo (cara + gesto breve).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { enlazar, type Manejadores } from '../src/puente.ts';
import { crearResultadoPuente, DESENLACES, REACCION, esDesenlace } from '../src/resultado.ts';
import { EmotionController } from '../src/lib/robot/emotionController.ts';
import { contrato } from '../src/lib/robot/contract.ts';
import { RobotMachine, type RobotEvent } from '../src/lib/robot/robotMachine.ts';

function senal<A extends unknown[]>() {
  const fns: ((...a: A) => void)[] = [];
  return { connect: (f: (...a: A) => void) => fns.push(f), emit: (...a: A) => fns.forEach((f) => f(...a)) };
}

test('el puente solo deja pasar verificado, fallo e incierto', () => {
  const robot = { estado: senal<[unknown]>(), nivel: senal<[unknown]>(), cursor: senal<[unknown, unknown]>(), sinCursor: senal<[]>(), resultado: senal<[unknown]>() };
  const visto: string[] = [];
  const nada = () => {};
  const m: Manejadores = {
    alEstado: nada, alNivel: nada, alCursor: nada, alSinCursor: nada, alVuelo: nada, alChat: nada, alEncuadre: nada,
    alMensaje: nada, alToken: nada, alFinRespuesta: nada, alMicrofono: nada, alEmocion: nada,
    alResultado: (d) => visto.push(d),
  };
  enlazar(robot, m);
  for (const d of DESENLACES) robot.resultado.emit(d);
  for (const malo of ['hecho', 'Fallo', '', 'ok', null, undefined, 3, {}, '__proto__']) robot.resultado.emit(malo);
  assert.deepEqual(visto, ['verificado', 'fallo', 'incierto']);
  assert.equal(esDesenlace('hecho'), false);
});

/** Máquina REAL + EmotionController REAL; solo la animación y la cara son registros. */
function montaje() {
  const llamadas: string[] = [];
  const ctrl = {
    fire: (c: string) => llamadas.push(`fire:${c}`),
    hold: (c: string) => llamadas.push(`hold:${c}`),
    release: (c: string) => llamadas.push(`release:${c}`),
    playFace: () => {},
  };
  const caras: string[] = [];
  const emotion = new EmotionController(ctrl, { setEmocion: (id: string) => caras.push(id) });
  const machine = new RobotMachine();
  machine.dispatch({ tipo: 'LISTO' });
  const puente = crearResultadoPuente({ emotion, machine });
  const ir = (fase: 'escuchar' | 'pensar' | 'trabajar' | 'hablar' | 'fin') =>
    machine.dispatch({ tipo: 'CONVERSACION', fase } as RobotEvent);
  return { llamadas, caras, puente, machine, ir };
}

test('cada desenlace dispara su cara y su clip', () => {
  const casos: [typeof DESENLACES[number], string, string][] = [
    ['verificado', 'celebracion', 'fire:Gesto_Celebrar'],
    ['fallo', 'desconcierto', 'fire:Gesto_Confuso'],
    ['incierto', 'curiosidad', 'hold:Gesto_Curioso'],
  ];
  for (const [d, cara, clip] of casos) {
    const { llamadas, caras, puente, ir } = montaje();
    ir('trabajar');
    assert.equal(puente.poner(d), true, d);
    assert.deepEqual(caras, [cara], d);
    assert.deepEqual(llamadas, [clip], d);
    assert.equal(puente.estado().activa, d);
  }
  assert.ok(contrato.clips.Gesto_Celebrar && contrato.clips.Gesto_Confuso && contrato.clips.Gesto_Curioso);
});

test('las reacciones duran entre 1,5 y 2,5 s', () => {
  for (const d of DESENLACES) assert.ok(REACCION[d].duracion >= 1.5 && REACCION[d].duracion <= 2.5, d);
});

test('no interrumpe SPEAKING ni LISTENING: se descarta', () => {
  for (const fase of ['hablar', 'escuchar'] as const) {
    const { llamadas, caras, puente, ir } = montaje();
    ir(fase);
    assert.equal(puente.poner('verificado'), false, fase);
    assert.deepEqual([llamadas, caras, puente.estado().activa], [[], [], null], fase);
  }
});

test('si empieza a hablar o a escuchar durante la reacción, se corta y no se repone', () => {
  for (const fase of ['hablar', 'escuchar'] as const) {
    const { caras, puente, ir } = montaje();
    ir('trabajar');
    puente.poner('fallo');
    ir(fase);
    caras.length = 0;
    assert.equal(puente.estado().activa, null, fase);
    puente.tick(10);
    assert.deepEqual(caras, [], 'no pisa la emoción de Claude');
  }
});

test('WORKING -> THINKING repone la cara del resultado (solo cara si el clip es de disparo) hasta que vence', () => {
  const { llamadas, caras, puente, ir } = montaje();
  ir('trabajar');
  puente.poner('verificado');
  llamadas.length = 0;
  caras.length = 0;
  ir('pensar');                                  // el director del rig real pondría 'pensamiento'
  assert.deepEqual(caras, ['celebracion']);
  assert.deepEqual(llamadas, [], 'el clip Celebrar no se relanza');
  caras.length = 0;
  puente.tick(1);
  assert.deepEqual(caras, []);
  puente.tick(REACCION.verificado.duracion);     // vence: vuelve la cara de pensar
  assert.deepEqual(caras, ['pensamiento']);
  assert.equal(puente.estado().activa, null);
});

test('durante la reacción, un nuevo WORKING mantiene la cara del resultado', () => {
  const { caras, puente, ir } = montaje();
  ir('trabajar');
  puente.poner('incierto');
  ir('pensar');
  ir('trabajar');
  assert.equal(caras.at(-1), 'curiosidad');
});

test('en reposo la reacción se muestra y al vencer vuelve a neutra', () => {
  const { caras, puente } = montaje();
  assert.equal(puente.poner('fallo'), true);
  puente.tick(REACCION.fallo.duracion + 0.1);
  assert.deepEqual(caras, ['desconcierto', 'neutra']);
});
