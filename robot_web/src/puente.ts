/**
 * Puente con Python por QWebChannel. La ventana Qt registra el objeto `robot`:
 *  - Python -> escena: `estado`, `nivel`, `cursor`, `sinCursor`, `vuelo`, `miradaEscritorio` (hacia dónde queda el escritorio desde la ventana), `trabajo` (etiqueta de la herramienta en curso, texto), `boca` (apertura y redondez 0..1 del audio que suena), `chat`, `encuadre`, `mensaje`,
 *    `token`, `finRespuesta`, `microfono`, `emocion` (nombre del contrato, intensidad 0..1), `resultado` (desenlace de una herramienta: verificado, fallo o incierto), `cerebro`,
 *    `descanso` (minutos sin interacción antes de dormirse, decimales válidos; 0 = nunca).
 *  - Escena -> Python: `listo`, `clic`, `arrastrar`, `enviar`, `alternarMicrofono`, `cerrarChat`, `alejado`, `dormido` (el robot se durmió o despertó: Python deja quieto el paseo).
 * Todo lo que llega se valida: un valor raro se descarta, no rompe la escena.
 */
import { minutosValidos } from './descanso.ts';
import { esEmocionDeContrato } from './emocion.ts';
import { esEstadoJarvis, type EstadoJarvis } from './estados.ts';
import type { EmocionName } from './lib/robot/contract.ts';
import { esDesenlace, type Desenlace } from './resultado.ts';
import { esCerebro, parseTarjeta, type Cerebro, type Tarjeta } from './tarjetas.ts';

export type { EstadoJarvis };

export const ROLES = ['usuario', 'jarvis', 'error', 'aviso', 'tarjeta'] as const;
export type Rol = (typeof ROLES)[number];
export const ESTADOS_MICROFONO = ['inactive', 'listening', 'transcribing', 'denied'] as const;
export type EstadoMicrofono = (typeof ESTADOS_MICROFONO)[number];

export interface Manejadores {
  alEstado(e: EstadoJarvis): void;
  alNivel(n: number): void;
  alCursor(x: number, y: number): void;
  alSinCursor(): void;
  alVuelo(vx: number, vy: number): void;
  /** Hacia dónde está el escritorio desde la ventana (-1..1; y + = abajo), calculado por Python: la mirada de OBSERVING. */
  alMiradaEscritorio?(x: number, y: number): void;
  /** Forma de la boca (apertura, redondez), ya acotada a 0..1: sincronía labial. */
  alBoca?(apertura: number, redondez: number): void;
  /** Etiqueta legible de la herramienta que Jarvis ejecuta (estado `working`), ya saneada. */
  alTrabajo?(etiqueta: string): void;
  alChat(abierto: boolean): void;
  /** Tamaño de la ventana pequeña y desplazamiento de su centro, antes de cambiar el tamaño. */
  alEncuadre(peq: { ancho: number; alto: number; dx: number; dy: number }): void;
  alMensaje(rol: Rol, texto: string): void;
  alToken(texto: string): void;
  alFinRespuesta(texto: string): void;
  alMicrofono(estado: EstadoMicrofono): void;
  /** Emoción del contrato e intensidad 0..1, ya validadas. */
  alEmocion(nombre: EmocionName, intensidad: number): void;
  /** Desenlace de una herramienta (`verificado` | `fallo` | `incierto`), ya validado. */
  alResultado?(d: Desenlace): void;
  /** Rol `tarjeta` ya validado con el esquema estricto (la escena lo vuelve a comprobar). */
  alTarjeta?(t: Tarjeta): void;
  /** De dónde vino la respuesta: indicador ☁ de la tablet. */
  alCerebro?(c: Cerebro): void;
  /** Ritual de arranque: fundido de luces, propulsores y saludo. */
  alRitual?(): void;
  /** Minutos de inactividad antes de dormirse (0 = nunca), ya validados: finitos y no negativos. */
  alDescanso?(minutos: number): void;
}

/** Lo que la escena puede pedirle a Python. Fuera de Qt son no-ops. */
export interface Acciones {
  clic(): void;
  arrastrar(): void;
  enviar(texto: string): void;
  alternarMicrofono(): void;
  cerrarChat(): void;
  /** La cámara ya se alejó al encuadre normal: Python puede encoger la ventana. */
  alejado(): void;
  /** Rectángulo (px de la ventana) del robot con la tablet grande; ancho 0 = sin zona. */
  zona(x: number, y: number, ancho: number, alto: number): void;
  /** El robot se durmió (`true`) o despertó (`false`) por inactividad. */
  dormido(valor: boolean): void;
}

interface Senal<A extends unknown[]> {
  connect(fn: (...args: A) => void): void;
}
interface ObjetoRobot {
  estado: Senal<[unknown]>;
  nivel: Senal<[unknown]>;
  cursor: Senal<[unknown, unknown]>;
  sinCursor: Senal<[]>;
  vuelo?: Senal<[unknown, unknown]>;
  miradaEscritorio?: Senal<[unknown, unknown]>;
  boca?: Senal<[unknown, unknown]>;
  trabajo?: Senal<[unknown]>;
  chat?: Senal<[unknown]>;
  encuadre?: Senal<[unknown, unknown, unknown, unknown]>;
  mensaje?: Senal<[unknown, unknown]>;
  token?: Senal<[unknown]>;
  finRespuesta?: Senal<[unknown]>;
  microfono?: Senal<[unknown]>;
  emocion?: Senal<[unknown, unknown]>;
  resultado?: Senal<[unknown]>;
  cerebro?: Senal<[unknown]>;
  ritual?: Senal<[]>;
  descanso?: Senal<[unknown]>;
  listo?: () => void;
  clic?: () => void;
  arrastrar?: () => void;
  enviar?: (texto: string) => void;
  alternarMicrofono?: () => void;
  cerrarChat?: () => void;
  alejado?: () => void;
  zona?: (x: number, y: number, ancho: number, alto: number) => void;
  dormido?: (valor: boolean) => void;
}
declare global {
  interface Window {
    QWebChannel?: new (transporte: unknown, alListo: (canal: { objects: Record<string, unknown> }) => void) => unknown;
    qt?: { webChannelTransport: unknown };
  }
}

/** Tope de lo que se escribe en la tablet (Python vuelve a validarlo). */
export const MAX_TEXTO = 4000;
/** Tope de la etiqueta de trabajo (Python ya la recorta; aquí se vuelve a comprobar). */
export const MAX_TRABAJO = 60;

const finito = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v);
const acotar = (v: number, min: number, max: number) => Math.min(Math.max(v, min), max);
const esRol = (v: unknown): v is Rol => typeof v === 'string' && (ROLES as readonly string[]).includes(v);
const esMicrofono = (v: unknown): v is EstadoMicrofono =>
  typeof v === 'string' && (ESTADOS_MICROFONO as readonly string[]).includes(v);

export const ACCIONES_VACIAS: Acciones = {
  clic: () => {},
  arrastrar: () => {},
  enviar: () => {},
  alternarMicrofono: () => {},
  cerrarChat: () => {},
  alejado: () => {},
  zona: () => {},
  dormido: () => {},
};

/** Conecta los manejadores a las señales del objeto `robot` y devuelve las acciones. Exportada para los tests. */
export function enlazar(robot: ObjetoRobot, m: Manejadores): Acciones {
  robot.estado.connect((e) => {
    if (esEstadoJarvis(e)) m.alEstado(e);
  });
  robot.nivel.connect((n) => {
    if (finito(n)) m.alNivel(acotar(n, 0, 1));
  });
  robot.cursor.connect((x, y) => {
    if (finito(x) && finito(y)) m.alCursor(acotar(x, -1, 1), acotar(y, -1, 1));
  });
  robot.sinCursor.connect(() => m.alSinCursor());
  robot.vuelo?.connect((x, y) => {
    if (finito(x) && finito(y)) m.alVuelo(acotar(x, -1, 1), acotar(y, -1, 1));
  });
  robot.miradaEscritorio?.connect((x, y) => {
    if (finito(x) && finito(y)) m.alMiradaEscritorio?.(acotar(x, -1, 1), acotar(y, -1, 1));
  });
  robot.boca?.connect((a, r) => {
    if (finito(a) && finito(r)) m.alBoca?.(acotar(a, 0, 1), acotar(r, 0, 1));
  });
  robot.trabajo?.connect((t) => {
    if (typeof t !== 'string') return;
    // Sin caracteres de control; vacío tras limpiar = se descarta.
    const limpio = t.replace(/[\p{Cc}\p{Cf}]/gu, ' ').replace(/\s+/g, ' ').trim().slice(0, MAX_TRABAJO);
    if (limpio) m.alTrabajo?.(limpio);
  });
  robot.chat?.connect((a) => {
    if (typeof a === 'boolean') m.alChat(a);
  });
  robot.encuadre?.connect((ancho, alto, dx, dy) => {
    // Tamaños de ventana razonables (1..4096 px) y desplazamiento acotado: lo demás se descarta.
    if (finito(ancho) && finito(alto) && finito(dx) && finito(dy) && ancho >= 1 && alto >= 1 && ancho <= 4096 && alto <= 4096) {
      m.alEncuadre({ ancho, alto, dx: acotar(dx, -4096, 4096), dy: acotar(dy, -4096, 4096) });
    }
  });
  robot.mensaje?.connect((rol, texto) => {
    if (!esRol(rol) || typeof texto !== 'string' || !texto) return;
    if (rol === 'tarjeta') {
      const t = parseTarjeta(texto); // JSON malo, campo desconocido o tope superado: se descarta
      if (t) m.alTarjeta?.(t);
      return;
    }
    m.alMensaje(rol, texto);
  });
  robot.resultado?.connect((d) => {
    if (esDesenlace(d)) m.alResultado?.(d);   // `hecho` y lo desconocido se descartan
  });
  robot.cerebro?.connect((c) => {
    if (esCerebro(c)) m.alCerebro?.(c);
  });
  robot.ritual?.connect(() => m.alRitual?.());
  robot.descanso?.connect((min) => {
    const v = minutosValidos(min); // negativo, NaN o no numérico: se descarta (la escena conserva el valor que tenía)
    if (v !== null) m.alDescanso?.(v);
  });
  robot.token?.connect((t) => {
    if (typeof t === 'string' && t) m.alToken(t);
  });
  robot.finRespuesta?.connect((t) => {
    if (typeof t === 'string') m.alFinRespuesta(t);
  });
  robot.microfono?.connect((e) => {
    if (esMicrofono(e)) m.alMicrofono(e);
  });
  robot.emocion?.connect((nombre, intensidad) => {
    // Se rechaza (no se corrige): nombre fuera del contrato o intensidad fuera de 0..1.
    if (esEmocionDeContrato(nombre) && finito(intensidad) && intensidad >= 0 && intensidad <= 1) {
      m.alEmocion(nombre, intensidad);
    }
  });
  robot.listo?.();
  return {
    clic: () => robot.clic?.(),
    arrastrar: () => robot.arrastrar?.(),
    enviar: (texto) => {
      const limpio = texto.trim().slice(0, MAX_TEXTO);
      if (limpio) robot.enviar?.(limpio);
    },
    alternarMicrofono: () => robot.alternarMicrofono?.(),
    cerrarChat: () => robot.cerrarChat?.(),
    alejado: () => robot.alejado?.(),
    zona: (x, y, ancho, alto) => robot.zona?.(x, y, ancho, alto),
    dormido: (valor) => robot.dormido?.(valor),
  };
}

/**
 * Fuera de Qt (abrir index.html en un navegador) la escena funciona sola, sin puente.
 * `alEnlazar` recibe las acciones cuando el canal está listo.
 */
export function conectarPuente(m: Manejadores, alEnlazar: (a: Acciones) => void = () => {}): boolean {
  if (!window.QWebChannel || !window.qt) {
    console.info('[robot] Sin QWebChannel: modo demostración');
    return false;
  }
  new window.QWebChannel(window.qt.webChannelTransport, (canal) => {
    const robot = canal.objects.robot as ObjetoRobot | undefined;
    if (robot) alEnlazar(enlazar(robot, m));
    else console.error('[robot] El canal no expone el objeto `robot`');
  });
  return true;
}
