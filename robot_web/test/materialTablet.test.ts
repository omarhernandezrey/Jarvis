import { test } from 'node:test';
import assert from 'node:assert/strict';
import { BoxGeometry, Bone, Color, DataTexture, Group, Mesh, MeshStandardMaterial, Object3D, Scene } from 'three';
import { ASPECTO, aplicarAspectoTablet, crearTexturaGrano } from '../src/materialTablet.ts';

function mat(nombre: string, color = 0xffffff): MeshStandardMaterial {
  const m = new MeshStandardMaterial({ color });
  m.name = nombre;
  return m;
}

/** Imita el GLB: robot con material blanco compartido + EX_Tablet (bajo el hueso) con carcasa, pantalla y LED. */
function escenaSintetica() {
  const blanco = mat('RB_Blanco_Carcasa');
  const negro = mat('RB_Pantalla_Negra');
  const led = mat('RB_Cian_Luz', 0x0044ff);
  const escena = new Scene();
  const robot = new Group();
  robot.name = 'EX_Robot';
  const cuerpo = new Mesh(new BoxGeometry(), blanco);
  const visor = new Mesh(new BoxGeometry(), negro);
  robot.add(cuerpo, visor);
  const hueso = new Bone();
  hueso.name = 'tablet';
  const grupo = new Group();
  grupo.name = 'EX_Tablet';
  const carcasa = new Mesh(new BoxGeometry(), blanco);
  const marco = new Mesh(new BoxGeometry(), mat('TB_Marco'));
  const canto = new Mesh(new BoxGeometry(), mat('TB_Canto'));
  const bisel = new Mesh(new BoxGeometry(), negro);
  const fondo = new Mesh(new BoxGeometry(), mat('TB_Fondo'));
  const luz = new Mesh(new BoxGeometry(), led);
  grupo.add(carcasa, marco, canto, bisel, fondo, luz);
  hueso.add(grupo);
  escena.add(robot, hueso);
  return { escena, blanco, negro, led, cuerpo, visor, carcasa, marco, canto, bisel, fondo, luz };
}

const mt = (m: Mesh) => m.material as MeshStandardMaterial & { metalness: number; clearcoat: number };

test('solo cambian los materiales bajo la tablet y el robot conserva el suyo', () => {
  const s = escenaSintetica();
  aplicarAspectoTablet(s.escena);
  assert.equal(s.cuerpo.material, s.blanco);
  assert.equal(s.visor.material, s.negro);
  assert.equal(s.blanco.color.getHex(), 0xffffff);
  assert.equal(s.negro.color.getHex(), 0xffffff);
  assert.notEqual(s.carcasa.material, s.blanco);
  assert.notEqual(s.bisel.material, s.negro);
});

test('los materiales compartidos se clonan y los desconocidos (LED) se respetan', () => {
  const s = escenaSintetica();
  aplicarAspectoTablet(s.escena);
  assert.equal(s.luz.material, s.led);
  assert.equal(s.led.color.getHex(), 0x0044ff);
  // La carcasa y el marco son de roles distintos pero la carcasa no es el blanco original.
  assert.equal(mt(s.carcasa).type, 'MeshPhysicalMaterial');
});

test('color y metalness esperados: aluminio gris piedra, bisel y cristal negros', () => {
  const s = escenaSintetica();
  aplicarAspectoTablet(s.escena);
  assert.equal(mt(s.carcasa).color.getHex(), new Color(ASPECTO.carcasa.color).getHex());
  assert.ok(mt(s.carcasa).metalness >= 0.85);
  assert.ok(mt(s.canto).metalness >= 0.95);
  assert.ok(mt(s.marco).roughness >= 0.3 && mt(s.marco).roughness <= 0.45);
  for (const m of [s.bisel, s.fondo]) {
    assert.ok(mt(m).clearcoat > 0 && mt(m).clearcoat <= 0.5);
    assert.ok(mt(m).roughness <= 0.25);
    assert.ok(mt(m).color.r < 0.02 && mt(m).color.b < 0.02);
  }
});

test('es idempotente: una segunda llamada no crea ni cambia materiales', () => {
  const s = escenaSintetica();
  aplicarAspectoTablet(s.escena);
  const antes = [s.carcasa, s.marco, s.canto, s.bisel, s.fondo].map((m) => m.material);
  aplicarAspectoTablet(s.escena);
  const despues = [s.carcasa, s.marco, s.canto, s.bisel, s.fondo].map((m) => m.material);
  assert.deepEqual(despues, antes);
  assert.equal(s.cuerpo.material, s.blanco);
});

test('mallas con varios materiales (array) y escena sin tablet no fallan', () => {
  const s = escenaSintetica();
  const multi = new Mesh(new BoxGeometry(), [mat('TB_Canto'), mat('RB_Cian_Luz')]);
  (s.escena.getObjectByName('EX_Tablet') as Object3D).add(multi);
  aplicarAspectoTablet(s.escena);
  const ms = multi.material as MeshStandardMaterial[];
  assert.equal(ms[0]!.type, 'MeshPhysicalMaterial');
  assert.equal(ms[1]!.type, 'MeshStandardMaterial');
  assert.doesNotThrow(() => aplicarAspectoTablet(new Scene()));
});

test('la textura de grano es determinista y se aplica a la carcasa (con UV)', () => {
  const a = crearTexturaGrano(32);
  const b = crearTexturaGrano(32);
  assert.deepEqual(Array.from(a.image.data as Uint8Array), Array.from(b.image.data as Uint8Array));
  const s = escenaSintetica();
  aplicarAspectoTablet(s.escena);
  const m = mt(s.carcasa);
  assert.ok(m.roughnessMap && m.bumpMap);
  assert.equal(mt(s.fondo).roughnessMap, null);
});

test('RB_Azul_LED (el marco real de la tablet) pasa a carcasa gris, sin tocar el del robot', () => {
  const s = escenaSintetica();
  const ledRobot = mat('RB_Azul_LED', 0x0044ff);
  const marcoLed = new Mesh(new BoxGeometry(), ledRobot);
  const cuerpoLed = new Mesh(new BoxGeometry(), ledRobot);
  s.luz.parent!.add(marcoLed);
  s.escena.add(cuerpoLed);
  aplicarAspectoTablet(s.escena);
  assert.equal(mt(marcoLed).type, 'MeshPhysicalMaterial');
  assert.equal(mt(marcoLed).color.getHex(), new Color(ASPECTO.carcasa.color).getHex());
  assert.equal(cuerpoLed.material, ledRobot);
});

test('con scene.environment, cada material de la tablet lleva su envMap (la intensidad solo rige así)', () => {
  const s = escenaSintetica();
  const hdr = new DataTexture(new Uint8Array(4), 1, 1);
  s.escena.environment = hdr;
  aplicarAspectoTablet(s.escena);
  const m = s.carcasa.material as MeshStandardMaterial;
  assert.equal(m.envMap, hdr);
  assert.equal(m.envMapIntensity, ASPECTO.carcasa.envMapIntensity);
  assert.equal(s.cuerpo.material, s.blanco);
  assert.equal((s.blanco as MeshStandardMaterial).envMap, null);
});

test('con scene.environment = null el envMap queda en null y no falla', () => {
  const s = escenaSintetica();
  s.escena.environment = null;
  assert.doesNotThrow(() => aplicarAspectoTablet(s.escena));
  assert.equal((s.carcasa.material as MeshStandardMaterial).envMap, null);
  assert.equal((s.bisel.material as MeshStandardMaterial).envMap, null);
});
