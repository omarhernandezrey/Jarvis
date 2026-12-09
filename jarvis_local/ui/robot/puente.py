"""El objeto `robot` que la escena three.js escucha por QWebChannel.

Python -> escena: `estado(str)`, `nivel(float)`, `cursor(float, float)`, `sinCursor()`,
`vuelo(float, float)` (velocidad del paseo, -1..1), `trabajo(str)` (etiqueta de la herramienta en curso; el estado `working` la acompaña), `boca(float, float)` (apertura y redondez, 0..1), `chat(bool)` (tablet abierta o no),
`encuadre(int ancho, int alto, int dx, int dy)` (ventana pequeña y desplazamiento de su centro
respecto a la grande, ANTES de cambiar el tamaño: la escena compensa la cámara),
`mensaje(str rol, str texto)` (rol `tarjeta`: JSON validado), `cerebro(str)`, `token(str)`,
`finRespuesta(str)`, `microfono(str)`,
`resultado(str)` (desenlace de una herramienta: `verificado`, `fallo` o `incierto`; el cuerpo
reacciona un instante),
`emocion(str nombre, float intensidad)` (nombre del contrato del robot e intensidad 0..1: la
escena hace el gesto y pone la cara).
Escena -> Python: `listo()`, `clic()`, `arrastrar()`, `enviar(str)`, `alternarMicrofono()`,
`cerrarChat()`, `zona(x, y, ancho, alto)`, `alejado()` (la cámara ya volvió al encuadre normal: se puede encoger la
ventana). Lo que llega de la escena se valida aquí: es código web, no se confía en él.
"""
from __future__ import annotations

import json
import math
import time
from collections.abc import Callable

from PySide6.QtCore import QObject, Signal, Slot

from jarvis_local.avisos import emociones_validas
from jarvis_local.ui.robot.tarjeta_validar import validar_cerebro, validar_tarjeta

ESTADOS = ("idle", "listening", "transcribing", "thinking", "working", "observing", "speaking")
# Tope de la etiqueta de la herramienta en curso (lo que la tablet muestra).
MAX_TRABAJO = 60
DESCANSO_DEFECTO_MIN = 5.0   # minutos sin interacción antes de que el robot se duerma
DESCANSO_MAX_MIN = 1440.0    # tope: un día (0 = nunca se duerme)
ROLES = ("usuario", "jarvis", "error", "aviso", "tarjeta")
# Tope de un mensaje escrito en la tablet (el chat no necesita más; evita volcados enormes).
MAX_TEXTO = 4000
# La cámara solo guía la mirada si el cursor lleva quieto este tiempo.
CURSOR_QUIETO_S = 2.0
# Desenlaces que la escena sabe expresar (`hecho`, una lectura lograda, no se celebra).
RESULTADOS = ("verificado", "fallo", "incierto")
# Emociones que la escena sabe expresar: las de robot_web/src/lib/robot/contrato.json.
EMOCIONES = emociones_validas()


def normalizar_cursor(cursor: tuple[float, float], centro: tuple[float, float],
                      pantalla: tuple[float, float, float, float]) -> tuple[float, float]:
    """Cursor global -> (-1..1, -1..1) respecto al robot, como `normalizarCursor` del
    portafolio: el radio es la distancia del robot al borde más lejano de la pantalla.
    y crece hacia abajo. `pantalla` = (x, y, ancho, alto)."""
    px, py, ancho, alto = pantalla
    cx, cy = centro[0] - px, centro[1] - py
    radio_x = max(cx, ancho - cx, 1.0)
    radio_y = max(cy, alto - cy, 1.0)
    x = (cursor[0] - centro[0]) / radio_x
    y = (cursor[1] - centro[1]) / radio_y
    return max(-1.0, min(1.0, x)), max(-1.0, min(1.0, y))


# Qué tan de lado mira el robot al escritorio (0..1 sobre el vector unitario): casi de perfil, no al borde.
ALCANCE_MIRADA_ESCRITORIO = 0.95
# Más cerca que esto (px) del centro de la pantalla no hay «hacia dónde»: mirada de frente.
UMBRAL_MIRADA_ESCRITORIO = 8.0


def direccion_al_escritorio(centro_robot: tuple[float, float],
                            pantalla: tuple[float, float, float, float]) -> tuple[float, float]:
    """Hacia dónde mira el robot cuando observa la pantalla: dirección (-1..1, y crece hacia
    abajo) desde el centro de su ventana al centro de la zona útil donde está. `pantalla` =
    (x, y, ancho, alto) de `QScreen.availableGeometry`. Es la dirección real en píxeles
    (unitaria x `ALCANCE_MIRADA_ESCRITORIO`): con la ventana en la esquina inferior derecha sale
    ~(-0.85, -0.42), lo que antes era una constante. Si el robot ya está en el centro, (0, 0)."""
    px, py, ancho, alto = pantalla
    dx = (px + ancho / 2) - centro_robot[0]
    dy = (py + alto / 2) - centro_robot[1]
    dist = math.hypot(dx, dy)
    if not math.isfinite(dist) or dist < UMBRAL_MIRADA_ESCRITORIO:
        return 0.0, 0.0
    k = ALCANCE_MIRADA_ESCRITORIO / dist
    return dx * k, dy * k


def validar_descanso_min(valor: object, defecto: float = DESCANSO_DEFECTO_MIN) -> float:
    """Minutos de inactividad antes de dormirse (`robot.descanso_min`). Admite decimales y 0 (= nunca).
    Lo que no sea un número finito y no negativo (texto, None, booleano, NaN, negativo) da `defecto`."""
    if isinstance(valor, bool) or not isinstance(valor, (int, float)):
        return defecto
    v = float(valor)
    if not math.isfinite(v) or v < 0:
        return defecto
    return min(v, DESCANSO_MAX_MIN)


class RobotBridge(QObject):
    estado = Signal(str)
    nivel = Signal(float)
    cursor = Signal(float, float)
    sinCursor = Signal()  # noqa: N815 (nombre que ve JS)
    vuelo = Signal(float, float)
    trabajo = Signal(str)                 # etiqueta legible de la herramienta en curso
    boca = Signal(float, float)           # (apertura, redondez) 0..1 del audio que suena
    chat = Signal(bool)
    encuadre = Signal(int, int, int, int)
    mensaje = Signal(str, str)
    token = Signal(str)
    finRespuesta = Signal(str)  # noqa: N815
    microfono = Signal(str)
    emocion = Signal(str, float)
    resultado = Signal(str)               # "verificado" | "fallo" | "incierto"
    cerebro = Signal(str)  # "nube" | "local": de dónde vino la última respuesta
    ritual = Signal()  # arranque: fundido de luces, propulsores y clip Saludo
    miradaEscritorio = Signal(float, float)  # noqa: N815  hacia dónde mira al observar la pantalla (-1..1)
    descanso = Signal(float)              # minutos sin interacción antes de dormirse (0 = nunca)
    conectado = Signal()
    # Peticiones de la escena, ya validadas, para el runtime y la ventana.
    clicPedido = Signal()  # noqa: N815
    arrastrePedido = Signal()  # noqa: N815
    textoEnviado = Signal(str)  # noqa: N815
    microfonoPedido = Signal()  # noqa: N815
    cierrePedido = Signal()  # noqa: N815
    alejadoListo = Signal()  # noqa: N815
    dormidoCambio = Signal(bool)  # noqa: N815  el robot se durmió (True) o despertó (False)
    zonaRobot = Signal(int, int, int, int)  # noqa: N815  x, y, ancho, alto (0 = sin zona)

    def __init__(self, parent: QObject | None = None, *,
                 reloj: Callable[[], float] = time.monotonic) -> None:
        super().__init__(parent)
        self._reloj = reloj
        self._cursor_movido = float("-inf")
        self._estado = "idle"
        self._listo = False
        self._vuelo = (0.0, 0.0)
        self._descanso_min = DESCANSO_DEFECTO_MIN
        self._dormido = False
        self._mirada_escritorio: tuple[float, float] | None = None

    @property
    def estado_actual(self) -> str:
        return self._estado

    @property
    def escena_lista(self) -> bool:
        return self._listo

    @property
    def dormido_actual(self) -> bool:
        """El robot descansa por inactividad (lo avisa la escena): el paseo se queda quieto."""
        return self._dormido

    @property
    def descanso_min(self) -> float:
        return self._descanso_min

    def poner_descanso(self, minutos: object) -> float:
        """Minutos de inactividad antes de dormirse (config `robot.descanso_min`). Lo inválido da el
        valor por defecto. Se guarda y se reenvía a la escena cada vez que ésta conecta. Devuelve el aplicado."""
        self._descanso_min = validar_descanso_min(minutos)
        self.descanso.emit(self._descanso_min)
        return self._descanso_min

    def poner_estado(self, estado: str) -> None:
        """Estado de Jarvis (idle/listening/transcribing/thinking/working/observing/speaking). Lo desconocido se ignora."""
        if estado not in ESTADOS or estado == self._estado:
            return
        self._estado = estado
        self.estado.emit(estado)

    def poner_nivel(self, nivel: float) -> None:
        """Nivel de voz 0..1 (el reactor del pecho late con él)."""
        try:
            n = float(nivel)
        except (TypeError, ValueError):
            return
        if math.isfinite(n):
            self.nivel.emit(max(0.0, min(1.0, n)))

    def poner_trabajo(self, etiqueta: str) -> None:
        """Etiqueta de lo que Jarvis está haciendo: sin caracteres de control, ≤ 60."""
        if not isinstance(etiqueta, str):
            return
        limpia = " ".join("".join(c if c.isprintable() else " " for c in etiqueta).split())
        if limpia:
            self.trabajo.emit(limpia[:MAX_TRABAJO])

    def poner_boca(self, apertura: float, redondez: float) -> None:
        """Forma de la boca 0..1 (sincronía labial con el audio real)."""
        try:
            a, r = float(apertura), float(redondez)
        except (TypeError, ValueError):
            return
        if math.isfinite(a) and math.isfinite(r):
            self.boca.emit(max(0.0, min(1.0, a)), max(0.0, min(1.0, r)))

    @Slot()
    def listo(self) -> None:
        self._listo = True
        self._dormido = False  # escena recién cargada: despierta
        self.descanso.emit(self._descanso_min)
        if self._mirada_escritorio is not None:
            self.miradaEscritorio.emit(*self._mirada_escritorio)
        if self._estado != "idle":
            self.estado.emit(self._estado)
        self.conectado.emit()

    def poner_cursor(self, x: float, y: float) -> None:
        """El cursor se movió: la mirada lo sigue (y la cámara cede el mando)."""
        self._cursor_movido = self._reloj()
        self.cursor.emit(x, y)

    def poner_mirada_cara(self, x: float, y: float) -> bool:
        """Mirada hacia tu cara (cámara, -1..1) por el mismo canal del cursor, solo si el
        cursor lleva quieto `CURSOR_QUIETO_S`. Valores no finitos se rechazan."""
        try:
            fx, fy = float(x), float(y)
        except (TypeError, ValueError):
            return False
        if not (math.isfinite(fx) and math.isfinite(fy)):
            return False
        if self._reloj() - self._cursor_movido < CURSOR_QUIETO_S:
            return False
        self.cursor.emit(max(-1.0, min(1.0, fx)), max(-1.0, min(1.0, fy)))
        return True

    def poner_mirada_escritorio(self, x: float, y: float) -> bool:
        """Hacia dónde debe mirar el robot al observar la pantalla (la ventana la calcula desde
        su posición real). Se guarda, se reenvía cuando la escena conecta y no se repite si no
        cambió. Valores no finitos o no numéricos se rechazan. Devuelve si se emitió."""
        if isinstance(x, bool) or isinstance(y, bool):
            return False
        try:
            fx, fy = float(x), float(y)
        except (TypeError, ValueError):
            return False
        if not (math.isfinite(fx) and math.isfinite(fy)):
            return False
        m = (round(max(-1.0, min(1.0, fx)), 3), round(max(-1.0, min(1.0, fy)), 3))
        if m == self._mirada_escritorio:
            return False
        self._mirada_escritorio = m
        self.miradaEscritorio.emit(*m)
        return True

    def poner_vuelo(self, vx: float, vy: float) -> None:
        """Velocidad del paseo normalizada (-1..1); inclina al robot hacia donde vuela."""
        try:
            x, y = float(vx), float(vy)
        except (TypeError, ValueError):
            return
        if not (math.isfinite(x) and math.isfinite(y)):
            return
        v = (round(max(-1.0, min(1.0, x)), 3), round(max(-1.0, min(1.0, y)), 3))
        if v != self._vuelo:          # quieto no se reenvía 30 veces por segundo
            self._vuelo = v
            self.vuelo.emit(*v)

    def poner_emocion(self, nombre: str, intensidad: float = 1.0) -> bool:
        """Gesto y cara de una emoción del contrato. Se RECHAZA (no se corrige) un nombre
        fuera del contrato y una intensidad que no sea un número finito en 0..1 (un bool
        tampoco vale): un valor raro es un error de quien llama, no algo que adivinar.
        Devuelve si se emitió."""
        if not isinstance(nombre, str) or nombre not in EMOCIONES:
            return False
        if isinstance(intensidad, bool) or not isinstance(intensidad, (int, float)):
            return False
        valor = float(intensidad)
        if not math.isfinite(valor) or not 0.0 <= valor <= 1.0:
            return False
        self.emocion.emit(nombre, valor)
        return True

    def poner_resultado(self, desenlace: str) -> bool:
        """Desenlace de una herramienta para que el cuerpo lo comunique. Solo `verificado`,
        `fallo` o `incierto`; lo demás (incluido `hecho`) se rechaza. Devuelve si se emitió."""
        if not isinstance(desenlace, str) or desenlace not in RESULTADOS:
            return False
        self.resultado.emit(desenlace)
        return True

    def poner_mensaje(self, rol: str, texto: str) -> None:
        if rol == "tarjeta":
            self.poner_tarjeta(texto)
        elif rol in ROLES and isinstance(texto, str) and texto:
            self.mensaje.emit(rol, texto)

    def poner_tarjeta(self, tarjeta: object) -> bool:
        """Rol `tarjeta`: dict o JSON que cumple el esquema estricto de `tarjeta_validar`
        (la escena lo vuelve a validar). Lo inválido se descarta. Devuelve si se emitió."""
        datos = validar_tarjeta(tarjeta)
        if datos is None:
            return False
        self.mensaje.emit("tarjeta", json.dumps(datos, ensure_ascii=False, separators=(",", ":")))
        return True

    def poner_ritual(self) -> None:
        """Pide a la escena la animación de encendido (el saludo hablado lo lleva `ritual.py`)."""
        self.ritual.emit()

    def poner_cerebro(self, nombre: str) -> None:
        """Indicador ☁ de la tablet: "nube" o "local". Lo demás se ignora."""
        valido = validar_cerebro(nombre)
        if valido is not None:
            self.cerebro.emit(valido)

    @Slot()
    def clic(self) -> None:
        self.clicPedido.emit()

    @Slot()
    def arrastrar(self) -> None:
        self.arrastrePedido.emit()

    @Slot(str)
    def enviar(self, texto: str) -> None:
        if not isinstance(texto, str):
            return
        limpio = texto.replace("\x00", "").strip()[:MAX_TEXTO]
        if limpio:
            self.textoEnviado.emit(limpio)

    @Slot()
    def alternarMicrofono(self) -> None:  # noqa: N802
        self.microfonoPedido.emit()

    @Slot()
    def cerrarChat(self) -> None:  # noqa: N802
        self.cierrePedido.emit()

    @Slot(bool)
    def dormido(self, valor: bool) -> None:
        """La escena avisa de que el robot se durmió o despertó por inactividad."""
        nuevo = bool(valor)
        if nuevo != self._dormido:
            self._dormido = nuevo
            self.dormidoCambio.emit(nuevo)

    @Slot()
    def alejado(self) -> None:
        self.alejadoListo.emit()

    @Slot(float, float, float, float)
    def zona(self, x: float, y: float, ancho: float, alto: float) -> None:
        """Rectángulo (px de la ventana) que ocupa el robot con la tablet grande: fuera de él
        la ventana deja pasar el ratón. Se valida: llega de código web."""
        vals = (x, y, ancho, alto)
        if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in vals):
            return
        if ancho <= 0 or alto <= 0:
            self.zonaRobot.emit(0, 0, 0, 0)
            return
        tope = 20000
        self.zonaRobot.emit(*(int(min(max(v, -tope), tope)) for v in vals))
