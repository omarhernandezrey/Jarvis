import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { enlazar } from '../src/puente.ts';
import { MAX_TARJETA, parseTarjeta, renderTarjeta, TIPOS_TARJETA, esCerebro, type Fabrica, type Tarjeta } from '../src/tarjetas.ts';

// Los mismos casos los usa test/test_robot_tarjetas.py: el esquema de Python y el de TS no pueden divergir.
const casos = JSON.parse(readFileSync(fileURLToPath(new URL('../test/tarjetas_casos.json', import.meta.url)), 'utf8')) as {
  validas: Record<string, unknown>;
  invalidas: Record<string, unknown>;
};

class Falso {
  children: Falso[] = [];
  className = '';
  textContent = '';
  width = 0;
  height = 0;
  src = '';
  alt = '';
  llamadas: string[] = [];
  constructor(public tag: string) {}
  append(...nodos: Falso[]) {
    this.children.push(...nodos);
  }
  set innerHTML(_: string) {
    throw new Error('innerHTML prohibido');
  }
  getContext() {
    const llamadas = this.llamadas;
    return new Proxy({}, {
      get: (_o, k: string) => (k === 'measureText' ? () => ({ width: 1 }) : (...a: unknown[]) => llamadas.push(`${k}(${a.join(',')})`)),
      set: () => true,
    });
  }
}
const doc = { createElement: (tag: string) => new Falso(tag) } as unknown as Fabrica;
const pintar = (t: Tarjeta) => renderTarjeta(doc, t) as unknown as Falso;
const textos = (n: Falso): string[] => [n.textContent, ...n.children.flatMap(textos)].filter(Boolean);

test('las tarjetas válidas pasan (como objeto y como JSON)', () => {
  for (const [nombre, c] of Object.entries(casos.validas)) {
    assert.ok(parseTarjeta(c), `objeto ${nombre}`);
    assert.ok(parseTarjeta(JSON.stringify(c)), `JSON ${nombre}`);
  }
});

test('el esquema rechaza tipos, campos desconocidos y topes', () => {
  for (const [nombre, c] of Object.entries(casos.invalidas)) {
    assert.equal(parseTarjeta(c), null, nombre);
    assert.equal(parseTarjeta(JSON.stringify(c)), null, `JSON ${nombre}`);
  }
});

test('JSON malo, vacío o de otro tipo se descarta sin lanzar', () => {
  for (const x of ['', '{', 'null', '[]', '"clima"', '{"tipo":"clima"', 'NaN', '{"tipo":"clima","temperatura":NaN}', 42, null, undefined, true, []]) {
    assert.equal(parseTarjeta(x), null, String(x));
  }
});

test('mismo tope de tamaño que Python', () => {
  assert.equal(MAX_TARJETA, 200_000);
  assert.equal(parseTarjeta(' '.repeat(MAX_TARJETA + 1)), null);
  const enorme = { tipo: 'codigo', texto: 'x'.repeat(MAX_TARJETA) };
  assert.equal(parseTarjeta(enorme), null);
});

test('hay un caso válido por cada tipo', () => {
  const vistos = new Set(Object.values(casos.validas).map((c) => (c as { tipo: string }).tipo));
  for (const t of TIPOS_TARJETA) assert.ok(vistos.has(t), t);
});

test('cada tipo se dibuja con createElement y textContent', () => {
  for (const [nombre, c] of Object.entries(casos.validas)) {
    const raiz = pintar(parseTarjeta(c)!);
    assert.ok(raiz.className.startsWith('tarjeta '), nombre);
    assert.ok(raiz.children.length > 0, nombre);
  }
});

test('contenido de cada tarjeta', () => {
  const v = (n: string) => parseTarjeta(casos.validas[n])!;
  assert.deepEqual(textos(pintar(v('clima'))), ['☀️', 'Cali', 'cielo despejado', 'máx 31°', '29°']);
  assert.ok(textos(pintar(v('agenda'))).includes('Reunión'));
  assert.ok(textos(pintar(v('correos'))).includes('Factura'));
  assert.ok(textos(pintar(v('codigo'))).includes('def f():\n    return 1\n'));
  assert.ok(textos(pintar(v('plan'))).includes('☑ 09:00'));
  assert.ok(textos(pintar(v('plan'))).includes('☐'));
  const mem = textos(pintar(v('memoria')));
  assert.ok(mem.includes('Memoria · Omar') && mem.includes('Cumple el 3 de mayo') && mem.includes('Fase 8'));
  assert.equal(textos(pintar(v('memoria_vacia')))[0], 'Memoria');
  const img = pintar(v('imagen')).children[0];
  assert.equal(img.tag, 'img');
  assert.ok(img.src.startsWith('data:image/png;base64,'));
});

test('el gráfico dibuja en canvas barras y líneas', () => {
  for (const [n, traza] of [['grafico_barras', 'fillRect'], ['grafico_lineas', 'arc']] as const) {
    const lienzo = pintar(parseTarjeta(casos.validas[n])!).children.find((h) => h.tag === 'canvas')!;
    assert.ok(lienzo.llamadas.some((l) => l.startsWith(traza)), n);
    assert.ok(lienzo.llamadas.some((l) => l.startsWith('fillText')), `${n}: etiquetas`);
  }
});

test('el texto del modelo nunca se interpreta como HTML', () => {
  const malo = '<img src=x onerror=alert(1)><script>alert(1)</script>';
  const t = parseTarjeta({ tipo: 'agenda', eventos: [{ hora: '<b>9</b>', titulo: malo }] })!;
  const raiz = pintar(t); // innerHTML lanzaría
  assert.ok(textos(raiz).includes(malo));
  const todos = (n: Falso): Falso[] => [n, ...n.children.flatMap(todos)];
  assert.ok(todos(raiz).every((n) => ['div', 'span'].includes(n.tag)), 'solo contenedores de texto');
});

test('el puente enruta el rol tarjeta y descarta lo inválido', () => {
  const fns: Record<string, ((...a: unknown[]) => void)[]> = { mensaje: [], cerebro: [] };
  const senal = (k: string) => ({ connect: (f: (...a: unknown[]) => void) => fns[k].push(f) });
  const nada = { connect: () => {} };
  const robot = { estado: nada, nivel: nada, cursor: nada, sinCursor: nada, mensaje: senal('mensaje'), cerebro: senal('cerebro') };
  const visto: unknown[] = [];
  enlazar(robot as never, {
    alEstado() {}, alNivel() {}, alCursor() {}, alSinCursor() {}, alVuelo() {}, alChat() {}, alEncuadre() {},
    alMensaje: (r, t) => visto.push(['msg', r, t]),
    alToken() {}, alFinRespuesta() {}, alMicrofono() {}, alEmocion() {},
    alTarjeta: (t) => visto.push(['tarjeta', t.tipo]),
    alCerebro: (c) => visto.push(['cerebro', c]),
  });
  const emitir = (k: string, ...a: unknown[]) => fns[k].forEach((f) => f(...a));
  emitir('mensaje', 'tarjeta', JSON.stringify(casos.validas.clima));
  emitir('mensaje', 'tarjeta', JSON.stringify(casos.invalidas.campo_desconocido));
  emitir('mensaje', 'tarjeta', '{roto');
  emitir('mensaje', 'tarjeta', 7);
  emitir('mensaje', 'jarvis', 'hola');
  emitir('cerebro', 'nube');
  emitir('cerebro', 'local');
  emitir('cerebro', 'luna');
  emitir('cerebro', 3);
  assert.deepEqual(visto, [['tarjeta', 'clima'], ['msg', 'jarvis', 'hola'], ['cerebro', 'nube'], ['cerebro', 'local']]);
  assert.ok(esCerebro('nube') && !esCerebro('NUBE'));
});
