/**
 * Coloca el chat DENTRO de la pantalla de la tablet: el panel HTML mide un tamaño lógico fijo
 * (el texto no se reflowea ni se emborrona) y se deforma con `matrix3d` hasta el cuadrilátero
 * que dibuja la pantalla en el lienzo. Si la pantalla no está a la vista, el chat se esconde.
 */
import { ASPECTO_PANTALLA, estaDeFrente, homografiaMatrix3d, type Cuadrilatero } from './lib/robot/tabletScreen';

/** Tamaño lógico del panel (px CSS) con el aspecto real de la pantalla. */
export const CHAT_ANCHO = 360;
export const CHAT_ALTO = Math.round(CHAT_ANCHO / ASPECTO_PANTALLA);

/** Bases del rig con la tablet ya en la mano (Tablet_Sacar aún la está sacando). */
const BASES_TABLET_EN_MANO: ReadonlySet<string> = new Set(['Tablet_Sostener', 'Tablet_Presentar', 'Tablet_Conversar']);

export function tabletEnMano(base: string | null): boolean {
  return base !== null && BASES_TABLET_EN_MANO.has(base);
}

/** `matrix3d(...)` del panel, o `null` si hay que esconderlo (de canto, de espaldas, degenerada). */
export function transformChat(quad: Cuadrilatero | null): string | null {
  if (!quad || !estaDeFrente(quad)) return null;
  return homografiaMatrix3d(CHAT_ANCHO, CHAT_ALTO, quad);
}

export interface PanelChat {
  style: { transform: string; opacity: string; pointerEvents: string };
}

/**
 * Aplica (o esconde) el chat. Solo se enseña con el chat abierto, la tablet en la mano, la
 * cámara ya acercada (`zoomListo`) y la pantalla de frente. Devuelve si quedó visible.
 */
export function anclarChat(
  panel: PanelChat,
  quad: Cuadrilatero | null,
  condiciones: { chatAbierto: boolean; base: string | null; zoomListo: boolean },
): boolean {
  const m = condiciones.chatAbierto && condiciones.zoomListo && tabletEnMano(condiciones.base)
    ? transformChat(quad)
    : null;
  if (m === null) {
    // Transparente e intocable (no `visibility`/`display`: así la caja de texto conserva el foco).
    panel.style.opacity = '0';
    panel.style.pointerEvents = 'none';
    return false;
  }
  panel.style.transform = m;
  panel.style.opacity = '1';
  panel.style.pointerEvents = 'auto';
  return true;
}
