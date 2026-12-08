/**
 * Markdown -> DOM para las burbujas de Jarvis.
 * Solo `createElement` / `createTextNode` / `textContent`: jamás se interpreta HTML del texto,
 * así que `<script>` o `<img onerror>` quedan como texto literal. Lo no reconocido se muestra tal cual.
 */

/** Lo mínimo de `Document` que se usa (los tests pasan un doble sin DOM). */
export type FabricaMd = Pick<Document, 'createElement' | 'createTextNode'>;

const RE_URL_SEGURA = /^https?:\/\/[^\s<>"'`]+$/i;
const RE_INLINE = /`([^`\n]+)`|\*\*(\S(?:[^\n]*?\S)?)\*\*|\*([^*\s](?:[^*\n]*?[^*\s])?)\*|\[([^\]\n]+)\]\(([^)\s]+)\)/g;
const RE_FENCE = /^\s*```/;
const RE_TITULO = /^\s{0,3}(#{1,3})\s+(.*?)\s*#*\s*$/;
const RE_UL = /^\s*[-*]\s+(.*)$/;
const RE_OL = /^\s*\d{1,9}[.)]\s+(.*)$/;
const RE_SEP_TABLA = /^\s*\|?\s*:?-{1,}:?\s*(\|\s*:?-{1,}:?\s*)*\|?\s*$/;

/** Solo http/https; cualquier otro esquema (javascript:, data:, ...) no se enlaza. */
export function urlSegura(url: string): boolean {
  if (!RE_URL_SEGURA.test(url)) return false;
  try {
    const u = new URL(url);
    return u.protocol === 'http:' || u.protocol === 'https:';
  } catch {
    return false;
  }
}

function el<K extends keyof HTMLElementTagNameMap>(doc: FabricaMd, tag: K, texto?: string): HTMLElementTagNameMap[K] {
  const e = doc.createElement(tag);
  if (texto !== undefined) e.textContent = texto;
  return e;
}

function inline(doc: FabricaMd, padre: HTMLElement, texto: string): void {
  const re = new RegExp(RE_INLINE.source, 'g');
  let desde = 0;
  let m: RegExpExecArray | null;
  const plano = (t: string) => {
    if (t) padre.append(doc.createTextNode(t));
  };
  while ((m = re.exec(texto)) !== null) {
    plano(texto.slice(desde, m.index));
    desde = m.index + m[0].length;
    if (m[1] !== undefined) {
      padre.append(el(doc, 'code', m[1]));
    } else if (m[2] !== undefined) {
      const b = el(doc, 'strong');
      inline(doc, b, m[2]);
      padre.append(b);
    } else if (m[3] !== undefined) {
      const i = el(doc, 'em');
      inline(doc, i, m[3]);
      padre.append(i);
    } else if (urlSegura(m[5] ?? '')) {
      const a = el(doc, 'a');
      a.href = m[5]!;
      a.target = '_blank';
      a.rel = 'noopener noreferrer';
      a.textContent = m[4]!;
      padre.append(a);
    } else {
      plano(m[0]); // enlace con esquema no permitido: texto plano
    }
  }
  plano(texto.slice(desde));
}

function celdas(linea: string): string[] {
  let s = linea.trim();
  if (s.startsWith('|')) s = s.slice(1);
  if (s.endsWith('|')) s = s.slice(0, -1);
  return s.split('|').map((c) => c.trim());
}

const esTabla = (lineas: string[], i: number): boolean =>
  lineas[i]!.includes('|') && i + 1 < lineas.length && lineas[i + 1]!.includes('-') && RE_SEP_TABLA.test(lineas[i + 1]!);

const inicioBloque = (lineas: string[], i: number): boolean => {
  const l = lineas[i]!;
  return RE_FENCE.test(l) || RE_TITULO.test(l) || RE_UL.test(l) || RE_OL.test(l) || esTabla(lineas, i);
};

/** Convierte markdown en un `<div class="md">`. Nunca lanza: lo que no entiende queda como texto. */
export function renderMarkdown(doc: FabricaMd, fuente: string): HTMLElement {
  const raiz = el(doc, 'div');
  raiz.className = 'md';
  const lineas = fuente.replace(/\r\n?/g, '\n').split('\n');
  let i = 0;
  while (i < lineas.length) {
    const linea = lineas[i]!;
    if (!linea.trim()) {
      i++;
      continue;
    }
    if (RE_FENCE.test(linea)) {
      const cuerpo: string[] = [];
      i++;
      while (i < lineas.length && !RE_FENCE.test(lineas[i]!)) cuerpo.push(lineas[i++]!);
      i++; // cierre (o fin del texto si no se cerró)
      const pre = el(doc, 'pre');
      pre.append(el(doc, 'code', cuerpo.join('\n')));
      raiz.append(pre);
      continue;
    }
    const t = RE_TITULO.exec(linea);
    if (t) {
      const h = el(doc, `h${t[1]!.length}` as 'h1' | 'h2' | 'h3');
      inline(doc, h, t[2]!);
      raiz.append(h);
      i++;
      continue;
    }
    if (esTabla(lineas, i)) {
      const tabla = el(doc, 'table');
      const cab = celdas(lineas[i]!);
      const fila = el(doc, 'tr');
      for (const c of cab) {
        const th = el(doc, 'th');
        inline(doc, th, c);
        fila.append(th);
      }
      const thead = el(doc, 'thead');
      thead.append(fila);
      tabla.append(thead);
      const tbody = el(doc, 'tbody');
      i += 2;
      while (i < lineas.length && lineas[i]!.trim() && lineas[i]!.includes('|')) {
        const tr = el(doc, 'tr');
        const cs = celdas(lineas[i]!);
        for (let k = 0; k < cab.length; k++) {
          const td = el(doc, 'td');
          inline(doc, td, cs[k] ?? '');
          tr.append(td);
        }
        tbody.append(tr);
        i++;
      }
      tabla.append(tbody);
      const envoltorio = el(doc, 'div');
      envoltorio.className = 'md-tabla';
      envoltorio.append(tabla);
      raiz.append(envoltorio);
      continue;
    }
    const ordenada = RE_OL.test(linea);
    if (ordenada || RE_UL.test(linea)) {
      const re = ordenada ? RE_OL : RE_UL;
      const lista = el(doc, ordenada ? 'ol' : 'ul');
      let m: RegExpExecArray | null;
      while (i < lineas.length && (m = re.exec(lineas[i]!)) !== null) {
        const li = el(doc, 'li');
        inline(doc, li, m[1]!);
        lista.append(li);
        i++;
      }
      raiz.append(lista);
      continue;
    }
    const p = el(doc, 'p');
    let primera = true;
    while (i < lineas.length && lineas[i]!.trim() && (primera || !inicioBloque(lineas, i))) {
      if (!primera) p.append(el(doc, 'br'));
      inline(doc, p, lineas[i]!.trim());
      primera = false;
      i++;
    }
    raiz.append(p);
  }
  return raiz;
}
