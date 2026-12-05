import { test } from 'node:test';
import assert from 'node:assert/strict';
import { AnimationClip, BoxGeometry, Box3, Group, Matrix4, Mesh, PerspectiveCamera, Vector3, VectorKeyframeTrack } from 'three';
import {
  ALTO_EN_PANTALLAS,
  cajaDePoses,
  centroDePantalla,
  proyectarPantalla,
  suavizar,
  vistaChatEntera,
  vistaDeCaja,
  vistaDePantalla,
} from '../src/encuadre.ts';
import { anclarChat, CHAT_ALTO, CHAT_ANCHO, tabletEnMano, transformChat } from '../src/pantallaChat.ts';
import { ASPECTO_PANTALLA, PANTALLA } from '../src/lib/robot/tabletScreen.ts';

/** Torso en el origen y una mano (hueso `mano`) que en reposo está pegada y en el clip se estira. */
function robotDePrueba() {
  const raiz = new Group();
  const torso = new Mesh(new BoxGeometry(1, 2, 1));
  torso.name = 'torso';
  const mano = new Mesh(new BoxGeometry(0.2, 0.2, 0.2));
  mano.name = 'mano';
  mano.position.set(0.6, 0, 0);
  raiz.add(torso, mano);
  const estirar = new AnimationClip('Estirar', 1, [
    new VectorKeyframeTrack('mano.position', [0, 0.5, 1], [0.6, 0, 0, 3, 0, 0, 0.6, 0, 0]),
  ]);
  return { raiz, mano, estirar };
}

test('la caja de poses incluye lo que se estira en una animación y deja la escena como estaba', () => {
  const { raiz, mano, estirar } = robotDePrueba();
  const reposo = new Box3().setFromObject(raiz);
  const caja = cajaDePoses(raiz, [{ clip: estirar, muestras: 5 }]);
  assert.ok(reposo.max.x < 1.0, 'en reposo la mano no sale');
  assert.ok(caja.max.x >= 3.0, `la caja debe llegar a la mano estirada (max.x=${caja.max.x})`);
  assert.deepEqual(mano.position.toArray(), [0.6, 0, 0], 'la pose original se restaura');
});

test('un clip aditivo-sobre-fondo se muestrea encima de su base', () => {
  const { raiz, estirar } = robotDePrueba();
  const fondo = new AnimationClip('Fondo', 1, [new VectorKeyframeTrack('torso.position', [0, 1], [0, 2, 0, 0, 2, 0])]);
  const caja = cajaDePoses(raiz, [{ clip: estirar, fondo, muestras: 3 }]);
  assert.ok(caja.max.y >= 3 && caja.max.x >= 3, 'el clip se ve encima de la altura de la base');
});

test('la vista de la caja de poses contiene todas las esquinas (y es más lejana que la del reposo)', () => {
  const { raiz, estirar } = robotDePrueba();
  const reposo = new Box3().setFromObject(raiz);
  const caja = cajaDePoses(raiz, [{ clip: estirar, muestras: 5 }]);
  const aspecto = 240 / 320;
  const vReposo = vistaDeCaja(reposo, aspecto, 24, 1.1);
  const v = vistaDeCaja(caja, aspecto, 24, 1.1);
  assert.ok(v.z > vReposo.z);
  const cam = new PerspectiveCamera(24, aspecto, 0.1, 100);
  cam.position.set(v.x, v.y, v.z);
  cam.updateMatrixWorld();
  for (const x of [caja.min.x, caja.max.x]) {
    for (const y of [caja.min.y, caja.max.y]) {
      for (const z of [caja.min.z, caja.max.z]) {
        const p = new Vector3(x, y, z).project(cam);
        assert.ok(Math.abs(p.x) <= 1 && Math.abs(p.y) <= 1, `esquina fuera del lienzo: ${p.x},${p.y}`);
      }
    }
  }
});

function camaraA(v: { x: number; y: number; z: number }, aspecto: number): PerspectiveCamera {
  const cam = new PerspectiveCamera(24, aspecto, 0.05, 50);
  cam.position.set(v.x, v.y, v.z);
  cam.updateMatrixWorld();
  return cam;
}

test('con el chat abierto la pantalla de la tablet ocupa la fracción pedida del ancho', () => {
  const aspecto = 440 / 520;
  const m = new Matrix4().makeTranslation(0, 0.5, 0.3);
  const v = vistaDePantalla(centroDePantalla(m), PANTALLA.width, aspecto, 24, 0.74, 0.18);
  const q = proyectarPantalla(m, camaraA(v, aspecto), 440, 520);
  assert.ok(q);
  const ancho = Math.hypot(q[1].x - q[0].x, q[1].y - q[0].y);
  assert.ok(Math.abs(ancho - 0.74 * 440) < 3, `ancho en pantalla ${ancho}`);
  assert.ok(ancho >= 300);
  assert.ok(q.every((p) => p.x >= 0 && p.x <= 440 && p.y >= 0 && p.y <= 520), 'la pantalla cabe entera en la ventana');
});

test('con el chat abierto se ve el robot entero y la pantalla sigue legible (480x720)', () => {
  const [w, h] = [480, 720];
  const aspecto = w / h;
  const m = new Matrix4().makeTranslation(0, 0.5, 0.3);
  const centro = centroDePantalla(m);
  const v = vistaChatEntera(centro, aspecto, 24);
  const cam = camaraA(v, aspecto);
  const q = proyectarPantalla(m, cam, w, h);
  assert.ok(q);
  const ancho = Math.hypot(q[1].x - q[0].x, q[1].y - q[0].y);
  assert.ok(ancho >= 195, `pantalla demasiado pequeña: ${ancho}`);
  assert.ok(q.every((p) => p.x >= 0 && p.x <= w && p.y >= 0 && p.y <= h));
  // Cabe por arriba más de 2.6 anchos de pantalla (la cabeza) y por debajo el cuerpo y el propulsor.
  const arriba = new Vector3(centro.x, centro.y + PANTALLA.width * 2.6, centro.z).project(cam);
  const abajo = new Vector3(centro.x, centro.y - PANTALLA.width * 0.75, centro.z).project(cam);
  assert.ok(arriba.y <= 1 && abajo.y >= -1, `cabeza ${arriba.y} / propulsor ${abajo.y}`);
  assert.ok(ALTO_EN_PANTALLAS > 3);
});

test('el chat se proyecta sobre la pantalla de frente y se esconde de espaldas o detrás de la cámara', () => {
  const aspecto = 440 / 520;
  const m = new Matrix4().makeTranslation(0, 0, 0);
  const cam = camaraA(vistaDePantalla(new Vector3(), PANTALLA.width, aspecto, 24, 0.74, 0), aspecto);
  const frente = proyectarPantalla(m, cam, 440, 520);
  const css = transformChat(frente);
  assert.ok(css?.startsWith('matrix3d('));
  // De espaldas (girada 180º sobre Y): el cuadrilátero queda invertido.
  const espaldas = new Matrix4().makeRotationY(Math.PI);
  assert.equal(transformChat(proyectarPantalla(espaldas, cam, 440, 520)), null);
  // Detrás de la cámara.
  const detras = new Matrix4().makeTranslation(0, 0, 100);
  assert.equal(proyectarPantalla(detras, cam, 440, 520), null);
  assert.equal(transformChat(null), null);
  assert.ok(Math.abs(CHAT_ANCHO / CHAT_ALTO - ASPECTO_PANTALLA) < 0.02);
});

test('anclarChat solo enseña el chat abierto, con la tablet en la mano, cerca y de frente', () => {
  const aspecto = 440 / 520;
  const cam = camaraA(vistaDePantalla(new Vector3(), PANTALLA.width, aspecto, 24, 0.74, 0), aspecto);
  const quad = proyectarPantalla(new Matrix4(), cam, 440, 520);
  const panel = () => ({ style: { transform: '', opacity: '', pointerEvents: '' } });
  const ok = { chatAbierto: true, base: 'Tablet_Conversar', zoomListo: true };

  const a = panel();
  assert.equal(anclarChat(a, quad, ok), true);
  assert.equal(a.style.opacity, '1');
  assert.equal(a.style.pointerEvents, 'auto');
  assert.ok(a.style.transform.startsWith('matrix3d('));

  for (const malo of [
    { ...ok, chatAbierto: false },
    { ...ok, base: 'Tablet_Sacar' },
    { ...ok, base: null },
    { ...ok, zoomListo: false },
  ]) {
    const p = panel();
    assert.equal(anclarChat(p, quad, malo), false);
    assert.equal(p.style.opacity, '0');
    assert.equal(p.style.pointerEvents, 'none');
  }
  const p = panel();
  assert.equal(anclarChat(p, null, ok), false, 'pantalla fuera de vista');
  assert.ok(tabletEnMano('Tablet_Sostener') && tabletEnMano('Tablet_Presentar') && !tabletEnMano('Tablet_Guardar'));
});

test('suavizar converge sin pasarse y respeta dt=0', () => {
  assert.equal(suavizar(0, 10, 0, 0.2), 10);
  const a = suavizar(0, 10, 0.033, 0.2);
  assert.ok(a > 0 && a < 10);
  assert.ok(suavizar(a, 10, 5, 0.2) > 9.99);
});
