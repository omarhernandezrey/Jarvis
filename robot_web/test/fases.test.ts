// F4: fases que antes se veían inactivas. Transcribir (STT en curso) = estado TRANSCRIBING
// (fase `procesar_voz`): Gesto_Escuchar mantenido + ojos entrecerrados.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { esEstadoJarvis, eventosDeEstado } from '../src/estados.ts';
import { factorReactor } from '../src/reactor.ts';
import { createRobotDirector } from '../src/lib/robot/robotDirector.ts';
import {
  avanzar,
  estadoInicial,
  LIMITE_CONVERSACION_S,
  transicion,
  type MachineState,
  type RobotEvent,
} from '../src/lib/robot/robotMachine.ts';

type Fase = 'escuchar' | 'procesar_voz' | 'pensar' | 'trabajar' | 'hablar' | 'fin';
const reposo = (): MachineState => transicion(estadoInicial(), { tipo: 'LISTO' });
const conv = (fase: Fase): RobotEvent => ({ tipo: 'CONVERSACION', fase });
const chatAbierto = (): MachineState => avanzar(transicion(reposo(), { tipo: 'CLIC', directo: true }), 10);

test('transcribing es un estado válido y se traduce a la fase procesar_voz', () => {
  assert.equal(esEstadoJarvis('transcribing'), true);
  assert.deepEqual(eventosDeEstado('transcribing'), [{ tipo: 'CONVERSACION', fase: 'procesar_voz' }]);
});

test('la máquina: escuchar -> TRANSCRIBING -> pensar / hablar / escuchar / fin', () => {
  const escuchando = transicion(reposo(), conv('escuchar'));
  const t = transicion(escuchando, conv('procesar_voz'));
  assert.equal(t.estado, 'TRANSCRIBING');
  assert.equal(transicion(t, conv('pensar')).estado, 'THINKING');
  assert.equal(transicion(t, conv('hablar')).estado, 'SPEAKING');
  assert.equal(transicion(t, conv('escuchar')).estado, 'LISTENING');
  assert.equal(transicion(t, conv('fin')).estado, 'IDLE');
  assert.equal(transicion(reposo(), conv('procesar_voz')).estado, 'TRANSCRIBING');
});

test('repetir procesar_voz solo reinicia el watchdog; expira a los 30 s', () => {
  let s = transicion(reposo(), conv('procesar_voz'));
  const entrada = s.entrada;
  s = avanzar(s, 25);
  s = transicion(s, conv('procesar_voz'));
  assert.equal(s.entrada, entrada, 'no es una entrada nueva');
  assert.equal(s.restante, LIMITE_CONVERSACION_S.TRANSCRIBING);
  assert.equal(LIMITE_CONVERSACION_S.TRANSCRIBING, 30);
  assert.equal(avanzar(s, 29).estado, 'TRANSCRIBING');
  assert.equal(avanzar(s, 31).estado, 'IDLE');
});

test('con el chat abierto TRANSCRIBING vuelve a INTERACTING (fin y watchdog)', () => {
  const s = transicion(chatAbierto(), conv('procesar_voz'));
  assert.equal(s.estado, 'TRANSCRIBING');
  assert.equal(transicion(s, conv('fin')).estado, 'INTERACTING');
  assert.equal(avanzar(s, 31).estado, 'INTERACTING');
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
    express: (id: string, opts?: { soloCara?: boolean }) => llamadas.push(`emo:${id}${opts?.soloCara ? ':soloCara' : ''}`),
    clear: () => {},
    setSoloCara: () => {},
  };
  const director = createRobotDirector({
    ctrl, emotion, gaze: { setEnabled: () => {} }, movement: { setEnabled: () => {} }, idle: { interrumpir: () => {} },
  });
  return { director, llamadas };
}

test('director: desde el reposo TRANSCRIBING mantiene Gesto_Escuchar y entrecierra los ojos (solo cara)', () => {
  const { director, llamadas } = directorFalso();
  const previo = reposo();
  const actual = transicion(previo, conv('procesar_voz'));
  llamadas.length = 0;
  director.alCambiar(previo, actual);
  assert.deepEqual(llamadas, ['hold:Gesto_Escuchar', 'emo:sueno:soloCara']);
});

test('director: LISTENING -> TRANSCRIBING no suelta ni relanza el gesto, solo cambia la cara', () => {
  const { director, llamadas } = directorFalso();
  const previo = transicion(reposo(), conv('escuchar'));
  const actual = transicion(previo, conv('procesar_voz'));
  llamadas.length = 0;
  director.alCambiar(previo, actual);
  assert.deepEqual(llamadas, ['emo:sueno:soloCara']);
});

test('director: TRANSCRIBING -> THINKING suelta Gesto_Escuchar; TRANSCRIBING -> LISTENING no', () => {
  const t = transicion(reposo(), conv('procesar_voz'));
  const a = directorFalso();
  a.director.alCambiar(t, transicion(t, conv('pensar')));
  assert.ok(a.llamadas.includes('release:Gesto_Escuchar'), String(a.llamadas));
  assert.ok(a.llamadas.includes('emo:pensamiento'));
  const b = directorFalso();
  b.director.alCambiar(t, transicion(t, conv('escuchar')));
  assert.ok(!b.llamadas.includes('release:Gesto_Escuchar'), String(b.llamadas));
  assert.ok(!b.llamadas.includes('hold:Gesto_Escuchar'), 'ya lo mantenía');
});

test('director: con el chat abierto TRANSCRIBING es solo cara (sin gesto ni tablet)', () => {
  const { director, llamadas } = directorFalso();
  const previo = chatAbierto();
  const actual = transicion(previo, conv('procesar_voz'));
  llamadas.length = 0;
  director.alCambiar(previo, actual);
  assert.ok(llamadas.includes('emo:sueno:soloCara'), String(llamadas));
  assert.ok(!llamadas.some((l) => l.startsWith('hold:') || l.startsWith('base:')), `sin gesto ni tablet: ${llamadas}`);
});

test('reactor: el factor de transcribing es finito y distinto del de reposo', () => {
  const f = factorReactor(1.3, 'transcribing', 0);
  assert.ok(Number.isFinite(f) && f > 0);
  assert.notEqual(f, factorReactor(1.3, 'idle', 0));
});
