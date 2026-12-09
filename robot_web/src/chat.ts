/**
 * Chat de la tablet: lista de mensajes, caja de texto, micrófono y cerrar.
 * Todo el texto entra con `textContent` (nunca HTML): lo que diga el modelo no se ejecuta.
 * Las burbujas de Jarvis se pintan con markdown (renderMarkdown, solo createElement) al cerrar el mensaje.
 */
import type { Acciones, EstadoMicrofono, Rol } from './puente.ts';
import { renderMarkdown } from './markdown.ts';
import { renderTarjeta, type Cerebro, type Tarjeta } from './tarjetas.ts';

/** Mensajes que se conservan en pantalla (el historial completo vive en Jarvis). */
export const MAX_MENSAJES = 60;

const ETIQUETA_MIC: Record<EstadoMicrofono, string> = {
  inactive: 'Hablar',
  listening: 'Escuchando… (clic para terminar)',
  transcribing: 'Entendiendo…',
  denied: 'Micrófono no disponible',
};

export interface Chat {
  mostrar(abierto: boolean): void;
  /** El panel HTML que la escena pega sobre la pantalla de la tablet. */
  readonly panel: HTMLElement;
  enfocar(): void;
  mensaje(rol: Rol, texto: string): void;
  token(texto: string): void;
  fin(texto: string): void;
  microfono(estado: EstadoMicrofono): void;
  /** Tarjeta ya validada: se dibuja con createElement/textContent. */
  tarjeta(t: Tarjeta): void;
  /** Línea de estado bajo la cabecera: lo que Jarvis ejecuta ahora (`null`: nada). */
  trabajo(etiqueta: string | null): void;
  /** Indicador ☁: la respuesta vino de la nube (`nube`) o del modelo local (`local`). */
  cerebro(c: Cerebro): void;
}

function requerido<T extends HTMLElement>(id: string): T {
  const el = document.getElementById(id);
  if (!el) throw new Error(`Falta #${id} en index.html`);
  return el as T;
}

export function crearChat(acciones: () => Acciones): Chat {
  const panel = requerido<HTMLElement>('chat');
  const lista = requerido<HTMLElement>('mensajes');
  const formulario = requerido<HTMLFormElement>('formulario');
  const entrada = requerido<HTMLInputElement>('entrada');
  const mic = requerido<HTMLButtonElement>('mic');
  const cerrar = requerido<HTMLButtonElement>('cerrar');
  const nube = document.getElementById('nube');
  const lineaTrabajo = document.getElementById('trabajo');
  let enCurso: HTMLElement | null = null;

  const anadir = (rol: Rol, texto: string): HTMLElement => {
    const burbuja = document.createElement('p');
    burbuja.className = `msg ${rol}`;
    burbuja.textContent = texto;
    lista.append(burbuja);
    while (lista.childElementCount > MAX_MENSAJES) lista.firstElementChild?.remove();
    lista.scrollTop = lista.scrollHeight;
    return burbuja;
  };

  /** Burbuja de Jarvis ya completa: sustituye el texto plano por el render markdown. */
  const renderizar = (burbuja: HTMLElement, texto: string): void => {
    burbuja.classList.add('md-burbuja');
    burbuja.replaceChildren(renderMarkdown(document, texto));
  };

  formulario.addEventListener('submit', (ev) => {
    ev.preventDefault();
    const texto = entrada.value.trim();
    if (!texto) return;
    acciones().enviar(texto);
    entrada.value = '';
  });
  mic.addEventListener('click', () => acciones().alternarMicrofono());
  cerrar.addEventListener('click', () => acciones().cerrarChat());
  document.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape' && !panel.hidden) acciones().cerrarChat();
  });

  return {
    panel,
    enfocar: () => entrada.focus({ preventScroll: true }),
    mostrar(abierto) {
      panel.hidden = !abierto;
      document.body.classList.toggle('con-chat', abierto);
    },
    mensaje(rol, texto) {
      if (rol === 'usuario') enCurso = null;
      const burbuja = anadir(rol, texto);
      if (rol === 'jarvis') renderizar(burbuja, texto);
    },
    token(texto) {
      if (!enCurso) enCurso = anadir('jarvis', '');
      enCurso.textContent += texto;
      lista.scrollTop = lista.scrollHeight;
    },
    fin(texto) {
      // Las herramientas responden sin streaming: si no hubo tokens, el texto llega aquí entero.
      if (enCurso) {
        renderizar(enCurso, texto || enCurso.textContent || '');
      } else if (texto) {
        renderizar(anadir('jarvis', texto), texto);
      }
      enCurso = null;
    },
    tarjeta(t) {
      lista.append(renderTarjeta(document, t));
      while (lista.childElementCount > MAX_MENSAJES) lista.firstElementChild?.remove();
      lista.scrollTop = lista.scrollHeight;
    },
    trabajo(etiqueta) {
      if (!lineaTrabajo) return;
      lineaTrabajo.textContent = etiqueta ? `⚙ ${etiqueta}…` : '';
      lineaTrabajo.hidden = !etiqueta;
    },
    cerebro(c) {
      if (nube) nube.hidden = c !== 'nube';
    },
    microfono(estado) {
      mic.classList.toggle('activo', estado === 'listening');
      mic.disabled = estado === 'denied' || estado === 'transcribing';
      mic.title = ETIQUETA_MIC[estado];
      mic.setAttribute('aria-label', ETIQUETA_MIC[estado]);
    },
  };
}
