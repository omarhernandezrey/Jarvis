/**
 * Robotcito JARVIS — escena de la ventana flotante de Jarvis.
 *
 * Carga el GLB local (servido por el esquema `jarvis://` de la ventana Qt), monta el
 * rig del portafolio (src/lib/robot) y lo anima a 30 fps sobre un fondo transparente.
 * Python habla con la escena por QWebChannel (objeto `robot`, ver puente.ts).
 */
import {
  AmbientLight,
  Box3,
  Clock,
  DirectionalLight,
  HemisphereLight,
  type Mesh,
  type Object3D,
  PerspectiveCamera,
  PMREMGenerator,
  Scene,
  SRGBColorSpace,
  Vector3,
  WebGLRenderer,
} from 'three';
import { DRACOLoader } from 'three/examples/jsm/loaders/DRACOLoader.js';
import { GLTFLoader } from 'three/examples/jsm/loaders/GLTFLoader.js';
import { RoomEnvironment } from 'three/examples/jsm/environments/RoomEnvironment.js';
import { nombresMorphDeMalla, prepararClips } from './lib/robot/clipPrep';
import { contrato } from './lib/robot/contract';
import { createRobotRig, type RobotRig } from './lib/robot/robotRig';
import { crearLlamaPropulsor } from './lib/robot/thrusterMaterial';
import { crearChat } from './chat';
import { ACCIONES_VACIAS, type Acciones, conectarPuente } from './puente';
import type { EstadoJarvis } from './estados';
import { crearReactor } from './reactor';
import { eventosDeEstado, REENVIO_CONVERSACION_S } from './estados';
import { crearGuardaTablet } from './tablet';
import { crearVuelo } from './vuelo';

const FPS = 30;
const FOV = 24;
/** Margen alrededor del robot dentro de la ventana (fracción del alto). */
const MARGEN = 1.22;
/** La llama de los propulsores asoma por debajo de la caja del GLB: se baja el encuadre. */
const BAJAR_CENTRO = 0.06;
/** Píxeles que hay que mover el ratón con el botón pulsado para que sea arrastre y no clic. */
const UMBRAL_ARRASTRE_PX = 5;

function aviso(texto: string): void {
  const el = document.getElementById('aviso');
  if (el) {
    el.textContent = texto;
    el.hidden = false;
  }
  console.error(`[robot] ${texto}`);
}

async function cargarRobot(): Promise<{ escena: Object3D; animations: import('three').AnimationClip[] }> {
  const draco = new DRACOLoader().setDecoderPath('draco/');
  const loader = new GLTFLoader().setDRACOLoader(draco);
  const gltf = await loader.loadAsync(`modelo/${contrato.archivo}`);
  draco.dispose();
  return { escena: gltf.scene, animations: gltf.animations };
}

function encuadrar(camara: PerspectiveCamera, objeto: Object3D): void {
  const caja = new Box3().setFromObject(objeto);
  const tam = caja.getSize(new Vector3());
  const centro = caja.getCenter(new Vector3()).add(new Vector3(0, -tam.y * BAJAR_CENTRO, 0));
  const altoVisible = Math.max(tam.y, tam.x / camara.aspect) * MARGEN;
  const distancia = altoVisible / 2 / Math.tan((camara.fov * Math.PI) / 360);
  camara.position.set(centro.x, centro.y, centro.z + distancia);
  camara.lookAt(centro);
  camara.near = distancia / 20;
  camara.far = distancia * 4;
  camara.updateProjectionMatrix();
}

async function iniciar(): Promise<void> {
  const lienzo = document.getElementById('lienzo') as HTMLCanvasElement | null;
  if (!lienzo) throw new Error('Falta #lienzo en index.html');
  const renderer = new WebGLRenderer({ canvas: lienzo, alpha: true, antialias: true, powerPreference: 'low-power' });
  renderer.setClearColor(0x000000, 0);
  renderer.setPixelRatio(1);
  renderer.outputColorSpace = SRGBColorSpace;

  const scene = new Scene();
  const pmrem = new PMREMGenerator(renderer);
  scene.environment = pmrem.fromScene(new RoomEnvironment(), 0.04).texture;
  pmrem.dispose();
  scene.add(new HemisphereLight(0xffffff, 0x808080, 0.6));
  scene.add(new AmbientLight(0xffffff, 0.15));
  const sol = new DirectionalLight(0xffffff, 1.6);
  sol.position.set(2, 4, 3);
  scene.add(sol);

  const camara = new PerspectiveCamera(FOV, 1, 0.1, 50);
  const ajustarTamano = () => {
    const w = Math.max(lienzo.clientWidth, 1);
    const h = Math.max(lienzo.clientHeight, 1);
    renderer.setSize(w, h, false);
    camara.aspect = w / h;
    camara.updateProjectionMatrix();
  };
  ajustarTamano();

  const { escena, animations } = await cargarRobot();
  escena.traverse((o) => {
    if ((o as Mesh).isMesh) o.frustumCulled = false;
  });
  let cara: Mesh | undefined;
  escena.traverse((o) => {
    const m = o as Mesh;
    if (m.isMesh && m.morphTargetDictionary) cara = m;
  });
  if (!cara) throw new Error('El GLB no trae la malla de la cara (morph targets)');
  const cabeza = escena.getObjectByName('cabeza');
  const propulsores = contrato.propulsores.map((n) => escena.getObjectByName(n));
  if (!cabeza || propulsores.some((p) => !p)) throw new Error('Faltan los huesos cabeza o propulsores en el GLB');
  scene.add(escena);

  const rig: RobotRig = createRobotRig({
    escena,
    preparados: prepararClips(animations, contrato, nombresMorphDeMalla(cara)),
    cara,
    cabeza,
    propulsores: propulsores as Object3D[],
  });
  rig.ctrl.playBase('Tablet_Sostener', 0);
  const llama = crearLlamaPropulsor(escena);
  const reactor = crearReactor(escena);

  // Encuadre con la pose de reposo ya aplicada.
  rig.step(0);
  encuadrar(camara, escena);
  // El lienzo cambia de tamaño al abrir/cerrar la tablet (ventana más grande, chat debajo).
  new ResizeObserver(() => {
    ajustarTamano();
    encuadrar(camara, escena);
  }).observe(lienzo);

  const guarda = crearGuardaTablet(rig.ctrl, rig.machine);
  const vuelo = crearVuelo(rig.ctrl);
  let acciones: Acciones = ACCIONES_VACIAS;
  const chat = crearChat(() => acciones);
  escucharPuntero(lienzo, () => acciones);

  let estado: EstadoJarvis = 'idle';
  let nivel = 0;
  let desdeReenvio = 0;
  conectarPuente({
    alEstado: (e) => {
      estado = e;
      desdeReenvio = 0;
      for (const ev of eventosDeEstado(e)) rig.dispatch(ev);
    },
    alNivel: (n) => {
      nivel = n;
    },
    alCursor: (x, y) => rig.gaze.setTarget(x, y),
    alSinCursor: () => rig.gaze.clearTarget(),
    alVuelo: (vx, vy) => vuelo.poner(vx, vy),
    alChat: (abierto) => {
      chat.mostrar(abierto);
      if (abierto) guarda.abrir();
      else guarda.cerrar();
    },
    alMensaje: (rol, texto) => chat.mensaje(rol, texto),
    alToken: (t) => chat.token(t),
    alFinRespuesta: (t) => chat.fin(t),
    alMicrofono: (e) => chat.microfono(e),
  }, (a) => {
    acciones = a;
  });

  const reloj = new Clock();
  let acumulado = 0;
  let tiempo = 0;
  renderer.setAnimationLoop(() => {
    acumulado += reloj.getDelta();
    if (acumulado < 1 / FPS) return;
    const dt = Math.min(acumulado, 0.1);
    acumulado = 0;
    tiempo += dt;
    // El vigilante de la máquina corta LISTENING/THINKING/SPEAKING a los 25-45 s:
    // mientras Jarvis siga en ese estado se le recuerda.
    desdeReenvio += dt;
    if (estado !== 'idle' && desdeReenvio >= REENVIO_CONVERSACION_S) {
      desdeReenvio = 0;
      for (const ev of eventosDeEstado(estado)) rig.dispatch(ev);
    }
    guarda.tick();
    vuelo.tick(dt);
    const empuje = rig.step(dt);
    llama.actualizar(tiempo, empuje, false);
    reactor.actualizar(tiempo, estado, nivel);
    renderer.render(scene, camara);
  });
  document.body.dataset.listo = '1';
  console.info('[robot] listo');
}

/** Clic = abrir/cerrar la tablet; arrastrar (botón pulsado y movimiento) = mover la ventana. */
function escucharPuntero(lienzo: HTMLCanvasElement, acciones: () => Acciones): void {
  let inicio: { x: number; y: number } | null = null;
  lienzo.addEventListener('pointerdown', (ev) => {
    if (ev.button === 0) inicio = { x: ev.screenX, y: ev.screenY };
  });
  lienzo.addEventListener('pointermove', (ev) => {
    if (!inicio || (ev.buttons & 1) === 0) return;
    if (Math.hypot(ev.screenX - inicio.x, ev.screenY - inicio.y) >= UMBRAL_ARRASTRE_PX) {
      inicio = null;
      acciones().arrastrar(); // el gestor de ventanas se queda con el arrastre
    }
  });
  lienzo.addEventListener('pointerup', () => {
    if (inicio) acciones().clic();
    inicio = null;
  });
  lienzo.addEventListener('pointercancel', () => {
    inicio = null;
  });
}

iniciar().catch((e: unknown) => aviso(`No se pudo iniciar el robot: ${e instanceof Error ? e.message : String(e)}`));
