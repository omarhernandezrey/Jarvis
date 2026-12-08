import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { renderMarkdown, urlSegura, type FabricaMd } from '../src/markdown.ts';

// Doble mínimo de DOM (este Node no trae jsdom). Cualquier intento de HTML crudo lanza.
class Nodo {
  children: Nodo[] = [];
  className = '';
  textContent = '';
  href = '';
  target = '';
  rel = '';
  constructor(public tag: string) {}
  append(...n: Nodo[]) {
    this.children.push(...n);
  }
  set innerHTML(_: string) {
    throw new Error('innerHTML prohibido');
  }
  set outerHTML(_: string) {
    throw new Error('outerHTML prohibido');
  }
  insertAdjacentHTML() {
    throw new Error('insertAdjacentHTML prohibido');
  }
}
const doc = {
  createElement: (t: string) => new Nodo(t),
  createTextNode: (t: string) => Object.assign(new Nodo('#text'), { textContent: t }),
} as unknown as FabricaMd;
const md = (s: string) => renderMarkdown(doc, s) as unknown as Nodo;
const todos = (n: Nodo): Nodo[] => [n, ...n.children.flatMap(todos)];
const tags = (n: Nodo) => todos(n).map((x) => x.tag);
const texto = (n: Nodo): string => (n.tag === '#text' || n.children.length === 0 ? n.textContent : n.children.map(texto).join(''));
const buscar = (n: Nodo, tag: string) => todos(n).filter((x) => x.tag === tag);

test('texto sin markdown sale igual', () => {
  const r = md('Hola, ¿cómo estás? Todo bien: 2 * 3 = 6.');
  assert.deepEqual(r.children.map((c) => c.tag), ['p']);
  assert.equal(texto(r), 'Hola, ¿cómo estás? Todo bien: 2 * 3 = 6.');
});

test('párrafos y saltos de línea', () => {
  const r = md('uno\ndos\n\ntres');
  assert.deepEqual(r.children.map((c) => c.tag), ['p', 'p']);
  assert.ok(buscar(r, 'br').length === 1);
});

test('títulos # a ###', () => {
  const r = md('# A\n## B\n### C\n#### D');
  assert.deepEqual(r.children.map((c) => c.tag), ['h1', 'h2', 'h3', 'p']);
  assert.equal(texto(r.children[0]!), 'A');
  assert.equal(texto(r.children[3]!), '#### D');
});

test('negrita, cursiva y código en línea', () => {
  const r = md('a **fuerte** b *suave* c `x*y`');
  assert.equal(buscar(r, 'strong')[0]!.children[0]!.textContent, 'fuerte');
  assert.equal(buscar(r, 'em')[0]!.children[0]!.textContent, 'suave');
  assert.equal(buscar(r, 'code')[0]!.textContent, 'x*y');
  assert.equal(texto(r), 'a fuerte b suave c x*y');
});

test('listas con guion, asterisco y numeradas', () => {
  const r = md('- a\n* b\n\n1. uno\n2) dos con **n**');
  assert.deepEqual(r.children.map((c) => c.tag), ['ul', 'ol']);
  assert.equal(r.children[0]!.children.length, 2);
  assert.equal(r.children[1]!.children.length, 2);
  assert.equal(buscar(r.children[1]!, 'strong').length, 1);
});

test('bloque ``` va en pre/code sin interpretar el contenido', () => {
  const r = md('```js\nconst a = **b**;\n<b>x</b>\n```\nfin');
  const code = buscar(r, 'code')[0]!;
  assert.equal(code.textContent, 'const a = **b**;\n<b>x</b>');
  assert.equal(buscar(r, 'strong').length, 0);
  assert.deepEqual(r.children.map((c) => c.tag), ['pre', 'p']);
});

test('bloque sin cerrar no lanza', () => {
  assert.equal(buscar(md('```\nabc'), 'code')[0]!.textContent, 'abc');
});

test('tabla con fila separadora', () => {
  const r = md('| Nombre | Valor |\n|---|:-:|\n| a | **1** |\n| b |');
  assert.equal(buscar(r, 'table').length, 1);
  assert.deepEqual(buscar(r, 'th').map(texto), ['Nombre', 'Valor']);
  const filas = buscar(r, 'tbody')[0]!.children;
  assert.equal(filas.length, 2);
  assert.equal(filas[0]!.children.length, 2);
  assert.equal(filas[1]!.children.length, 2);
  assert.equal(buscar(filas[0]!, 'strong').length, 1);
});

test('una barra suelta sin separador no es tabla', () => {
  const r = md('a | b\nc | d');
  assert.equal(buscar(r, 'table').length, 0);
  assert.equal(texto(r), 'a | bc | d');
});

test('enlaces https/http se crean con target y rel seguros', () => {
  for (const url of ['https://ejemplo.com/a?b=1', 'http://ejemplo.com']) {
    const a = buscar(md(`ver [aquí](${url}) ya`), 'a')[0]!;
    assert.equal(a.href, url);
    assert.equal(a.target, '_blank');
    assert.equal(a.rel, 'noopener noreferrer');
    assert.equal(a.textContent, 'aquí');
  }
});

test('esquemas peligrosos quedan como texto', () => {
  for (const url of ['javascript:alert(1)', 'JaVaScRiPt:alert(1)', 'data:text/html,<b>x</b>', 'vbscript:x', '//evil.com', 'ftp://x.com', 'file:///etc/passwd']) {
    const r = md(`[x](${url})`);
    assert.equal(buscar(r, 'a').length, 0, url);
    assert.equal(texto(r), `[x](${url})`, url);
  }
  assert.equal(urlSegura('javascript:alert(1)'), false);
  assert.equal(urlSegura('https://a.com'), true);
});

test('inyección HTML queda como texto, sin script ni img', () => {
  const casos = ['<script>alert(1)</script>', '<img src=x onerror=alert(1)>', '**<img src=x onerror=alert(1)>**', '- <script>x</script>', '| <img src=x> |\n|---|\n| <script> |', '# <script>a</script>'];
  for (const c of casos) {
    const r = md(c);
    const t = tags(r);
    assert.ok(!t.includes('script') && !t.includes('img'), c);
    assert.ok(todos(r).every((n) => !n.href.toLowerCase().startsWith('javascript:')), c);
  }
  assert.equal(texto(md('<script>alert(1)</script>')), '<script>alert(1)</script>');
  assert.equal(texto(md('<img src=x onerror=alert(1)>')), '<img src=x onerror=alert(1)>');
});

test('markdown.ts no usa APIs de HTML crudo', () => {
  const src = readFileSync(fileURLToPath(new URL('../src/markdown.ts', import.meta.url)), 'utf8')
    .split('\n').filter((l) => !/^\s*(\*|\/\*|\/\/)/.test(l)).join('\n');
  for (const prohibido of ['innerHTML', 'outerHTML', 'insertAdjacentHTML', 'DOMParser', 'createContextualFragment', 'document.write']) {
    assert.ok(!src.includes(prohibido), prohibido);
  }
});

test('chat.ts: usuario con textContent, markdown solo para jarvis, streaming en plano', () => {
  const src = readFileSync(fileURLToPath(new URL('../src/chat.ts', import.meta.url)), 'utf8');
  assert.ok(!/innerHTML|insertAdjacentHTML|outerHTML/.test(src.replace(/\/\*[\s\S]*?\*\//g, '')));
  assert.match(src, /burbuja\.textContent = texto;/); // alta de toda burbuja en plano
  assert.match(src, /if \(rol === 'jarvis'\) renderizar\(/); // el usuario nunca pasa por renderizar
  assert.match(src, /enCurso\.textContent \+= texto;/); // streaming en plano
  assert.equal((src.match(/renderMarkdown\(/g) ?? []).length, 1);
  assert.ok(!/renderizar\([^)]*usuario/.test(src));
});
