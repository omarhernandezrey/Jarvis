import { test } from 'node:test';
import assert from 'node:assert/strict';
import { crearEmocionPuente, DURACION_EMOCION_S, EMOCIONES, esEmocionDeContrato, ESTADO_DE_EMOCION } from '../src/emocion.ts';
import { enlazar, type Manejadores } from '../src/puente.ts';
import { contrato } from '../src/lib/robot/contract.ts';
import { EmotionController } from '../src/lib/robot/emotionController.ts';
import { createRobotDirector } from '../src/lib/robot/robotDirector.ts';
import { ESTADOS_EMOCION, RobotMachine } from '../src/lib/robot/robotMachine.ts';

function senal<A extends unknown[]>() {
  const fns: ((...a: A) => void)[] = [];
  return { connect: (f: (...a: A) => void) => fns.push(f), emit: (...a: A) => fns.forEach((f) => f(...a)) };
}

function manejadores(alEmocion: Manejadores['alEmocion']): Manejadores {
  const nada = () => {};
  return {
    alEstado: nada, alNivel: nada, alCursor: nada, alSinCursor: nada, alVuelo: nada, alChat: nada,
    alEncuadre: nada, alMensaje: nada, alToken: nada, alFinRespuesta: nada, alMicrofono: nada, alEmocion,
  };
}

test('el puente solo deja pasar emociones del contrato con intensidad 0..1', () => {
  const robot = {
    estado: senal<[unknown]>(), nivel: senal<[unknown]>(), cursor: senal<[unknown, unknown]>(), sinCursor: senal<[]>(),
    emocion: senal<[unknown, unknown]>(),
  };
  const visto: [string, number][] = [];
  enlazar(robot, manejadores((n, i) => visto.push([n, i])));

  for (const nombre of EMOCIONES) robot.emocion.emit(nombre, 1);
  assert.deepEqual(visto.map(([n]) => n), Object.keys(contrato.emociones));
  visto.length = 0;

  robot.emocion.emit('felicidad', 0);
  robot.emocion.emit('felicidad', 0.4);
  assert.deepEqual(visto, [['felicidad', 0], ['felicidad', 0.4]]);
  visto.length = 0;

  // Nombres fuera del contrato: alias, compuestas del controlador, mayúsculas, tipos raros.
  for (const nombre of ['feliz', 'neutra', 'timidez', 'guino_izq', 'Felicidad', '', 'toString', '__proto__', null, 7, undefined]) {
    robot.emocion.emit(nombre, 1);
  }
  // Intensidad fuera de rango o que no es un número: se rechaza, no se acota.
  for (const i of [-0.01, 1.01, 5, Number.NaN, Number.POSITIVE_INFINITY, '0.5', true, null, undefined]) {
    robot.emocion.emit('felicidad', i);
  }
  assert.deepEqual(visto, []);
  assert.equal(esEmocionDeContrato('felicidad'), true);
  assert.equal(esEmocionDeContrato('neutra'), false);
});

test('cada emoción con estado propio apunta a un estado de emoción de la máquina', () => {
  for (const [nombre, estado] of Object.entries(ESTADO_DE_EMOCION)) {
    assert.ok(esEmocionDeContrato(nombre), nombre);
    assert.ok((ESTADOS_EMOCION as readonly string[]).includes(estado), `${nombre} -> ${estado}`);
  }
});

/** Máquina, director y controlador de emoción REALES; solo la animación es un registro. */
function montaje() {
  const registro: string[] = [];
  const ctrl = {
    baseActiva: 'Tablet_Sostener' as string | null,
    playBase: (n: string) => void registro.push(`base:${n}`),
    hold: (n: string, peso = 1) => void registro.push(`hold:${n}:${peso.toFixed(2)}`),
    fire: (n: string, peso = 1) => void registro.push(`fire:${n}:${peso.toFixed(2)}`),
    release: (n: string) => void registro.push(`release:${n}`),
    releaseDisparos: () => void registro.push('releaseDisparos'),
    playFace: (n: string) => void registro.push(`cara:${n}`),
    stopFace: (n: string) => void registro.push(`stopCara:${n}`),
  };
  const cara = { emocion: 'neutra', intensidad: 1 };
  const face = {
    setEmocion: (id: string, intensidad = 1) => {
      cara.emocion = id;
      cara.intensidad = intensidad;
    },
  };
  const machine = new RobotMachine();
  const emotion = new EmotionController(ctrl as never, face as never);
  const director = createRobotDirector({ ctrl: ctrl as never, emotion, gaze: { setEnabled: () => {} } });
  // Mismo orden que robotRig: primero el director, después el puente de emoción.
  machine.subscribe((p, a) => director.alCambiar(p, a));
  const rig = { dispatch: (ev: Parameters<RobotMachine['dispatch']>[0]) => machine.dispatch(ev), emotion, machine };
  const puente = crearEmocionPuente(rig);
  machine.dispatch({ tipo: 'LISTO' });
  registro.length = 0;
  const avanzar = (s: number) => {
    for (let t = 0; t < s; t += 0.05) {
      machine.tick(0.05);
      emotion.tick(0.05);
      puente.tick(0.05);
    }
  };
  return { machine, emotion, puente, registro, cara, avanzar };
}

test('en reposo dispara el evento EMOCION y el gesto del contrato con su intensidad', () => {
  const { machine, puente, registro, cara, avanzar } = montaje();
  assert.equal(machine.state.estado, 'IDLE');
  puente.poner('felicidad', 0.5);
  assert.equal(machine.state.estado, 'HAPPY');
  assert.equal(registro.at(-1), 'fire:Gesto_Feliz:0.50');
  assert.deepEqual(cara, { emocion: 'felicidad', intensidad: 0.5 });
  avanzar(2);
  assert.equal(machine.state.estado, 'IDLE');
  assert.equal(cara.emocion, 'neutra', 'al expirar el estado la cara vuelve a neutra');
  assert.equal(puente.estado().activa, null);
});

test('cada emoción del contrato lanza su Gesto_* y pone su cara', () => {
  for (const nombre of EMOCIONES) {
    const { puente, registro, cara } = montaje();
    puente.poner(nombre, 1);
    const def = contrato.emociones[nombre];
    assert.equal(cara.emocion, nombre);
    if (def.gesto) {
      const tipo = contrato.clips[def.gesto].tipo === 'disparo' ? 'fire' : 'hold';
      assert.ok(registro.includes(`${tipo}:${def.gesto}:1.00`), `${nombre}: falta ${def.gesto} en ${registro.join(',')}`);
    }
    if (def.cara_clip) assert.ok(registro.includes(`cara:${def.cara_clip}`), `${nombre}: falta ${def.cara_clip}`);
  }
});

test('orden real pensar -> emoción -> hablar: se guarda y se muestra al empezar a hablar', () => {
  const { machine, puente, registro, cara, avanzar } = montaje();
  machine.dispatch({ tipo: 'CONVERSACION', fase: 'pensar' });
  registro.length = 0;
  puente.poner('entusiasmo', 1);
  assert.equal(machine.state.estado, 'THINKING');
  assert.equal(cara.emocion, 'pensamiento', 'pensando no se pisa la cara de pensar');
  assert.deepEqual(registro.filter((r) => r.startsWith('fire:')), []);
  assert.equal(puente.estado().pendiente, 'entusiasmo');

  machine.dispatch({ tipo: 'CONVERSACION', fase: 'pensar' }); // reenvío del vigilante: no es turno nuevo
  assert.equal(puente.estado().pendiente, 'entusiasmo');

  machine.dispatch({ tipo: 'CONVERSACION', fase: 'hablar' });
  assert.equal(machine.state.estado, 'SPEAKING');
  assert.equal(cara.emocion, 'entusiasmo', 'el director pone neutra y el puente repone la emoción');
  assert.ok(registro.includes('fire:Gesto_Entusiasmo:1.00'));
  assert.ok(registro.includes('hold:Gesto_Hablar:1.00'), 'sigue hablando con su gesto');

  machine.dispatch({ tipo: 'CONVERSACION', fase: 'hablar' }); // reenvío mientras habla
  assert.equal(cara.emocion, 'entusiasmo', 'un reenvío de hablar no borra la emoción');
  assert.equal(registro.filter((r) => r === 'fire:Gesto_Entusiasmo:1.00').length, 1, 'el disparo no se relanza');

  avanzar(DURACION_EMOCION_S + 0.3);
  assert.equal(cara.emocion, 'neutra', 'la emoción se apaga sola');
  assert.equal(machine.state.estado, 'SPEAKING');
});

test('orden real pensar -> emoción -> reposo (sin voz): pasa por el estado de emoción', () => {
  const { machine, puente, registro, cara } = montaje();
  machine.dispatch({ tipo: 'CONVERSACION', fase: 'pensar' });
  puente.poner('tristeza', 0.8);
  machine.dispatch({ tipo: 'CONVERSACION', fase: 'fin' });
  assert.equal(machine.state.estado, 'SAD');
  assert.deepEqual(cara, { emocion: 'tristeza', intensidad: 0.8 });
  assert.equal(registro.at(-1), 'hold:Gesto_Triste:0.80');
});

test('la emoción llega en reposo y enseguida empieza a hablar: la cara se repone', () => {
  const { machine, puente, cara } = montaje();
  puente.poner('curiosidad', 1);
  assert.equal(cara.emocion, 'curiosidad');
  machine.dispatch({ tipo: 'CONVERSACION', fase: 'hablar' });
  assert.equal(cara.emocion, 'curiosidad');
});

test('un turno nuevo (escuchar o pensar) descarta la emoción anterior', () => {
  const { machine, puente, cara } = montaje();
  machine.dispatch({ tipo: 'CONVERSACION', fase: 'pensar' });
  puente.poner('risa', 1);
  machine.dispatch({ tipo: 'CONVERSACION', fase: 'escuchar' });
  assert.equal(puente.estado().pendiente, null);
  machine.dispatch({ tipo: 'CONVERSACION', fase: 'fin' });
  assert.equal(cara.emocion, 'neutra');

  puente.poner('risa', 1);
  assert.equal(puente.estado().activa, 'risa');
  machine.dispatch({ tipo: 'CONVERSACION', fase: 'pensar' });
  assert.equal(puente.estado().activa, null);
  assert.equal(cara.emocion, 'pensamiento');
});

test('con el chat abierto la emoción va solo a la cara (el cuerpo queda quieto)', () => {
  const { machine, puente, registro, cara, avanzar } = montaje();
  machine.dispatch({ tipo: 'CLIC', directo: true });
  puente.poner('risa', 1);
  assert.equal(puente.estado().pendiente, 'risa', 'durante la secuencia de la tablet se guarda');
  avanzar(20); // la secuencia de la tablet termina y el chat queda abierto
  assert.equal(machine.state.chatAbierto, true);
  assert.equal(puente.estado().pendiente, null);
  registro.length = 0;
  puente.poner('felicidad', 1);
  assert.equal(machine.state.estado, 'INTERACTING', 'la máquina no sale del chat');
  assert.equal(cara.emocion, 'felicidad');
  assert.deepEqual(registro.filter((r) => r.startsWith('fire:') || r.startsWith('hold:')), []);
});
