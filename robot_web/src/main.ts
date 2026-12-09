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
import { aplicarAspectoTablet } from './materialTablet';
import { RoomEnvironment } from 'three/examples/jsm/environments/RoomEnvironment.js';
import { nombresMorphDeMalla, prepararClips } from './lib/robot/clipPrep';
import { contrato } from './lib/robot/contract';
import { BocaVoz } from './lib/robot/lipsync';
import { createRobotRig, type RobotRig } from './lib/robot/robotRig';
import { crearLlamaPropulsor } from './lib/robot/thrusterMaterial';
import { crearChat } from './chat';
import {
  cajaDeMallas,
  cajaDePoses,
  centroDePantalla,
  crearCambioPendiente,
  type Encuadre,
  limitarDesplazamiento,
  mascaraBordes,
  metrosPorPixel,
  type MuestraPose,
  proyectarPantalla,
  rectDeCaja,
  reposoVertical,
  suavizar,
  type VistaCamara,
  vistaDeCaja,
  vistaNormalEnVentana,
} from './encuadre';
import { nombreBase, nombreSinBrazo } from './lib/robot/clipPrep';
import { PANTALLA } from './lib/robot/tabletScreen';
import { anclarChat } from './pantallaChat';
import { ACCIONES_VACIAS, type Acciones, conectarPuente } from './puente';
import { crearEmocionPuente } from './emocion';
import { crearResultadoPuente } from './resultado';
import type { EstadoJarvis } from './estados';
import { crearReactor } from './reactor';
import { crearEncendido } from './arranque';
import { eventosDeEstado, REENVIO_CONVERSACION_S } from './estados';
import { crearGuardaTablet } from './tablet';
import { crearDescanso, cuentaComoActividad, DESCANSO_DEFECTO_MIN } from './descanso';
import { crearVuelo } from './vuelo';

const FPS = 30;
const FOV = 24;
/** Holgura alrededor de la caja de TODAS las poses (1.1 = 10%): ya incluye brazos y tablet extendidos. */
const MARGEN = 1.1;
const MARGEN_CHAT = 0.5;    // primer plano (~1.3x el alto de la pantalla): la tablet se ve grande; se arrastra por la escena
const RELLENO_ZONA_PX = 48; // holgura del rectángulo del robot (llama, manos) para dejar pasar el ratón fuera
/** Alto extra (m) bajo la caja: la llama de los propulsores se estira en el shader y no entra en ninguna caja. */
const LLAMA_EXTRA = 0.3;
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
  const hemisferio = new HemisphereLight(0xffffff, 0x808080, 0.6);
  const ambiente = new AmbientLight(0xffffff, 0.15);
  const sol = new DirectionalLight(0xffffff, 1.6);
  sol.position.set(2, 4, 3);
  scene.add(hemisferio, ambiente, sol);
  /** Fundido de encendido: escala las luces y el entorno (1 = el aspecto normal). */
  const ponerLuz = (f: number) => {
    hemisferio.intensity = 0.6 * f;
    ambiente.intensity = 0.15 * f;
    sol.intensity = 1.6 * f;
    scene.environmentIntensity = f;
  };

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
  aplicarAspectoTablet(escena);

  const preparados = prepararClips(animations, contrato, nombresMorphDeMalla(cara));
  // Caja de TODAS las poses (antes de crear el rig: el muestreo deja la escena como estaba) y
  // posición de la pantalla de la tablet en la mano, para el acercamiento del chat.
  const hueso = escena.getObjectByName(PANTALLA.bone);
  if (!hueso) throw new Error(`Falta el hueso ${PANTALLA.bone} en el GLB`);
  const centroPantalla = new Vector3();
  let nCentro = 0;
  // Caja del robot SOLO en la pose del chat: el primer plano lo encuadra entero (sin recortar
  // casco ni cuerpo, también arrastrando la ventana) y la tablet queda lo más grande que cabe.
  const cajaChat = new Box3();
  const cajaMuestra = new Box3();
  const caja = cajaDePoses(escena, posesExtremas(preparados.clips), (clip) => {
    // Con el chat abierto el rig se queda en Tablet_Conversar (tras Sacar y Presentar).
    if (clip !== POSE_CHAT) return;
    centroPantalla.add(centroDePantalla(hueso.matrixWorld));
    nCentro++;
    cajaChat.union(cajaDeMallas(escena, cajaMuestra));
  });
  caja.min.y -= LLAMA_EXTRA;
  if (cajaChat.isEmpty()) cajaChat.copy(caja);
  cajaChat.min.y -= LLAMA_EXTRA * 0.5;
  if (nCentro > 0) centroPantalla.divideScalar(nCentro);
  else centroPantalla.copy(centroDePantalla(hueso.matrixWorld));

  // Hacia dónde queda el escritorio desde la ventana (Python, `alMiradaEscritorio`); null = la constante del director.
  let miradaEscritorio: { x: number; y: number } | null = null;
  const rig: RobotRig = createRobotRig({
    miradaEscritorio: () => miradaEscritorio,
    escena,
    preparados,
    cara,
    cabeza,
    propulsores: propulsores as Object3D[],
  });
  rig.ctrl.playBase('Tablet_Sostener', 0);
  // Sonda de SOLO LECTURA para verificar desde Python (`runJavaScript`) lo que la malla
  // muestra de verdad: peso de un morph de la cara y estado de la máquina. No cambia nada.
  const malla = cara;
  (window as unknown as { __jarvisSonda?: unknown }).__jarvisSonda = {
    morph: (n: string): number | null => {
      const i = malla.morphTargetDictionary?.[n];
      return i === undefined ? null : (malla.morphTargetInfluences?.[i] ?? null);
    },
    estado: (): string => rig.machine.state.estado,
    /** Hacia dónde mira al observar la pantalla: lo último que mandó Python (null = aún nada, vale la constante). */
    miradaEscritorio: (): { x: number; y: number } | null => (miradaEscritorio ? { ...miradaEscritorio } : null),
    /** Descanso: dormido, segundos sin interacción y umbral (s). */
    descanso: (): { dormido: boolean; inactivo: number; umbral: number } => ({
      dormido: descanso.dormido,
      inactivo: Math.round(descanso.inactivo * 10) / 10,
      umbral: descanso.umbral,
    }),
    /** Clips activos ahora: la base y las acciones (aditivos/cara) con peso. */
    clips: (): string[] => {
      const s = rig.ctrl.snapshot();
      return [...new Set([...(s.base ? [s.base] : []), ...s.acciones.map((a) => a.clip)])];
    },
  };
  const llama = crearLlamaPropulsor(escena);
  const reactor = crearReactor(escena);
  const encendido = crearEncendido(rig.ctrl, ponerLuz);

  // Encuadre fijo: la caja de todas las poses; con el chat abierto la cámara se acerca a la
  // pantalla de la tablet (transición suave) y al cerrarlo vuelve al encuadre normal.
  // La ventana cambia de tamaño de golpe (Python): `peq` describe la ventana pequeña y su sitio
  // para que, en la grande, el encuadre normal deje al robot del mismo tamaño y en el mismo
  // lugar de pantalla (`vistaNormalEnVentana`). El zoom al chat va DESPUÉS, suave; al cerrar,
  // la cámara se aleja primero y solo entonces Python encoge la ventana (`alejado`).
  let chatAbierto = false;
  let peq: Encuadre | null = null;
  const cambioPendiente = crearCambioPendiente();
  let avisadoAlejado = false;
  const esGrande = (): boolean => peq !== null && lienzo.clientHeight > peq.alto + 2;
  const vistaNormal = (): VistaCamara => {
    if (peq && esGrande()) {
      const grande = { ancho: lienzo.clientWidth, alto: lienzo.clientHeight };
      return vistaNormalEnVentana(caja, peq, grande, FOV, MARGEN);
    }
    return vistaDeCaja(caja, camara.aspect, FOV, MARGEN);
  };
  // Con la tablet grande la ventana ocupa toda la pantalla: el robot se arrastra DENTRO de la escena
  // (`desp`, px del centro del robot respecto al de la ventana) y solo el borde de la pantalla lo recorta.
  const desp = { x: 0, y: 0 };
  let despInicial = true;
  const vistaChat = (): VistaCamara => {
    const v = vistaDeCaja(cajaChat, camara.aspect, FOV, MARGEN_CHAT);
    const mpp = metrosPorPixel(v.z - cajaChat.max.z, FOV, lienzo.clientHeight);
    return { x: v.x - desp.x * mpp, y: v.y + desp.y * mpp, z: v.z };
  };
  /** Rectángulo del robot (sin relleno) en la ventana, con la cámara tal como está. */
  const rectRobot = (relleno = 0) => rectDeCaja(cajaChat, camara, lienzo.clientWidth, lienzo.clientHeight, relleno);
  const moverRobot = (dx: number, dy: number) => {
    const r = rectRobot();
    const n = limitarDesplazamiento({ x: desp.x + dx, y: desp.y + dy }, r.ancho, r.alto, lienzo.clientWidth, lienzo.clientHeight);
    desp.x = n.x;
    desp.y = n.y;
  };
  let ultimaZona = '';
  /** Dice a Python dónde está el robot (solo con el zoom ya asentado): fuera de ahí el ratón atraviesa la ventana. */
  const informarZona = (asentado: boolean) => {
    const r = asentado ? rectRobot(RELLENO_ZONA_PX) : { x: 0, y: 0, ancho: 0, alto: 0 };
    const clave = `${Math.round(r.x / 4)}/${Math.round(r.y / 4)}/${Math.round(r.ancho / 4)}/${Math.round(r.alto / 4)}`;
    if (clave === ultimaZona) return;
    ultimaZona = clave;
    acciones.zona(Math.floor(r.x), Math.floor(r.y), Math.ceil(r.ancho), Math.ceil(r.alto));
  };
  /** Con el chat abierto la cámara solo se acerca cuando la ventana ya es la grande. */
  const enChat = (): boolean => chatAbierto && (peq === null || esGrande());
  /** El zoom empieza con la tablet ya en su sitio: mientras Sacar/Presentar extienden los brazos se mantiene el encuadre normal. */
  const acercar = (): boolean => enChat() && rig.ctrl.baseActiva === POSE_CHAT;
  const objetivoVista = (): VistaCamara => (acercar() ? vistaChat() : vistaNormal());
  const vista: VistaCamara = vistaNormal();
  const ponerCamara = () => {
    const dist = vista.z - (acercar() ? cajaChat.max.z : caja.max.z);
    camara.position.set(vista.x, vista.y, vista.z);
    camara.rotation.set(0, 0, 0);
    camara.near = Math.max(dist / 20, 0.01);
    camara.far = dist * 6;
    camara.updateProjectionMatrix();
    camara.updateMatrixWorld();
  };
  ponerCamara();
  /** Desvanecido de los bordes del lienzo (máscara CSS): ancho según lo cerca que está el zoom. */
  let bordesPuestos = '';
  const ponerBordes = () => {
    let progreso = 0;
    if (esGrande()) {
      const n = vistaNormal();
      const c = vistaChat();
      progreso = n.z === c.z ? 0 : (n.z - vista.z) / (n.z - c.z);
    }
    const b = mascaraBordes(progreso, lienzo.clientWidth, lienzo.clientHeight);
    const clave = `${b.lado}/${b.arriba}/${b.abajo}`;
    if (clave === bordesPuestos) return;
    bordesPuestos = clave;
    lienzo.style.setProperty('--f-lado', `${b.lado}px`);
    lienzo.style.setProperty('--f-arriba', `${b.arriba}px`);
    lienzo.style.setProperty('--f-abajo', `${b.abajo}px`);
  };
  ponerBordes();
  new ResizeObserver(() => {
    ajustarTamano();
    // Tras el cambio de tamaño la cámara salta (sin suavizar) al encuadre que conserva al robot
    // quieto en pantalla, y se dibuja ya en este mismo fotograma (sin un cuadro estirado).
    Object.assign(vista, cambioPendiente.consumir(performance.now()) ? vistaNormal() : objetivoVista());
    ponerCamara();
    ponerBordes();
    renderer.render(scene, camara);
  }).observe(lienzo);

  const guarda = crearGuardaTablet(rig.ctrl, rig.machine);
  const vuelo = crearVuelo(rig.ctrl);
  let acciones: Acciones = ACCIONES_VACIAS;
  const chat = crearChat(() => acciones);
  // Descanso por inactividad (F5). Los minutos los fija Python (`alDescanso`); el tiempo entra por el dt del bucle.
  const descanso = crearDescanso(rig.ctrl, rig.machine, DESCANSO_DEFECTO_MIN, (d) => acciones.dormido(d));
  escucharPuntero(lienzo, () => acciones, enChat, moverRobot, (m) => descanso.actividad(m));

  let chatVisible = false;
  let estado: EstadoJarvis = 'idle';
  let nivel = 0;
  let desdeReenvio = 0;
  let etiquetaTrabajo: string | null = null;
  const emocion = crearEmocionPuente(rig);
  const resultado = crearResultadoPuente(rig);
  const bocaVoz = new BocaVoz();
  conectarPuente({
    alEmocion: (nombre, intensidad) => {
      descanso.actividad('python');
      emocion.poner(nombre, intensidad);
    },
    alResultado: (d) => {
      descanso.actividad('python');
      resultado.poner(d);
    },
    alDescanso: (min) => descanso.configurar(min),
    alEstado: (e) => {
      estado = e;
      // Solo un estado distinto de idle es interacción: el `idle` (y su repetición) ni reinicia ni despierta.
      if (cuentaComoActividad(e)) descanso.actividad('estado');
      desdeReenvio = 0;
      if (e !== 'working') etiquetaTrabajo = null;
      // La línea de estado del chat solo vive mientras dura el trabajo.
      chat.trabajo(e === 'working' ? etiquetaTrabajo : null);
      for (const ev of eventosDeEstado(e)) rig.dispatch(ev);
    },
    alNivel: (n) => {
      nivel = n;
    },
    alCursor: (x, y) => rig.gaze.setTarget(x, y),
    alSinCursor: () => rig.gaze.clearTarget(),
    alVuelo: (vx, vy) => vuelo.poner(vx, vy),
    alMiradaEscritorio: (x, y) => {
      miradaEscritorio = { x, y };
    },
    alTrabajo: (etiqueta) => {
      etiquetaTrabajo = etiqueta;
      if (estado === 'working') chat.trabajo(etiqueta);
    },
    alBoca: (apertura, redondez) => bocaVoz.poner(apertura, redondez, performance.now()),
    alEncuadre: (e) => {
      peq = e;
      cambioPendiente.marcar(performance.now());
    },
    alChat: (abierto) => {
      chatAbierto = abierto;
      descanso.actividad('chat');
      if (!abierto) cambioPendiente.limpiar();
      chat.mostrar(abierto);
      if (abierto) guarda.abrir();
      else guarda.cerrar();
    },
    alMensaje: (rol, texto) => {
      descanso.actividad('python');
      chat.mensaje(rol, texto);
    },
    alToken: (t) => chat.token(t),
    alFinRespuesta: (t) => chat.fin(t),
    alMicrofono: (e) => chat.microfono(e),
    alTarjeta: (t) => {
      descanso.actividad('python');
      chat.tarjeta(t);
    },
    alCerebro: (c) => chat.cerebro(c),
    alRitual: () => encendido.iniciar(),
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
    guarda.tick(dt);
    descanso.tick(dt, estado);
    vuelo.tick(dt);
    encendido.tick(dt);
    // Sincronía labial: null (sin datos recientes de Python) deja el bucle `Hablar_Boca`.
    rig.face.setBocaVoz(bocaVoz.muestra(performance.now(), dt));
    const empuje = Math.max(rig.step(dt), encendido.empuje);
    emocion.tick(dt);
    resultado.tick(dt);
    // Cámara: sigue al objetivo (normal o pantalla) con suavizado; el chat solo se enseña
    // cuando ya está cerca.
    // Con el zoom al chat la cámara sigue la pantalla REAL de la tablet (tras volar o aterrizar el
    // robot queda unos cm más abajo que en el promedio de poses y el campo de entrada se cortaría).
    escena.updateMatrixWorld(true);
    if (acercar()) centroDePantalla(hueso.matrixWorld, centroPantalla);
    if (!chatAbierto) {
      despInicial = true;
      desp.x = 0;
    } else if (acercar() && despInicial) {
      // Al abrir: cabeza entera a la vista; los pies (si no caben) quedan fuera por abajo.
      const r = rectRobot();
      desp.y = reposoVertical(r.alto, lienzo.clientHeight) + 0.05 * lienzo.clientHeight; // + holgura: la coronilla no roza el borde
      despInicial = false;
    }
    const objetivo = objetivoVista();
    vista.x = suavizar(vista.x, objetivo.x, dt, TAU_CAMARA);
    vista.y = suavizar(vista.y, objetivo.y, dt, TAU_CAMARA);
    vista.z = suavizar(vista.z, objetivo.z, dt, TAU_CAMARA);
    ponerCamara();
    ponerBordes();
    informarZona(acercar() && Math.abs(vista.z - objetivo.z) < 0.04 * objetivo.z
      && Math.abs(vista.x - objetivo.x) + Math.abs(vista.y - objetivo.y) < 0.02 * objetivo.z);
    // Cerrando: en cuanto la cámara llegó al encuadre normal se avisa para encoger la ventana.
    if (chatAbierto || !esGrande()) avisadoAlejado = false;
    else if (!avisadoAlejado && Math.abs(vista.z - objetivo.z) < 0.015 * objetivo.z) {
      avisadoAlejado = true;
      acciones.alejado();
    }
    const visible = anclarChat(
      chat.panel,
      proyectarPantalla(hueso.matrixWorld, camara, lienzo.clientWidth, lienzo.clientHeight),
      { chatAbierto, base: rig.ctrl.baseActiva, zoomListo: acercar() && Math.abs(vista.z - objetivo.z) < 0.04 * objetivo.z },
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
function escucharPuntero(
  lienzo: HTMLCanvasElement,
  acciones: () => Acciones,
  enChat: () => boolean,
  moverRobot: (dx: number, dy: number) => void,
  actividad: (motivo: 'clic' | 'cursor') => void,
): void {
  let inicio: { x: number; y: number } | null = null;
  let ultimo = { x: 0, y: 0 };
  let arrastrando = false;
  lienzo.addEventListener('pointerdown', (ev) => {
    if (ev.button !== 0) return;
    actividad('clic');
    inicio = { x: ev.screenX, y: ev.screenY };
    ultimo = { ...inicio };
    arrastrando = false;
  });
  lienzo.addEventListener('pointermove', (ev) => {
    // El cursor sobre el robot (el lienzo es su ventana, recortada a su silueta) cuenta como interacción.
    actividad('cursor');
    if (!inicio || (ev.buttons & 1) === 0) return;
    if (!arrastrando && Math.hypot(ev.screenX - inicio.x, ev.screenY - inicio.y) >= UMBRAL_ARRASTRE_PX) {
      if (!enChat()) {
        inicio = null;
        acciones().arrastrar(); // el gestor de ventanas se queda con el arrastre
        return;
      }
      arrastrando = true; // tablet grande: el robot se mueve dentro de la escena
    }
    if (arrastrando) {
      moverRobot(ev.screenX - ultimo.x, ev.screenY - ultimo.y);
      ultimo = { x: ev.screenX, y: ev.screenY };
    }
  });
  lienzo.addEventListener('pointerup', () => {
    if (inicio && !arrastrando) acciones().clic();
    inicio = null;
    arrastrando = false;
  });
  lienzo.addEventListener('pointercancel', () => {
    inicio = null;
    arrastrando = false;
  });
}

iniciar().catch((e: unknown) => aviso(`No se pudo iniciar el robot: ${e instanceof Error ? e.message : String(e)}`));
