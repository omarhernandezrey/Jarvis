/**
 * Tarjetas de la tablet (rol `tarjeta` del puente): esquema estricto + dibujo.
 *
 * El MISMO esquema y los mismos topes viven en `jarvis_local/ui/robot/tarjeta_validar.py`:
 * Python valida antes de emitir y aquí se vuelve a validar al recibir (esto es código web,
 * y lo que cuenta el modelo no es de fiar). Campos desconocidos, tipos distintos o valores
 * fuera de tope se rechazan: la tarjeta entera se descarta, nunca se "arregla".
 *
 * Se dibuja SOLO con `createElement` + `textContent` (y un `<canvas>` para el gráfico): jamás
 * con `innerHTML`. La única URL que se asigna es la data URL de una imagen png/jpeg ya validada.
 */
import { z } from 'zod';

/** Tope del JSON completo (en unidades UTF-16, igual que `string.length`). */
export const MAX_TARJETA = 200_000;
/** Tope de la data URL de una imagen (dentro del tope anterior). */
export const MAX_IMAGEN = 150_000;
export const ICONOS_CLIMA = ['sol', 'nube', 'lluvia', 'tormenta', 'nieve', 'niebla'] as const;
export const MODOS_GRAFICO = ['barras', 'lineas'] as const;
export const CEREBROS = ['nube', 'local'] as const;
export type Cerebro = (typeof CEREBROS)[number];

const txt = (max: number, min = 0) => z.string().min(min).max(max);
const num = (min = -1e9, max = 1e9) => z.number().min(min).max(max);
const DATA_URL = /^data:image\/(?:png|jpeg);base64,[A-Za-z0-9+/]+={0,2}$/;

const clima = z.strictObject({
  tipo: z.literal('clima'),
  ciudad: txt(80, 1),
  descripcion: txt(80),
  icono: z.enum(ICONOS_CLIMA),
  temperatura: num(-90, 70),
  maxima: num(-90, 70).nullable().optional(),
  minima: num(-90, 70).nullable().optional(),
});
const agenda = z.strictObject({
  tipo: z.literal('agenda'),
  titulo: txt(80).optional(),
  eventos: z.array(z.strictObject({ hora: txt(20), titulo: txt(120, 1) })).max(20),
});
const correos = z.strictObject({
  tipo: z.literal('correos'),
  correos: z.array(z.strictObject({ de: txt(80, 1), asunto: txt(120) })).max(20),
});
const codigo = z.strictObject({
  tipo: z.literal('codigo'),
  lenguaje: txt(20).optional(),
  texto: txt(4000, 1),
});
const grafico = z
  .strictObject({
    tipo: z.literal('grafico'),
    modo: z.enum(MODOS_GRAFICO),
    titulo: txt(80).optional(),
    etiquetas: z.array(txt(20)).min(1).max(24),
    valores: z.array(num()).min(1).max(24),
  })
  .refine((g) => g.etiquetas.length === g.valores.length, { message: 'etiquetas y valores difieren' });
const imagen = z.strictObject({
  tipo: z.literal('imagen'),
  src: z.string().max(MAX_IMAGEN).regex(DATA_URL),
  alt: txt(120).optional(),
});
const memoria = z.strictObject({
  tipo: z.literal('memoria'),
  version: z.number().int().min(1).max(99),
  generado: txt(40),
  perfil: z.strictObject({
    nombre: txt(80),
    proyectos: z.array(txt(200)).max(20),
    preferencias: z.array(txt(200)).max(20),
    rutinas: z.array(txt(200)).max(20),
  }),
  recuerdos: z.array(z.strictObject({ id: txt(16), texto: txt(200), fecha: txt(10) })).max(20),
  ultima_sesion: z.strictObject({ fecha: txt(10), resumen: txt(600) }).nullable(),
  temas_abiertos: z.array(txt(200)).max(20),
  totales: z.strictObject({ recuerdos: z.number().int().min(0).max(1_000_000), perfil: z.number().int().min(0).max(1_000_000) }),
});
const plan = z.strictObject({
  tipo: z.literal('plan'),
  titulo: txt(80).optional(),
  pasos: z.array(z.strictObject({ hora: txt(20).optional(), texto: txt(160, 1), hecho: z.boolean().optional() })).min(1).max(20),
});

const ESQUEMA = z.discriminatedUnion('tipo', [clima, agenda, correos, codigo, grafico, imagen, memoria, plan]);
export type Tarjeta = z.infer<typeof ESQUEMA>;
export const TIPOS_TARJETA = ['clima', 'agenda', 'correos', 'codigo', 'grafico', 'imagen', 'memoria', 'plan'] as const;

/** Tarjeta válida (de un objeto o de un texto JSON) o `null`. Nunca lanza. */
export function parseTarjeta(entrada: unknown): Tarjeta | null {
  try {
    let datos = entrada;
    if (typeof entrada === 'string') {
      if (entrada.length > MAX_TARJETA) return null;
      datos = JSON.parse(entrada);
    } else if (typeof entrada === 'object' && entrada !== null) {
      if (JSON.stringify(entrada).length > MAX_TARJETA) return null;
    }
    const r = ESQUEMA.safeParse(datos);
    return r.success ? r.data : null;
  } catch {
    return null;
  }
}

export const esCerebro = (v: unknown): v is Cerebro => typeof v === 'string' && (CEREBROS as readonly string[]).includes(v);

// ── dibujo ──────────────────────────────────────────────────────────────────────

/** Lo mínimo de `Document` que se usa (los tests pasan un doble sin DOM). */
export type Fabrica = Pick<Document, 'createElement'>;

function el<K extends keyof HTMLElementTagNameMap>(doc: Fabrica, tag: K, clase?: string, texto?: string): HTMLElementTagNameMap[K] {
  const e = doc.createElement(tag);
  if (clase) e.className = clase;
  if (texto !== undefined) e.textContent = texto;
  return e;
}

const EMOJI_CLIMA: Record<(typeof ICONOS_CLIMA)[number], string> = {
  sol: '☀️', nube: '☁️', lluvia: '🌧️', tormenta: '⛈️', nieve: '❄️', niebla: '🌫️',
};

const grado = (n: number) => `${Math.round(n)}°`;

function filas(doc: Fabrica, clase: string, items: ReadonlyArray<readonly [string, string]>): HTMLElement {
  const lista = el(doc, 'div', clase);
  for (const [a, b] of items) {
    const fila = el(doc, 'div', 'fila');
    fila.append(el(doc, 'span', 'a', a), el(doc, 'span', 'b', b));
    lista.append(fila);
  }
  return lista;
}

function seccion(doc: Fabrica, titulo: string, items: readonly string[]): HTMLElement | null {
  if (items.length === 0) return null;
  const s = el(doc, 'div', 'seccion');
  s.append(el(doc, 'div', 'rotulo', titulo));
  for (const t of items) s.append(el(doc, 'div', 'item', t));
  return s;
}

/** Barras o líneas simples en un `<canvas>` (sin librerías). Exportada: los tests la espían. */
export function dibujarGrafico(ctx: CanvasRenderingContext2D, ancho: number, alto: number, g: { modo: 'barras' | 'lineas'; etiquetas: readonly string[]; valores: readonly number[] }): void {
  const margen = { izq: 8, der: 8, arriba: 8, abajo: 22 };
  const w = ancho - margen.izq - margen.der;
  const h = alto - margen.arriba - margen.abajo;
  const min = Math.min(0, ...g.valores);
  const max = Math.max(0, ...g.valores);
  const rango = max - min || 1;
  const y = (v: number) => margen.arriba + h - ((v - min) / rango) * h;
  const n = g.valores.length;
  const paso = w / n;
  ctx.clearRect(0, 0, ancho, alto);
  ctx.strokeStyle = '#00d1ff55';
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(margen.izq, y(0));
  ctx.lineTo(ancho - margen.der, y(0));
  ctx.stroke();
  ctx.fillStyle = '#00d1ff';
  ctx.strokeStyle = '#00d1ff';
  if (g.modo === 'barras') {
    const ancha = Math.max(2, paso * 0.62);
    g.valores.forEach((v, i) => {
      const x = margen.izq + i * paso + (paso - ancha) / 2;
      const y0 = y(0);
      const y1 = y(v);
      ctx.fillRect(x, Math.min(y0, y1), ancha, Math.max(1, Math.abs(y0 - y1)));
    });
  } else {
    ctx.lineWidth = 2;
    ctx.beginPath();
    g.valores.forEach((v, i) => {
      const x = margen.izq + i * paso + paso / 2;
      if (i === 0) ctx.moveTo(x, y(v));
      else ctx.lineTo(x, y(v));
    });
    ctx.stroke();
    g.valores.forEach((v, i) => {
      ctx.beginPath();
      ctx.arc(margen.izq + i * paso + paso / 2, y(v), 2.5, 0, Math.PI * 2);
      ctx.fill();
    });
  }
  // Etiquetas: solo las que caben (cada `salto` columnas).
  ctx.fillStyle = '#8fb8c8';
  ctx.font = '11px system-ui, sans-serif';
  ctx.textAlign = 'center';
  const salto = Math.max(1, Math.ceil(n / 8));
  g.etiquetas.forEach((e, i) => {
    if (i % salto === 0) ctx.fillText(e.slice(0, 8), margen.izq + i * paso + paso / 2, alto - 7);
  });
}

/** Construye el elemento de una tarjeta ya validada. Solo `createElement` + `textContent`. */
export function renderTarjeta(doc: Fabrica, t: Tarjeta): HTMLElement {
  const raiz = el(doc, 'div', `tarjeta ${t.tipo}`);
  switch (t.tipo) {
    case 'clima': {
      raiz.append(el(doc, 'span', 'icono', EMOJI_CLIMA[t.icono]));
      const centro = el(doc, 'div', 'centro');
      centro.append(el(doc, 'div', 'ciudad', t.ciudad), el(doc, 'div', 'desc', t.descripcion));
      const mm: string[] = [];
      if (t.maxima != null) mm.push(`máx ${grado(t.maxima)}`);
      if (t.minima != null) mm.push(`mín ${grado(t.minima)}`);
      if (mm.length) centro.append(el(doc, 'div', 'minmax', mm.join(' · ')));
      raiz.append(centro, el(doc, 'span', 'temp', grado(t.temperatura)));
      break;
    }
    case 'agenda':
      raiz.append(el(doc, 'div', 'titulo', t.titulo ?? 'Agenda'));
      raiz.append(t.eventos.length
        ? filas(doc, 'filas', t.eventos.map((e) => [e.hora, e.titulo] as const))
        : el(doc, 'div', 'vacio', 'Sin eventos próximos.'));
      break;
    case 'correos':
      raiz.append(el(doc, 'div', 'titulo', 'Correos'));
      raiz.append(t.correos.length
        ? filas(doc, 'filas', t.correos.map((c) => [c.de, c.asunto] as const))
        : el(doc, 'div', 'vacio', 'Sin correos nuevos.'));
      break;
    case 'codigo': {
      if (t.lenguaje) raiz.append(el(doc, 'div', 'titulo', t.lenguaje));
      raiz.append(el(doc, 'pre', 'bloque', t.texto));
      break;
    }
    case 'grafico': {
      if (t.titulo) raiz.append(el(doc, 'div', 'titulo', t.titulo));
      const lienzo = el(doc, 'canvas', 'lienzo-grafico');
      lienzo.width = 640;
      lienzo.height = 180;
      const ctx = lienzo.getContext('2d');
      if (ctx) dibujarGrafico(ctx, lienzo.width, lienzo.height, t);
      raiz.append(lienzo);
      break;
    }
    case 'imagen': {
      const img = el(doc, 'img', 'captura');
      img.alt = t.alt ?? '';
      img.src = t.src; // data URL png/jpeg validada por el esquema
      raiz.append(img);
      break;
    }
    case 'memoria': {
      const nombre = t.perfil.nombre;
      raiz.append(el(doc, 'div', 'titulo', nombre ? `Memoria · ${nombre}` : 'Memoria'));
      const bloques = [
        seccion(doc, 'Proyectos', t.perfil.proyectos),
        seccion(doc, 'Preferencias', t.perfil.preferencias),
        seccion(doc, 'Rutinas', t.perfil.rutinas),
        seccion(doc, 'Recuerdos', t.recuerdos.slice(0, 5).map((r) => r.texto)),
        t.ultima_sesion ? seccion(doc, `Última sesión (${t.ultima_sesion.fecha})`, [t.ultima_sesion.resumen]) : null,
        seccion(doc, 'Temas abiertos', t.temas_abiertos),
      ];
      for (const b of bloques) if (b) raiz.append(b);
      const mas = t.totales.recuerdos - Math.min(5, t.recuerdos.length);
      const pie = `${t.totales.recuerdos} recuerdos · ${t.totales.perfil} datos de perfil` + (mas > 0 ? ` (+${mas} sin mostrar)` : '');
      raiz.append(el(doc, 'div', 'pie', pie));
      break;
    }
    case 'plan': {
      raiz.append(el(doc, 'div', 'titulo', t.titulo ?? 'Plan del día'));
      raiz.append(filas(doc, 'filas', t.pasos.map((p) => [`${p.hecho ? '☑' : '☐'} ${p.hora ?? ''}`.trim(), p.texto] as const)));
      break;
    }
  }
  return raiz;
}
