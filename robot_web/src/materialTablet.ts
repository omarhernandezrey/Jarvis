/**
 * Aspecto realista de la tablet: carcasa de aluminio gris piedra metalizado, bisel negro brillante y
 * display de cristal apagado (el chat HTML se proyecta encima). Solo toca las mallas de la tablet
 * (`EX_Tablet` / hueso `tablet`): los materiales que comparte con el robot (p. ej. el blanco de la
 * carcasa) se sustituyen por uno NUEVO en esas mallas, nunca se mutan, para no teñir el cuerpo.
 * Sin archivos externos: el micrograno cepillado es una textura generada aquí.
 */
import {
  Color,
  DataTexture,
  LinearFilter,
  LinearMipmapLinearFilter,
  MeshPhysicalMaterial,
  RepeatWrapping,
  RGBAFormat,
  type Material,
  type Mesh,
  type Object3D,
  type Scene,
} from 'three';

/** Nombres (nodo o hueso) que delimitan la tablet. */
const RAICES_TABLET = ['EX_Tablet', 'tablet'] as const;
/** Marca en `userData` de los materiales ya generados (idempotencia). */
const MARCA = 'aspectoTablet';

type Rol = 'carcasa' | 'canto' | 'bisel' | 'display' | 'lente' | 'letras';

/** Material original (por nombre) -> rol. Lo que no aparezca aquí (LEDs, acentos, hueco) se respeta. */
const ROL_POR_MATERIAL: Readonly<Record<string, Rol>> = {
  RB_Blanco_Carcasa: 'carcasa',
  RB_Azul_LED: 'carcasa',
  TB_Marco: 'carcasa',
  TB_Canto: 'canto',
  RB_Pantalla_Negra: 'bisel',
  TB_Fondo: 'display',
  TB_Lente: 'lente',
  JV_Letras: 'letras',
};

/** Parámetros PBR por rol (exportados para los tests). */
export const ASPECTO = {
  carcasa: { color: '#6c7076', metalness: 0.85, roughness: 0.45, clearcoat: 0.1, envMapIntensity: 0.25 },
  canto: { color: '#8a8f96', metalness: 1, roughness: 0.32, clearcoat: 0.2, envMapIntensity: 0.4 },
  bisel: { color: '#08090c', metalness: 0, roughness: 0.22, clearcoat: 0.35, envMapIntensity: 0.12 },
  display: { color: '#03060c', metalness: 0.1, roughness: 0.18, clearcoat: 0.4, envMapIntensity: 0.15 },
  lente: { color: '#04060d', metalness: 0.7, roughness: 0.05, clearcoat: 1, envMapIntensity: 1 },
  letras: { color: '#e8eef4', metalness: 0.2, roughness: 0.35, clearcoat: 0, envMapIntensity: 1 },
} as const;

let texturaGrano: DataTexture | undefined;

/** Micrograno cepillado (trazos horizontales + ruido fino) como mapa de rugosidad/relieve. Determinista. */
export function crearTexturaGrano(lado = 256): DataTexture {
  const datos = new Uint8Array(lado * lado * 4);
  let semilla = 1234567;
  const azar = () => {
    semilla = (Math.imul(semilla, 1664525) + 1013904223) >>> 0;
    return semilla / 4294967296;
  };
  // Un valor por fila (trazo largo) + ruido por píxel: aspecto de aluminio cepillado.
  for (let y = 0; y < lado; y++) {
    const fila = 0.5 + (azar() - 0.5) * 0.5;
    for (let x = 0; x < lado; x++) {
      const v = fila + (azar() - 0.5) * 0.18;
      const b = Math.max(0, Math.min(255, Math.round(v * 255)));
      datos.set([b, b, b, 255], (y * lado + x) * 4);
    }
  }
  const t = new DataTexture(datos, lado, lado, RGBAFormat);
  t.wrapS = t.wrapT = RepeatWrapping;
  t.magFilter = LinearFilter;
  t.minFilter = LinearMipmapLinearFilter;
  t.generateMipmaps = true;
  t.needsUpdate = true;
  return t;
}

function grano(): DataTexture {
  texturaGrano ??= crearTexturaGrano();
  return texturaGrano;
}

function crearMaterial(rol: Rol, original: Material): MeshPhysicalMaterial {
  const p = ASPECTO[rol];
  const m = new MeshPhysicalMaterial({
    color: new Color(p.color),
    metalness: p.metalness,
    roughness: p.roughness,
    clearcoat: p.clearcoat,
    clearcoatRoughness: rol === 'display' || rol === 'bisel' ? 0.03 : 0.25,
    envMapIntensity: p.envMapIntensity,
  });
  m.name = `${original.name || 'tablet'}__tablet`;
  m.userData[MARCA] = rol;
  if (rol === 'letras') {
    m.emissive = new Color('#9fb6c8');
    m.emissiveIntensity = 0.25;
  }
  if (rol === 'display') m.ior = 1.5;
  return m;
}

function esTablet(o: Object3D): boolean {
  for (let n: Object3D | null = o; n; n = n.parent) if ((RAICES_TABLET as readonly string[]).includes(n.name)) return true;
  return false;
}

/**
 * Aplica el aspecto a todas las mallas de la tablet bajo `escena`. Idempotente: los materiales ya
 * convertidos se reconocen por su marca y no se vuelven a tocar.
 */
export function aplicarAspectoTablet(escena: Object3D): void {
  const cache = new Map<string, MeshPhysicalMaterial>();
  // `material.envMapIntensity` solo rige con un `envMap` propio; con `scene.environment` se ignora y el
  // HDR de la escena (intensidad 1) deja la tablet blanca. Cada material lleva su envMap con su intensidad.
  let raiz: Object3D = escena;
  while (raiz.parent) raiz = raiz.parent;
  const entorno = (raiz as Scene).environment ?? null;
  escena.traverse((o) => {
    const malla = o as Mesh;
    if (!malla.isMesh || !esTablet(malla)) return;
    const convertir = (orig: Material): Material => {
      if (orig.userData?.[MARCA]) return orig;
      const rol = ROL_POR_MATERIAL[orig.name];
      if (!rol) return orig;
      // Un material por (rol, original): comparte entre las mallas de la tablet pero nunca con el robot.
      const clave = `${rol}:${orig.uuid}`;
      let m = cache.get(clave);
      if (!m) {
        m = crearMaterial(rol, orig);
        m.envMap = entorno;
        if ((rol === 'carcasa' || rol === 'canto') && malla.geometry?.getAttribute('uv')) {
          m.roughnessMap = grano();
          m.bumpMap = grano();
          m.bumpScale = 0.4;
        }
        cache.set(clave, m);
      }
      return m;
    };
    malla.material = Array.isArray(malla.material) ? malla.material.map(convertir) : convertir(malla.material);
  });
}
