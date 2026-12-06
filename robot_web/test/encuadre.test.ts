import { test } from 'node:test';
import assert from 'node:assert/strict';
import { AnimationClip, Bone, BoxGeometry, Box3, Float32BufferAttribute, Group, Skeleton, SkinnedMesh, Uint16BufferAttribute, Matrix4, Mesh, PerspectiveCamera, Vector3, VectorKeyframeTrack } from 'three';
import {
  limitarDesplazamiento,
  metrosPorPixel,
  rectDeCaja,
  reposoVertical,
  BORDES_CHAT,
  BORDES_NORMAL,
  cajaDeMallas,
  cajaDePoses,
  mascaraBordes,
  vistaNormalEnVentana,
  centroDePantalla,
  crearCambioPendiente,
  proyectarPantalla,
  suavizar,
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

test('encuadre del chat: la caja entera del robot cabe en la ventana grande, arriba y abajo incluidos', () => {
  const [w, h] = [840, 680];
  const aspecto = w / h;
  const caja = new Box3(new Vector3(-0.9, -1.1, -0.4), new Vector3(0.9, 1.3, 0.5));
  const v = vistaDeCaja(caja, aspecto, 24, 1.0);
  const cam = camaraA(v, aspecto);
  for (const x of [caja.min.x, caja.max.x]) for (const y of [caja.min.y, caja.max.y]) for (const z of [caja.min.z, caja.max.z]) {
    const p = new Vector3(x, y, z).project(cam);
    assert.ok(Math.abs(p.x) <= 1 && Math.abs(p.y) <= 1, `esquina fuera: ${p.x},${p.y}`);
  }
});

test('vistaNormalEnVentana conserva el tamaño en px y el sitio del robot al agrandar la ventana', () => {
  const caja = new Box3(new Vector3(-0.5, -1, -0.4), new Vector3(0.5, 1, 0.4));
  const peq = { ancho: 300, alto: 360, dx: 130, dy: -40 };
  const grande = { ancho: 560, alto: 680 };
  const pequena = vistaDeCaja(caja, 300 / 360, 24, 1.1, 0);
  const vg = vistaNormalEnVentana(caja, peq, grande, 24, 1.1, 0);
  const punto = new Vector3(0.5, 1, 0.4);
  const enPx = (cam: PerspectiveCamera, w: number, h: number) => {
    const p = punto.clone().project(cam);
    return { x: (p.x + 1) / 2 * w, y: (1 - p.y) / 2 * h };
  };
  const a = enPx(camaraA(pequena, 300 / 360), 300, 360);
  const b = enPx(camaraA(vg, 560 / 680), 560, 680);
  // Mismo sitio respecto al centro de la ventana pequeña (la grande está desplazada dx, dy).
  assert.ok(Math.abs(a.x - 150 - (b.x - 280 - peq.dx)) < 1.5, `x ${a.x} vs ${b.x}`);
  assert.ok(Math.abs(a.y - 180 - (b.y - 340 - peq.dy)) < 1.5, `y ${a.y} vs ${b.y}`);
  assert.ok(vg.z > pequena.z, 'ventana más alta: la cámara se aleja para conservar la escala');
});

test('mascaraBordes interpola, nunca excede la mitad del lienzo y es mínima en el encuadre normal', () => {
  assert.deepEqual(mascaraBordes(0, 560, 680), BORDES_NORMAL);
  assert.deepEqual(mascaraBordes(1, 560, 680), BORDES_CHAT);
  assert.deepEqual(mascaraBordes(-3, 560, 680), BORDES_NORMAL);
  const medio = mascaraBordes(0.5, 560, 680);
  assert.ok(medio.arriba >= BORDES_NORMAL.arriba && medio.arriba <= BORDES_CHAT.arriba);
  assert.ok(BORDES_CHAT.arriba <= 12 && BORDES_CHAT.abajo <= 12, 'el chat no desvanece cabeza ni cuerpo contra el borde');
  const chico = mascaraBordes(1, 100, 100);
  assert.ok(chico.lado <= 50 && chico.arriba + chico.abajo <= 100);
});

test('cajaDeMallas/cajaDePoses miden los vértices deformados por el esqueleto (SkinnedMesh)', () => {
  const geo = new BoxGeometry(1, 1, 1);
  const n = geo.attributes.position.count;
  geo.setAttribute('skinIndex', new Uint16BufferAttribute(new Array(n * 4).fill(0), 4));
  geo.setAttribute('skinWeight', new Float32BufferAttribute(Array.from({ length: n * 4 }, (_, i) => (i % 4 === 0 ? 1 : 0)), 4));
  const hueso = new Bone();
  const malla = new SkinnedMesh(geo);
  malla.add(hueso);
  malla.bind(new Skeleton([hueso]));
  const raiz = new Group();
  raiz.add(malla);
  raiz.updateMatrixWorld(true);
  // La caja cacheada de la geometría no sabe del hueso: moverlo desplaza la malla.
  hueso.position.set(5, 0, 0);
  raiz.updateMatrixWorld(true);
  const caja = cajaDeMallas(raiz);
  assert.ok(Math.abs(caja.min.x - 4.5) < 1e-3 && Math.abs(caja.max.x - 5.5) < 1e-3, `${caja.min.x}..${caja.max.x}`);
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

test('centroDePantalla reutiliza el Vector3 de salida y da el mismo resultado', () => {
  const m = new Matrix4().makeTranslation(1, 2, 3);
  const salida = new Vector3(9, 9, 9);
  const r = centroDePantalla(m, salida);
  assert.equal(r, salida);
  assert.deepEqual(r.toArray(), centroDePantalla(m).toArray());
});

test('cambioPendiente se consume una vez, caduca por tiempo y se puede limpiar', () => {
  const c = crearCambioPendiente(100);
  c.marcar(1000);
  assert.equal(c.consumir(1050), true);
  assert.equal(c.consumir(1060), false);
  c.marcar(1000);
  assert.equal(c.consumir(1200), false, 'caducó: el cambio nunca llegó');
  c.marcar(2000);
  c.limpiar();
  assert.equal(c.consumir(2001), false);
});

test('arrastre grande: no sale por los lados si cabe', () => {
  assert.equal(limitarDesplazamiento({ x: 5000, y: 0 }, 600, 900, 1366, 736).x, (1366 - 600) / 2);
  assert.equal(limitarDesplazamiento({ x: -5000, y: 0 }, 600, 900, 1366, 736).x, -(1366 - 600) / 2);
});

test('arrastre grande: se puede subir y bajar para ver al robot de pies a cabeza', () => {
  const sobra = (900 - 736) / 2;
  assert.ok(limitarDesplazamiento({ x: 0, y: -9999 }, 600, 900, 1366, 736).y < -sobra);
  assert.ok(limitarDesplazamiento({ x: 0, y: 9999 }, 600, 900, 1366, 736).y > sobra);
});

test('reposo vertical: la cabeza entera a la vista', () => {
  assert.equal(reposoVertical(900, 736), 82);
  assert.equal(reposoVertical(500, 736), 0);
});

test('rectDeCaja encuadra la caja proyectada y metrosPorPixel es positivo', () => {
  const cam = new PerspectiveCamera(24, 1, 0.1, 100);
  cam.position.set(0, 0, 10);
  cam.updateMatrixWorld();
  const r = rectDeCaja(new Box3(new Vector3(-1, -1, -1), new Vector3(1, 1, 1)), cam, 800, 800, 10);
  assert.ok(r.ancho > 20);
  assert.ok(Math.abs(r.x + r.ancho / 2 - 400) < 1);
  assert.ok(metrosPorPixel(10, 24, 800) > 0);
});
