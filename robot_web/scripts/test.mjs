// Compila test/*.test.ts con esbuild (este Node no trae TypeScript) y los corre con node --test.
import { build } from 'esbuild';
import { spawnSync } from 'node:child_process';
import { readdirSync, rmSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const raiz = join(dirname(fileURLToPath(import.meta.url)), '..');
const salida = join(raiz, '.test-build');
rmSync(salida, { recursive: true, force: true });
const pruebas = readdirSync(join(raiz, 'test')).filter((f) => f.endsWith('.test.ts')).map((f) => join(raiz, 'test', f));
await build({ entryPoints: pruebas, bundle: true, platform: 'node', format: 'esm', outdir: salida, outExtension: { '.js': '.mjs' }, logLevel: 'warning' });
const r = spawnSync(process.execPath, ['--test', ...readdirSync(salida).map((f) => join(salida, f))], { stdio: 'inherit' });
rmSync(salida, { recursive: true, force: true });
process.exit(r.status ?? 1);
