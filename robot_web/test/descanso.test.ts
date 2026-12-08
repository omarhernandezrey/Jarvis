// F5: descanso por inactividad. Máquina y director reales; ctrl falso; el tiempo entra solo por tick(dt).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  crearDescanso,
  cuentaComoActividad,
  DESCANSO_DEFECTO_MIN,
  minutosValidos,
  PAUSA_SALUDO_S,
  type MotivoActividad,
} from '../src/descanso.ts';
import { DURACION_SALUDO_S } from '../src/arranque.ts';
import { ESTADOS_JARVIS, eventosDeEstado, type EstadoJarvis } from '../src/estados.ts';
import { createRobotDirector, RITMO_DORMIDO } from '../src/lib/robot/robotDirector.ts';
import { enlazar } from '../src/puente.ts';
import { avanzar, estadoInicial, RobotMachine, transicion } from '../src/lib/robot/robotMachine.ts';

function montar(minutos = 0.1) {
  const llamadas: string[] = [];
  const ctrl = {
    baseActiva: 'Reposo_Flotar' as string | null,
    playBase(b: string) {
      llamadas.push(`base:${b}`);
      ctrl.baseActiva = b;
    },
    hold: (c: string) => llamadas.push(`hold:${c}`),
    release: (c: string) => llamadas.push(`release:${c}`),
    releaseDisparos: () => {},
    playFace: (c: string) => llamadas.push(`face:${c}`),
    stopFace: (c: string) => llamadas.push(`stopface:${c}`),
    fire: (c: string) => llamadas.push(`fire:${c}`),
    setRitmoBase: (r: number) => llamadas.push(`ritmo:${r}`),
  };
  const emotion = {
    express: (id: string) => llamadas.push(`emo:${id}`),
    clear: () => {},
    setSoloCara: () => {},
  };
  const director = createRobotDirector({
    ctrl, emotion, gaze: { setEnabled: () => {} }, movement: { setEnabled: () => {} }, idle: { interrumpir: () => {} },
  });
  const machine = new RobotMachine();
  machine.subscribe((p, a) => director.alCambiar(p, a));
  machine.dispatch({ tipo: 'LISTO' });
  const avisos: boolean[] = [];
  const descanso = crearDescanso(ctrl, machine, minutos, (d) => avisos.push(d));
  let estado: EstadoJarvis = 'idle';
  /** Avanza `s` segundos en pasos de 0.5 s (como el bucle real: máquina + descanso). */
  const correr = (s: number) => {
    for (let t = 0; t < s - 1e-9; t += 0.5) {
      const dt = Math.min(0.5, s - t);
      machine.tick(dt);
      descanso.tick(dt, estado);
    }
  };
  const poner = (e: EstadoJarvis) => {
    estado = e;
    if (cuentaComoActividad(e)) descanso.actividad('estado');
    for (const ev of eventosDeEstado(e)) machine.dispatch(ev);
  };
  const dormir = () => {
    correr(6.5);
    assert.equal(machine.state.dormido, true);
    llamadas.length = 0;
  };
  return { llamadas, ctrl, machine, descanso, avisos, correr, poner, dormir };
}

test('minutosValidos: decimales sí; negativo, NaN, texto y null no', () => {
  assert.equal(minutosValidos(0.1), 0.1);
  assert.equal(minutosValidos(0), 0);
  assert.equal(minutosValidos(99999), 1440);
  for (const malo of [-1, Number.NaN, Number.POSITIVE_INFINITY, '5', null, undefined, true, {}]) {
    assert.equal(minutosValidos(malo), null, String(malo));
  }
  assert.equal(DESCANSO_DEFECTO_MIN, 5);
});

test('se duerme tras N minutos en IDLE (0.1 min = 6 s) y no antes', () => {
  const m = montar(0.1);
  m.correr(5.5);
  assert.equal(m.machine.state.estado, 'IDLE');
  assert.equal(m.descanso.dormido, false);
  m.correr(1);
  assert.equal(m.machine.state.estado, 'SLEEPY');
  assert.equal(m.descanso.dormido, true);
  assert.deepEqual(m.avisos, [true]);
});

test('no se duerme a mitad de otra base (saludo, tablet): espera a Reposo_Flotar', () => {
  const m = montar(0.1);
  m.ctrl.baseActiva = 'Saludo';
  m.correr(10);
  assert.equal(m.machine.state.dormido, false);
  m.ctrl.baseActiva = 'Reposo_Flotar';
  m.correr(0.5);
  assert.equal(m.machine.state.dormido, true);
});

test('por defecto son 5 min', () => {
  const m = montar();
  const d = crearDescanso(m.ctrl, m.machine);
  assert.equal(d.umbral, 300);
  d.dispose();
});

test('dormido: Gesto_Sueno, ojos cerrados (emoción dormido) y base lenta; no expira solo', () => {
  const m = montar(0.1);
  m.correr(6.5);
  assert.ok(m.llamadas.includes('emo:dormido'), String(m.llamadas));
  assert.ok(m.llamadas.includes(`ritmo:${RITMO_DORMIDO}`), String(m.llamadas));
  assert.ok(RITMO_DORMIDO < 1);
  m.correr(300); // minutos de sueño: sigue dormido (SLEEPY sin plazo)
  assert.equal(m.machine.state.estado, 'SLEEPY');
  assert.equal(m.descanso.dormido, true);
});

test('el keepalive idle no reinicia la cuenta ni despierta', () => {
  const m = montar(0.1);
  assert.equal(cuentaComoActividad('idle'), false);
  for (let i = 0; i < 4; i++) {
    m.correr(1.4);
    m.poner('idle'); // reenvío del mismo estado idle: no reinicia
  }
  assert.equal(m.machine.state.dormido, false, '5.6 s: aún no');
  assert.ok(m.descanso.inactivo > 5, 'la cuenta siguió corriendo');
  m.correr(1);
  m.poner('idle');
  assert.equal(m.machine.state.dormido, true, 'a los 6 s se durmió pese a los idle repetidos');
  m.poner('idle');
  assert.equal(m.machine.state.dormido, true, 'idle repetido no despierta');
});

const MOTIVOS: MotivoActividad[] = ['clic', 'chat', 'cursor', 'python'];

for (const motivo of MOTIVOS) {
  test(`interacción "${motivo}" reinicia la cuenta estando despierto`, () => {
    const m = montar(0.1);
    m.correr(5);
    m.descanso.actividad(motivo);
    assert.equal(m.descanso.inactivo, 0);
    m.correr(5);
    assert.equal(m.machine.state.dormido, false, 'quedan 1 s para dormir');
    m.correr(1.5);
    assert.equal(m.machine.state.dormido, true);
  });

  test(`interacción "${motivo}" despierta al robot dormido`, () => {
    const m = montar(0.1);
    m.dormir();
    m.descanso.actividad(motivo);
    assert.equal(m.machine.state.dormido, false);
    assert.equal(m.machine.state.estado, 'IDLE');
    assert.deepEqual(m.avisos, [true, false]);
    assert.ok(m.llamadas.includes('fire:Propulsion_Inicio'));
    assert.ok(m.llamadas.includes('ritmo:1'));
  });
}

test('un estado real de Jarvis despierta y manda: sin saludo ni retraso', () => {
  for (const e of ESTADOS_JARVIS.filter((x) => x !== 'idle')) {
    const m = montar(0.1);
    m.dormir();
    m.poner(e);
    assert.notEqual(m.machine.state.estado, 'SLEEPY', e);
    assert.equal(m.machine.state.dormido, false, e);
    assert.ok(m.llamadas.includes('fire:Propulsion_Inicio'), `${e}: ${m.llamadas}`);
    m.correr(PAUSA_SALUDO_S + 1);
    assert.ok(!m.llamadas.includes('base:Saludo'), `${e}: no saluda`);
  }
  const m = montar(0.1);
  m.dormir();
  m.poner('listening');
  assert.equal(m.machine.state.estado, 'LISTENING', 'la escucha entra en el mismo instante');
});

test('despertar por cursor: Propulsion_Inicio, pausa, Saludo y vuelta a Reposo_Flotar (IDLE)', () => {
  const m = montar(0.1);
  m.dormir();
  m.descanso.actividad('cursor');
  assert.deepEqual(m.llamadas.filter((l) => l.startsWith('fire:') || l.startsWith('base:')), ['fire:Propulsion_Inicio']);
  assert.equal(m.descanso.saludando, true);
  m.correr(PAUSA_SALUDO_S - 0.3);
  assert.ok(!m.llamadas.includes('base:Saludo'));
  m.correr(1);
  assert.ok(m.llamadas.includes('base:Saludo'));
  m.correr(DURACION_SALUDO_S + 0.5);
  assert.equal(m.ctrl.baseActiva, 'Reposo_Flotar');
  assert.equal(m.machine.state.estado, 'IDLE');
  assert.equal(m.descanso.saludando, false);
  assert.ok(!m.llamadas.includes('base:Aterrizaje'), 'Aterrizaje no se usa');
});

test('despertar por clic o chat: sin Saludo (la tablet es su saludo)', () => {
  for (const motivo of ['clic', 'chat'] as const) {
    const m = montar(0.1);
    m.dormir();
    m.descanso.actividad(motivo);
    m.correr(PAUSA_SALUDO_S + 1);
    assert.ok(!m.llamadas.includes('base:Saludo'), motivo);
  }
});

test('el saludo se corta si llega un estado real mientras suena', () => {
  const m = montar(0.1);
  m.dormir();
  m.descanso.actividad('cursor');
  m.correr(PAUSA_SALUDO_S + 0.6);
  assert.equal(m.ctrl.baseActiva, 'Saludo');
  m.poner('listening');
  assert.equal(m.descanso.saludando, false);
  assert.equal(m.machine.state.estado, 'LISTENING');
});

test('un clic real tras despertar abre la tablet sin quedar dormido', () => {
  const m = montar(0.1);
  m.dormir();
  m.descanso.actividad('clic');
  m.machine.dispatch({ tipo: 'CLIC' });
  assert.equal(m.machine.state.dormido, false);
  assert.notEqual(m.machine.state.estado, 'SLEEPY');
});

test('nunca se duerme en estados ocupados, por mucho que pase el tiempo', () => {
  for (const e of ESTADOS_JARVIS.filter((x) => x !== 'idle')) {
    const m = montar(0.1);
    m.poner(e);
    // Se recuerda el estado como hace main (keepalive) para que el vigilante no lo corte.
    for (let i = 0; i < 20; i++) {
      m.correr(5);
      m.poner(e);
    }
    assert.equal(m.machine.state.dormido, false, e);
    assert.equal(m.descanso.inactivo, 0, e);
  }
});

test('no se duerme con el chat abierto ni con la tablet presentada', () => {
  const m = montar(0.1);
  m.machine.dispatch({ tipo: 'CLIC', directo: true });
  m.correr(60);
  assert.equal(m.machine.state.chatAbierto, true);
  assert.equal(m.machine.state.dormido, false);
  assert.equal(m.descanso.inactivo, 0);
});

test('tras una conversación la cuenta empieza de cero al volver a idle', () => {
  const m = montar(0.1);
  m.poner('speaking');
  m.correr(20);
  m.poner('idle');
  m.correr(5.5);
  assert.equal(m.machine.state.dormido, false);
  m.correr(1);
  assert.equal(m.machine.state.dormido, true);
});

test('0 minutos desactiva el descanso; configurar(0) con el robot dormido lo despierta', () => {
  const off = montar(0);
  off.correr(3600);
  assert.equal(off.machine.state.dormido, false);
  const m = montar(0.1);
  m.dormir();
  m.descanso.configurar(0);
  assert.equal(m.machine.state.dormido, false);
  m.correr(3600);
  assert.equal(m.machine.state.dormido, false);
});

test('configurar: un valor no válido se ignora y uno válido reinicia la cuenta', () => {
  const m = montar(0.1);
  m.correr(3);
  m.descanso.configurar(-5);
  m.descanso.configurar('x');
  m.descanso.configurar(Number.NaN);
  assert.equal(m.descanso.umbral, 6);
  assert.equal(m.descanso.inactivo, 3);
  m.descanso.configurar(0.5);
  assert.equal(m.descanso.umbral, 30);
  assert.equal(m.descanso.inactivo, 0);
});

test('dt inválido (NaN, negativo, 0) no mueve la cuenta', () => {
  const m = montar(0.1);
  for (const dt of [Number.NaN, -1, 0, Number.POSITIVE_INFINITY]) m.descanso.tick(dt, 'idle');
  assert.equal(m.descanso.inactivo, 0);
});

// ---- máquina ----

test('máquina: DORMIR solo desde IDLE/OBSERVING y sin plazo; DESPERTAR vuelve al reposo', () => {
  const idle = transicion(estadoInicial(), { tipo: 'LISTO' });
  const d = transicion(idle, { tipo: 'DORMIR' });
  assert.equal(d.estado, 'SLEEPY');
  assert.equal(d.dormido, true);
  assert.equal(d.restante, null);
  assert.equal(avanzar(d, 100000).estado, 'SLEEPY');
  const w = transicion(d, { tipo: 'DESPERTAR' });
  assert.equal(w.estado, 'IDLE');
  assert.equal(w.dormido, false);
  // No interrumpe nada
  const escuchando = transicion(idle, { tipo: 'CONVERSACION', fase: 'escuchar' });
  assert.equal(transicion(escuchando, { tipo: 'DORMIR' }), escuchando);
  assert.equal(transicion(estadoInicial(), { tipo: 'DORMIR' }).estado, 'INITIALIZING');
  // DESPERTAR sin dormir no hace nada; el SLEEPY de la emoción no cuenta como dormido
  assert.equal(transicion(idle, { tipo: 'DESPERTAR' }), idle);
  const sueno = transicion(idle, { tipo: 'EMOCION', estado: 'SLEEPY' });
  assert.equal(sueno.dormido, false);
});

test('máquina: cualquier entrada a otro estado apaga dormido (clic, conversación)', () => {
  const idle = transicion(estadoInicial(), { tipo: 'LISTO' });
  const d = transicion(idle, { tipo: 'DORMIR' });
  assert.equal(transicion(d, { tipo: 'CONVERSACION', fase: 'escuchar' }).dormido, false);
  assert.equal(transicion(d, { tipo: 'CLIC' }).dormido, false);
  assert.equal(transicion(d, { tipo: 'CONVERSACION', fase: 'fin' }), d, 'idle no despierta');
});

test('director: SLEEPY temporal (emoción) sigue usando sueno, sin ritmo lento', () => {
  const llamadas: string[] = [];
  const director = createRobotDirector({
    ctrl: {
      baseActiva: null, playBase: () => {}, hold: () => {}, release: () => {}, releaseDisparos: () => {},
      playFace: () => {}, stopFace: () => {},
      setRitmoBase: (r: number) => llamadas.push(`ritmo:${r}`),
    },
    emotion: { express: (id: string) => llamadas.push(`emo:${id}`), clear: () => {}, setSoloCara: () => {} },
    gaze: { setEnabled: () => {} }, movement: { setEnabled: () => {} }, idle: { interrumpir: () => {} },
  });
  const idle = transicion(estadoInicial(), { tipo: 'LISTO' });
  director.alCambiar(idle, transicion(idle, { tipo: 'EMOCION', estado: 'SLEEPY' }));
  assert.deepEqual(llamadas, ['emo:sueno']);
});

// ---- puente ----

test('puente: descanso llega a la escena validado; dormido sale hacia Python', () => {
  const fns: ((...a: unknown[]) => void)[] = [];
  const sen = { connect: (f: (...a: unknown[]) => void) => fns.push(f) };
  const nada = { connect: () => {} };
  const dormidos: boolean[] = [];
  const robot = {
    estado: nada, nivel: nada, cursor: nada, sinCursor: nada, descanso: sen,
    dormido: (v: boolean) => dormidos.push(v),
  };
  const vistos: number[] = [];
  const acciones = enlazar(robot as never, {
    alEstado: () => {}, alNivel: () => {}, alCursor: () => {}, alSinCursor: () => {}, alVuelo: () => {}, alChat: () => {},
    alMensaje: () => {}, alToken: () => {}, alFinRespuesta: () => {}, alMicrofono: () => {}, alEmocion: () => {}, alEncuadre: () => {},
    alDescanso: (m) => vistos.push(m),
  });
  for (const v of [0.1, 0, 5, 99999, -1, Number.NaN, '5', null, undefined, {}]) fns.forEach((f) => f(v));
  assert.deepEqual(vistos, [0.1, 0, 5, 1440]);
  acciones.dormido(true);
  acciones.dormido(false);
  assert.deepEqual(dormidos, [true, false]);
});
