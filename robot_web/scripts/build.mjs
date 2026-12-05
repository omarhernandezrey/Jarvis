// Empaqueta la escena en app/ (lo que sirve la ventana Qt): robot.js, index.html,
// el decodificador Draco y el GLB. Sin CDN: todo queda local.
import { build } from 'esbuild';
import { copyFileSync, mkdirSync, rmSync, statSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const raiz = join(dirname(fileURLToPath(import.meta.url)), '..');
const app = join(raiz, 'app');
const GLB = process.env.ROBOT_GLB ?? join(raiz, 'modelo', 'robotcito_jarvis_v01.glb');

rmSync(app, { recursive: true, force: true });
mkdirSync(join(app, 'draco'), { recursive: true });
mkdirSync(join(app, 'modelo'), { recursive: true });

await build({
  entryPoints: [join(raiz, 'src', 'main.ts')],
  bundle: true,
  minify: true,
  format: 'esm',
  target: 'chrome120',
  outfile: join(app, 'robot.js'),
  legalComments: 'none',
  logLevel: 'warning',
});

copyFileSync(join(raiz, 'index.html'), join(app, 'index.html'));
const draco = join(raiz, 'node_modules', 'three', 'examples', 'jsm', 'libs', 'draco');
for (const f of ['draco_decoder.wasm', 'draco_wasm_wrapper.js']) copyFileSync(join(draco, f), join(app, 'draco', f));
copyFileSync(GLB, join(app, 'modelo', 'robotcito_jarvis_v01.glb'));

const kb = (f) => Math.round(statSync(join(app, f)).size / 1024);
console.log(`app/ listo: robot.js ${kb('robot.js')} kB, GLB ${kb('modelo/robotcito_jarvis_v01.glb')} kB`);
