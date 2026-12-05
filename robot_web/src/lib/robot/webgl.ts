/**
 * ¿Tiene el navegador WebGL? Vive aparte de `RobotScene` para poder comprobarlo
 * sin descargar three.js (el acompañante decide con esto si carga el robot o el respaldo).
 * El contexto de prueba se libera enseguida: no ocupa uno de los pocos que permite el navegador.
 */
export function detectarWebGL(): boolean {
  try {
    const canvas = document.createElement('canvas');
    const gl = canvas.getContext('webgl2') ?? canvas.getContext('webgl');
    if (!gl) return false;
    gl.getExtension('WEBGL_lose_context')?.loseContext();
    return true;
  } catch {
    return false;
  }
}
