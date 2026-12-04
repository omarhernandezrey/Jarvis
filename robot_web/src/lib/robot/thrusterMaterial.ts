/**
 * Llama de los propulsores (`EX_Energia`, materiales `RB_Energia_*`), sin texturas nuevas.
 * Parchea con `onBeforeCompile` copias propias de esos materiales: ruido que corre de la tobera a
 * la punta, núcleo caliente casi blanco junto a la tobera, parpadeo de emisión, punta desvanecida,
 * borde suave y mezcla aditiva sin `depthWrite`. El penacho se alarga con el empuje
 * (`RobotApi.empuje`) desplazando cada vértice por el eje de su propio penacho.
 *
 * UV: Blender pinta v = 0 en la tobera y 1 en la punta, pero glTF invierte V al exportar, así que
 * en three `uv.y` vale 1 en la tobera: el shader trabaja con `t = 1 - uv.y`.
 *
 * Sin recursos de GL propios: tras `webglcontextlost` three recompila y vuelve a llamar al parche.
 */
import { AdditiveBlending, BufferAttribute, type BufferGeometry, type Material, type Mesh, type Object3D } from 'three';

/** Prefijo de los materiales de la llama en el GLB (RB_Energia_Azul, RB_Energia_Cian). */
export const PREFIJO_LLAMA = 'RB_Energia';

const DOS_PI = Math.PI * 2;
/** Parpadeo: frecuencia instantánea entre 8 y 14 Hz (11 ± 3) con jitter. */
const FREC_CENTRAL_HZ = 11;
const FREC_DESVIO_HZ = 3;
const FREC_BARRIDO_HZ = 0.31;
const AMPLITUD_PARPADEO = 0.18;
const AMPLITUD_JITTER = 0.2;
const MUESTRAS_JITTER_HZ = 12;
/** Movimiento reducido: solo un pulso lento y suave. */
const PULSO_REDUCIDO_HZ = 0.4;
const PULSO_REDUCIDO_AMPLITUD = 0.08;
const INTENSIDAD_MAX = 2;
/** Largo del penacho respecto al modelado: con empuje 1 mide casi el doble. */
const LARGO_POR_EMPUJE = 1.9;
const LARGO_MIN = 0.15;
const LARGO_MAX = 3;
/** Velocidad del ruido con movimiento reducido (fracción de la normal). */
const RITMO_RUIDO_REDUCIDO = 0.15;

function hash(n: number): number {
  const s = Math.sin(n * 127.1) * 43758.5453;
  return s - Math.floor(s);
}

/**
 * Intensidad de la llama (0..2): el empuje multiplicado por un parpadeo de 8 a 14 Hz con jitter,
 * o por un pulso lento de 0.4 Hz con `reducido`. Pura y determinista; entradas no finitas se sanean.
 */
export function intensidadLlama(empuje: number, t: number, reducido: boolean): number {
  const base = Math.min(Math.max(Number.isFinite(empuje) ? empuje : 1, 0), INTENSIDAD_MAX);
  const tiempo = Number.isFinite(t) ? t : 0;
  if (reducido) return base * (1 + PULSO_REDUCIDO_AMPLITUD * Math.sin(DOS_PI * PULSO_REDUCIDO_HZ * tiempo));
  // Fase = integral de la frecuencia instantánea: sin saltos al barrer entre 8 y 14 Hz.
  const w = DOS_PI * FREC_BARRIDO_HZ;
  const fase = DOS_PI * (FREC_CENTRAL_HZ * tiempo + (FREC_DESVIO_HZ * (1 - Math.cos(w * tiempo))) / w);
  const jitter = (hash(Math.floor(tiempo * MUESTRAS_JITTER_HZ)) - 0.5) * AMPLITUD_JITTER;
  return Math.min(Math.max(base * (1 + AMPLITUD_PARPADEO * Math.sin(fase) + jitter), 0), INTENSIDAD_MAX);
}

/** Atributo por vértice: eje (reposo) de la tobera a la punta de su penacho. */
export const ATRIBUTO_EJE = 'llamaEje';

/** Factor de largo del penacho (1 = el modelado) para una intensidad de `intensidadLlama`. */
export function largoLlama(intensidad: number): number {
  const i = Number.isFinite(intensidad) ? intensidad : 1;
  return Math.min(Math.max(LARGO_POR_EMPUJE * i, LARGO_MIN), LARGO_MAX);
}

const GLSL_RUIDO = /* glsl */ `
float llamaHash(vec3 p) {
  p = fract(p * 0.3183099 + 0.1);
  p *= 17.0;
  return fract(p.x * p.y * p.z * (p.x + p.y + p.z));
}
float llamaRuido(vec3 x) {
  vec3 i = floor(x);
  vec3 f = fract(x);
  f = f * f * (3.0 - 2.0 * f);
  return mix(
    mix(mix(llamaHash(i), llamaHash(i + vec3(1.0, 0.0, 0.0)), f.x),
        mix(llamaHash(i + vec3(0.0, 1.0, 0.0)), llamaHash(i + vec3(1.0, 1.0, 0.0)), f.x), f.y),
    mix(mix(llamaHash(i + vec3(0.0, 0.0, 1.0)), llamaHash(i + vec3(1.0, 0.0, 1.0)), f.x),
        mix(llamaHash(i + vec3(0.0, 1.0, 1.0)), llamaHash(i + vec3(1.0, 1.0, 1.0)), f.x), f.y),
    f.z);
}
`;

interface Uniforme {
  value: number;
}
interface ShaderParcheable {
  uniforms: Record<string, Uniforme>;
  vertexShader: string;
  fragmentShader: string;
}

function parchear(shader: ShaderParcheable, u: Uniformes): void {
  shader.uniforms.uTime = u.tiempo;
  shader.uniforms.uIntensidad = u.intensidad;
  shader.uniforms.uLargo = u.largo;
  shader.vertexShader = shader.vertexShader
    .replace(
      '#include <common>',
      `#include <common>\nvarying vec2 vLlamaUv;\nattribute vec3 ${ATRIBUTO_EJE};\nuniform float uLargo;`,
    )
    .replace(
      '#include <begin_vertex>',
      // Antes del skinning: el desplazamiento va en el espacio de reposo, por el eje del penacho.
      `#include <begin_vertex>\nvLlamaUv = uv;\ntransformed += ${ATRIBUTO_EJE} * (1.0 - uv.y) * (uLargo - 1.0);`,
    );
  shader.fragmentShader = shader.fragmentShader
    .replace(
      '#include <common>',
      `#include <common>\nvarying vec2 vLlamaUv;\nuniform float uTime;\nuniform float uIntensidad;\n${GLSL_RUIDO}`,
    )
    .replace(
      '#include <color_fragment>',
      /* glsl */ `#include <color_fragment>
      float llamaT = 1.0 - vLlamaUv.y; // 0 en la tobera, 1 en la punta
      float llamaAng = vLlamaUv.x * 6.28318530718;
      // u = ángulo/2π: se muestrea sobre un círculo para que no haya costura; el ruido baja hacia la punta.
      float llamaN = llamaRuido(vec3(cos(llamaAng) * 1.6, sin(llamaAng) * 1.6, llamaT * 4.0 - uTime * 3.2));
      float llamaN2 = llamaRuido(vec3(cos(llamaAng) * 3.2, sin(llamaAng) * 3.2, llamaT * 9.0 - uTime * 6.0));
      float llamaTurb = llamaN * 0.65 + llamaN2 * 0.35;
      float llamaPunta = 1.0 - smoothstep(0.45, 1.0, llamaT + (llamaTurb - 0.5) * 0.45);
      float llamaCalor = pow(1.0 - llamaT, 2.2);
      diffuseColor.a = clamp(diffuseColor.a + llamaCalor * 0.35, 0.0, 1.0) * llamaPunta * clamp(uIntensidad, 0.0, 1.0);`,
    )
    .replace(
      '#include <emissivemap_fragment>',
      /* glsl */ `#include <emissivemap_fragment>
      // Borde suave: el penacho se ve como gas, no como un cono sólido.
      float llamaFrente = abs(dot(normal, normalize(vViewPosition)));
      diffuseColor.a *= smoothstep(0.05, 0.55, llamaFrente);
      // Núcleo caliente: junto a la tobera el color tiende a blanco.
      float llamaPico = max(max(totalEmissiveRadiance.r, totalEmissiveRadiance.g), totalEmissiveRadiance.b);
      totalEmissiveRadiance = mix(totalEmissiveRadiance, vec3(llamaPico), llamaCalor * 0.7);
      totalEmissiveRadiance *= uIntensidad * (0.7 + 0.6 * llamaTurb) * (0.35 + 0.65 * llamaPunta) * (1.0 + llamaCalor);`,
    );
}

/** Umbrales de `uv.y` para reconocer los anillos de tobera y la punta. */
const UMBRAL_TOBERA = 0.95;
const UMBRAL_PUNTA = 0.05;

/**
 * Copia la geometría y le añade `llamaEje`: por cada penacho (vértices agrupados por su hueso
 * dominante) el vector de la tobera (uv.y ≈ 1) a la punta (uv.y ≈ 0), en el espacio de reposo.
 */
export function geometriaConEje(original: BufferGeometry): BufferGeometry {
  const g = original.clone();
  const pos = g.getAttribute('position');
  const uv = g.getAttribute('uv');
  const eje = new Float32Array(pos.count * 3);
  if (!uv) {
    g.setAttribute(ATRIBUTO_EJE, new BufferAttribute(eje, 3));
    return g;
  }
  const indices = g.getAttribute('skinIndex');
  const pesos = g.getAttribute('skinWeight');
  const grupoDe = new Int32Array(pos.count);
  for (let i = 0; i < pos.count; i++) {
    if (!indices || !pesos) continue;
    let mejor = 0;
    let peso = -1;
    for (let k = 0; k < 4; k++) {
      const w = pesos.getComponent(i, k);
      if (w > peso) {
        peso = w;
        mejor = indices.getComponent(i, k);
      }
    }
    grupoDe[i] = mejor;
  }
  const sumas = new Map<number, { tobera: number[]; punta: number[] }>();
  for (let i = 0; i < pos.count; i++) {
    const v = uv.getY(i);
    const lado = v >= UMBRAL_TOBERA ? 'tobera' : v <= UMBRAL_PUNTA ? 'punta' : null;
    if (!lado) continue;
    let s = sumas.get(grupoDe[i]);
    if (!s) sumas.set(grupoDe[i], (s = { tobera: [0, 0, 0, 0], punta: [0, 0, 0, 0] }));
    const a = s[lado];
    a[0] += pos.getX(i);
    a[1] += pos.getY(i);
    a[2] += pos.getZ(i);
    a[3]++;
  }
  const ejes = new Map<number, [number, number, number]>();
  for (const [grupo, { tobera, punta }] of sumas) {
    if (!tobera[3] || !punta[3]) continue;
    ejes.set(grupo, [0, 1, 2].map((c) => punta[c] / punta[3] - tobera[c] / tobera[3]) as [number, number, number]);
  }
  for (let i = 0; i < pos.count; i++) {
    const e = ejes.get(grupoDe[i]);
    if (e) eje.set(e, i * 3);
  }
  g.setAttribute(ATRIBUTO_EJE, new BufferAttribute(eje, 3));
  return g;
}

interface Uniformes {
  tiempo: Uniforme;
  intensidad: Uniforme;
  largo: Uniforme;
}

export interface LlamaPropulsor {
  /** Fija el tiempo y la intensidad (llamar desde el `useFrame` existente). */
  actualizar(t: number, empuje: number, reducido: boolean): void;
  /** Devuelve los materiales originales a las mallas y libera las copias. */
  dispose(): void;
}

/** Sustituye por copias parcheadas los materiales `RB_Energia*` de la escena (los originales quedan intactos). */
export function crearLlamaPropulsor(escena: Object3D): LlamaPropulsor {
  const u: Uniformes = { tiempo: { value: 0 }, intensidad: { value: 1 }, largo: { value: 1 } };
  const restos: Array<{ malla: Mesh; original: Material | Material[]; geometria: BufferGeometry }> = [];
  const copias: Material[] = [];
  const geometrias: BufferGeometry[] = [];
  /** Tiempo del ruido: con movimiento reducido avanza más lento, sin saltos al alternar. */
  let tiempoRuido = 0;
  let tPrevio: number | null = null;

  const esLlama = (m: Material) => m.name.startsWith(PREFIJO_LLAMA);
  const copiar = (m: Material): Material => {
    const c = m.clone();
    c.transparent = true;
    c.depthWrite = false;
    c.blending = AdditiveBlending;
    c.onBeforeCompile = (shader) => parchear(shader as unknown as ShaderParcheable, u);
    c.customProgramCacheKey = () => 'robot-llama-v2';
    c.needsUpdate = true;
    copias.push(c);
    return c;
  };

  escena.traverse((o) => {
    const malla = o as Mesh;
    if (!malla.isMesh) return;
    const original = malla.material;
    const lista = Array.isArray(original) ? original : [original];
    if (!lista.some(esLlama)) return;
    restos.push({ malla, original, geometria: malla.geometry });
    // Copia propia: la geometría original es compartida por todas las instancias del GLB.
    const conEje = geometriaConEje(malla.geometry);
    geometrias.push(conEje);
    malla.geometry = conEje;
    malla.material = Array.isArray(original) ? original.map((m) => (esLlama(m) ? copiar(m) : m)) : copiar(original);
  });

  return {
    actualizar(t, empuje, reducido) {
      const ahora = Number.isFinite(t) ? t : 0;
      const dt = tPrevio === null ? 0 : Math.min(Math.max(ahora - tPrevio, 0), 0.1);
      tPrevio = ahora;
      tiempoRuido += dt * (reducido ? RITMO_RUIDO_REDUCIDO : 1);
      u.tiempo.value = tiempoRuido;
      u.intensidad.value = intensidadLlama(empuje, ahora, reducido);
      u.largo.value = largoLlama(u.intensidad.value);
    },
    dispose() {
      for (const { malla, original, geometria } of restos) {
        malla.material = original;
        malla.geometry = geometria;
      }
      for (const c of copias) c.dispose();
      for (const g of geometrias) g.dispose();
      restos.length = 0;
      copias.length = 0;
      geometrias.length = 0;
    },
  };
}
