import { test } from 'node:test';
import assert from 'node:assert/strict';
import { AnimationClip, NumberKeyframeTrack, Object3D } from 'three';
import { AnimationController } from '../src/lib/robot/animationController.ts';
import { FaceController } from '../src/lib/robot/faceController.ts';
import { contrato } from '../src/lib/robot/contract.ts';

const MORPHS = ['ojos_abierto', 'ojos_cerrado', 'guino_L', 'guino_R', 'boca_abierta', 'boca_o', 'boca_sonrisa', 'boca_neutra'];

function montar() {
  const root = new Object3D();
  const cara = new Object3D() as Object3D & { morphTargetInfluences: number[]; morphTargetDictionary: Record<string, number> };
  cara.name = 'cara';
  cara.morphTargetDictionary = Object.fromEntries(MORPHS.map((m, i) => [m, i]));
  cara.morphTargetInfluences = MORPHS.map(() => 0);
  root.add(cara);
  const pista = (n: string, t: number[], v: number[]) => new NumberKeyframeTrack(`cara.morphTargetInfluences[${n}]`, t, v);
  // Guino real: ~0.54 s y termina neutro; aquí también mueve ojos_cerrado para medir la interferencia.
  const guino = new AnimationClip('Guino', 0.54, [pista('guino_R', [0, 0.27, 0.54], [0, 1, 0]), pista('ojos_cerrado', [0, 0.27, 0.54], [0, 0.5, 0])]);
  const habl = new AnimationClip('Hablar_Boca', 1, [pista('boca_abierta', [0, 0.5, 1], [0, 1, 0])]);
  const ctrl = new AnimationController(root, new Map([['Guino', guino], ['Hablar_Boca', habl]]), contrato);
  const face = new FaceController({
    ctrl, cara, rng: () => 0.5, parpadeoAuto: false,
    morphsDeClip: { Guino: ['guino_R', 'ojos_cerrado'], Hablar_Boca: ['boca_abierta'] },
  });
  const paso = (dt: number) => { face.apply(dt); ctrl.update(dt); };
  return { ctrl, face, cara, paso, v: (m: string) => cara.morphTargetInfluences[cara.morphTargetDictionary[m]] };
}

test('un guiño terminado se suelta: no queda en snapshot ni bloquea los morphs de la cara', () => {
  const { ctrl, face, paso, v } = montar();
  ctrl.playFace('Guino');
  for (let i = 0; i < 60; i++) paso(1 / 30); // 2 s >> 0.54 s
  assert.equal(ctrl.snapshot().acciones.some((a) => a.clip === 'Guino'), false, 'Guino sigue con peso tras terminar');
  assert.equal(ctrl.isFaceRunning('Guino'), false);
  face.setEmocion('dormido' as never, 1);
  for (let i = 0; i < 60; i++) paso(1 / 30);
  assert.ok(v('ojos_cerrado') > 0.9, `ojos_cerrado=${v('ojos_cerrado')} (los ojos cerrados del sueño no se escriben)`);
});

test('mientras el guiño dura sigue activo y bloquea sus morphs', () => {
  const { ctrl, paso } = montar();
  ctrl.playFace('Guino');
  paso(0.2);
  assert.equal(ctrl.isFaceRunning('Guino'), true);
  assert.equal(ctrl.snapshot().acciones.some((a) => a.clip === 'Guino'), true);
});

test('un clip de cara en bucle (Hablar_Boca) sigue vivo hasta stopFace', () => {
  const { ctrl, paso } = montar();
  ctrl.playFace('Hablar_Boca');
  for (let i = 0; i < 90; i++) paso(1 / 30); // 3 vueltas
  assert.equal(ctrl.isFaceRunning('Hablar_Boca'), true);
  ctrl.stopFace('Hablar_Boca');
  assert.equal(ctrl.isFaceRunning('Hablar_Boca'), false);
});

test('repetir un guiño tras terminar el anterior vuelve a reproducirse', () => {
  const { ctrl, paso } = montar();
  ctrl.playFace('Guino');
  for (let i = 0; i < 30; i++) paso(1 / 30);
  ctrl.playFace('Guino');
  paso(0.1);
  assert.equal(ctrl.isFaceRunning('Guino'), true);
});
