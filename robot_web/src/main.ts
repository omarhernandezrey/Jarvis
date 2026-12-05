/**
 * Robotcito JARVIS — escena de la ventana flotante de Jarvis.
 *
 * Carga el GLB local (servido por el esquema `jarvis://` de la ventana Qt), monta el
 * rig del portafolio (src/lib/robot) y lo anima a 30 fps sobre un fondo transparente.
 * Python habla con la escena por QWebChannel (objeto `robot`, ver puente.ts).
 */
import {
  AmbientLight,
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
import {
  cajaDePoses,
  centroDePantalla,
  type MuestraPose,
  proyectarPantalla,
  suavizar,
  type VistaCamara,
  vistaDeCaja,
  vistaDePantalla,
} from './encuadre';
import { nombreBase, nombreSinBrazo } from './lib/robot/clipPrep';
import { PANTALLA } from './lib/robot/tabletScreen';
import { anclarChat } from './pantallaChat';
import { ACCIONES_VACIAS, type Acciones, conectarPuente } from './puente';
import type { EstadoJarvis } from './estados';
import { crearReactor } from './reactor';
import { eventosDeEstado, REENVIO_CONVERSACION_S } from './estados';
import { crearGuardaTablet } from './tablet';
import { crearVuelo } from './vuelo';

const FPS = 30;
const FOV = 24;
/** Holgura alrededor de la caja de TODAS las poses (1.1 = 10%): ya incluye brazos y tablet extendidos. */
const MARGEN = 1.1;
/** La llama de los propulsores asoma por debajo de la caja del GLB: se baja el encuadre. */
const BAJAR_CENTRO = 0.05;
/** Con el chat abierto, qué fracción del ancho del lienzo ocupa la pantalla de la tablet. */
const FRACCION_PANTALLA = 0.74;
/** Y cuánto sube el centro de la vista sobre la pantalla (en alturas de vista): deja ver al robot. */
const SUBIR_PANTALLA = 0.18;
/** Constante de tiempo (s) del acercamiento/alejamiento de la cámara. */
const TAU_CAMARA = 0.22;
/** Muestras por clip al medir las poses extremas del robot. */
/** Pose en la que descansa la tablet mientras el chat está abierto. */
const POSE_CHAT = 'Tablet_Conversar';
const MUESTRAS_BASE = 8;
const MUESTRAS_ADITIVO = 4;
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

/** Muestrea las poses extremas (bases, movimiento y gestos) para que el encuadre las contenga. */
function posesExtremas(clips: ReadonlyMap<string, import('three').AnimationClip>): MuestraPose[] {
  const poses: MuestraPose[] = [];
  const fondos = ['Reposo_Flotar', 'Tablet_Sostener'];
  for (const [nombre, clip] of clips) {
    const capa = contrato.clips[nombreBase(nombre)]?.capa;
    if (nombre !== nombreBase(nombre) || capa === 'cara' || capa === undefined) continue;
    if (capa === 'base') {
      poses.push({ clip, muestras: MUESTRAS_BASE });
      // Los clips que encadenan (Presentar -> Conversar) heredan los huesos que no animan.
      const previo = Object.keys(contrato.siguiente).find((k) => contrato.siguiente[k] === nombre);
      const fondo = previo ? clips.get(previo) : undefined;
      if (fondo) poses.push({ clip, fondo, muestras: MUESTRAS_BASE });
      continue;
    }
    // Aditivos: encima de una base sin tablet y de otra con ella (variante sin brazo derecho).
    for (const f of fondos) {
      const fondo = clips.get(f);
      const aditivo = f === 'Tablet_Sostener' ? (clips.get(nombreSinBrazo(nombre)) ?? clip) : clip;
      if (fondo) poses.push({ clip: aditivo, fondo, muestras: MUESTRAS_ADITIVO });
    }
  }
  return poses;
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

  const preparados = prepararClips(animations, contrato, nombresMorphDeMalla(cara));
  // Caja de TODAS las poses (antes de crear el rig: el muestreo deja la escena como estaba) y
  // posición de la pantalla de la tablet en la mano, para el acercamiento del chat.
  const hueso = escena.getObjectByName(PANTALLA.bone);
  if (!hueso) throw new Error(`Falta el hueso ${PANTALLA.bone} en el GLB`);
  const centroPantalla = new Vector3();
  let nCentro = 0;
  const caja = cajaDePoses(escena, posesExtremas(preparados.clips), (clip) => {
    // Con el chat abierto el rig se queda en Tablet_Conversar (tras Sacar y Presentar).
    if (clip !== POSE_CHAT) return;
    centroPantalla.add(centroDePantalla(hueso.matrixWorld));
    nCentro++;
  });
  if (nCentro > 0) centroPantalla.divideScalar(nCentro);
  else centroPantalla.copy(centroDePantalla(hueso.matrixWorld));

  const rig: RobotRig = createRobotRig({
    escena,
    preparados,
    cara,
    cabeza,
    propulsores: propulsores as Object3D[],
  });
  rig.ctrl.playBase('Tablet_Sostener', 0);
  const llama = crearLlamaPropulsor(escena);
  const reactor = crearReactor(escena);

  // Encuadre fijo: la caja de todas las poses; con el chat abierto la cámara se acerca a la
  // pantalla de la tablet (transición suave) y al cerrarlo vuelve al encuadre normal.
  let chatAbierto = false;
  const vistaNormal = (): VistaCamara => vistaDeCaja(caja, camara.aspect, FOV, MARGEN, BAJAR_CENTRO);
  const vistaChat = (): VistaCamara =>
    vistaDePantalla(centroPantalla, PANTALLA.width, camara.aspect, FOV, FRACCION_PANTALLA, SUBIR_PANTALLA);
  const vista: VistaCamara = vistaNormal();
  const ponerCamara = () => {
    const dist = vista.z - (chatAbierto ? centroPantalla.z : (caja.min.z + caja.max.z) / 2);
    camara.position.set(vista.x, vista.y, vista.z);
    camara.rotation.set(0, 0, 0);
    camara.near = Math.max(dist / 20, 0.01);
    camara.far = dist * 6;
    camara.updateProjectionMatrix();
    camara.updateMatrixWorld();
  };
  ponerCamara();
  new ResizeObserver(() => {
    ajustarTamano();
    Object.assign(vista, chatAbierto ? vistaChat() : vistaNormal());
    ponerCamara();
  }).observe(lienzo);

  const guarda = crearGuardaTablet(rig.ctrl, rig.machine);
  const vuelo = crearVuelo(rig.ctrl);
  let acciones: Acciones = ACCIONES_VACIAS;
  const chat = crearChat(() => acciones);
  escucharPuntero(lienzo, () => acciones);

  let chatVisible = false;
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
      chatAbierto = abierto;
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
    // Cámara: sigue al objetivo (normal o pantalla) con suavizado; el chat solo se enseña
    // cuando ya está cerca.
    const objetivo = chatAbierto ? vistaChat() : vistaNormal();
    vista.x = suavizar(vista.x, objetivo.x, dt, TAU_CAMARA);
    vista.y = suavizar(vista.y, objetivo.y, dt, TAU_CAMARA);
    vista.z = suavizar(vista.z, objetivo.z, dt, TAU_CAMARA);
    ponerCamara();
    escena.updateMatrixWorld(true);
    const visible = anclarChat(
      chat.panel,
      proyectarPantalla(hueso.matrixWorld, camara, lienzo.clientWidth, lienzo.clientHeight),
      { chatAbierto, base: rig.ctrl.baseActiva, zoomListo: Math.abs(vista.z - objetivo.z) < 0.04 * objetivo.z },
    );
    if (visible && !chatVisible) chat.enfocar();
    chatVisible = visible;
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
