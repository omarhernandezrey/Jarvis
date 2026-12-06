"""Modo demo (Fase 10): `python -m jarvis_local.ui.robot --demo` reproduce un guion de ~30 s para
grabar el clip: el usuario pregunta "¿qué tengo hoy?", la tablet muestra la tarjeta de agenda,
se le interrumpe a mitad de la respuesta y contesta a la nueva pregunta.

Todo es ficticio y sin red: los eventos son de ejemplo, no se consulta Calendar ni el modelo.
El tiempo es inyectable: `programar(segundos, fn)` agenda `fn` (en la app, `QTimer.singleShot`;
en los tests, un planificador falso que las ejecuta en orden).
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass

from jarvis_local.ui.robot import tarjetas

log = logging.getLogger(__name__)

# Datos de ejemplo (ficticios).
EVENTOS_EJEMPLO: list[tuple[str, str]] = [
    ("10:00", "Reunión de equipo"),
    ("13:30", "Comida con Lucía"),
    ("17:00", "Revisión del proyecto Atlas"),
]
PREGUNTA_1 = "¿Qué tengo hoy?"
RESPUESTA_1 = ("Hoy tiene tres cosas, señor. A las diez, la reunión de equipo; "
               "a las 13:30, la comida con Lucía; y a las cinco, la revisión del proyecto Atlas.")
INTERRUPCION = "Espera, ¿cuál es la primera?"
RESPUESTA_2 = "La reunión de equipo, a las diez. Tiene tiempo para un café, señor."
# Palabras de la respuesta 1 que se alcanzan a decir antes de la interrupción.
PALABRAS_ANTES_DE_INTERRUMPIR = 14
SEGUNDOS_POR_PALABRA = 0.4


@dataclass(frozen=True)
class Paso:
    t: float                 # segundos desde el inicio del guion
    nombre: str
    accion: Callable[[], None]


class GuionDemo:
    """Construye y reproduce el guion sobre un `RobotBridge` y las acciones de la ventana."""

    def __init__(self, bridge, *, abrir_chat: Callable[[], None], cerrar_chat: Callable[[], None],
                 programar: Callable[[float, Callable[[], None]], None],
                 hablar: Callable[[str], None] | None = None,
                 callar: Callable[[], None] | None = None) -> None:
        self.bridge = bridge
        self._abrir, self._cerrar = abrir_chat, cerrar_chat
        self._programar = programar
        self._hablar, self._callar = hablar, callar
        self.terminado = False
        self.pasos = self._construir()

    @property
    def duracion(self) -> float:
        return max(p.t for p in self.pasos)

    def reproducir(self) -> None:
        for paso in self.pasos:
            # Nunca se entrega al planificador un método enlazado de un QObject (p. ej. el
            # `poner_ritual` del puente): `QTimer.singleShot` le añade un slot dinámico, el
            # metaobjeto cambia y QWebChannel desalinea los índices de señal: a la escena ya no
            # le llega NINGUNA señal (ni el ritual ni la tablet). Un cierre es un callable puro.
            self._programar(paso.t, self._puro(paso.accion))

    @staticmethod
    def _puro(accion: Callable[[], None]) -> Callable[[], None]:
        def ejecutar() -> None:
            accion()
        return ejecutar

    # ── guion ───────────────────────────────────────────────────────────────
    def _construir(self) -> list[Paso]:
        b = self.bridge
        pasos: list[Paso] = []

        def en(t: float, nombre: str, fn: Callable[[], None]) -> None:
            pasos.append(Paso(t, nombre, fn))

        en(0.5, "encendido", b.poner_ritual)
        en(5.0, "abrir tablet", self._abrir)
        en(8.0, "escucha", lambda: b.poner_estado("listening"))
        en(9.0, "pregunta", lambda: b.poner_mensaje("usuario", PREGUNTA_1))
        en(9.2, "piensa", lambda: b.poner_estado("thinking"))
        en(11.0, "tarjeta de agenda", self._tarjeta_agenda)
        en(11.3, "habla", self._empezar_respuesta_1)
        t = self._tokens(pasos, 11.5, RESPUESTA_1.split(" ")[:PALABRAS_ANTES_DE_INTERRUMPIR])
        t_int = t + 0.4
        en(t_int, "interrupción", self._interrumpir)
        en(t_int + 0.2, "escucha 2", lambda: b.poner_estado("listening"))
        en(t_int + 1.0, "pregunta 2", lambda: b.poner_mensaje("usuario", INTERRUPCION))
        en(t_int + 1.2, "piensa 2", lambda: b.poner_estado("thinking"))
        en(t_int + 2.4, "responde", self._responder_2)
        t_fin = self._tokens(pasos, t_int + 2.6, RESPUESTA_2.split(" ")) + 0.4
        en(t_fin, "fin respuesta", lambda: b.finRespuesta.emit(RESPUESTA_2))
        en(t_fin + 0.1, "reposo", lambda: b.poner_estado("idle"))
        en(t_fin + 3.0, "cerrar tablet", self._terminar)
        return sorted(pasos, key=lambda p: p.t)

    def _tokens(self, pasos: list[Paso], desde: float, palabras: list[str]) -> float:
        """Agenda una palabra cada `SEGUNDOS_POR_PALABRA`; devuelve el instante de la última."""
        t = desde
        for i, palabra in enumerate(palabras):
            t = desde + i * SEGUNDOS_POR_PALABRA
            texto = palabra if i == 0 else " " + palabra
            pasos.append(Paso(t, f"token {i}", lambda x=texto: self.bridge.token.emit(x)))
        return t

    def _tarjeta_agenda(self) -> None:
        tarjeta = tarjetas.tarjeta_agenda(EVENTOS_EJEMPLO)
        if tarjeta is None:      # el esquema cambió: se avisa, no se rompe la demo
            log.error("La tarjeta de agenda de ejemplo no cumple el esquema")
            return
        self.bridge.poner_tarjeta(tarjeta)

    def _empezar_respuesta_1(self) -> None:
        self.bridge.poner_estado("speaking")
        self.bridge.poner_emocion("felicidad", 0.6)
        self._decir(RESPUESTA_1)

    def _interrumpir(self) -> None:
        """El usuario habla encima: Jarvis calla en seco."""
        if self._callar is not None:
            self._callar()
        self.bridge.poner_nivel(0.0)
        self.bridge.finRespuesta.emit("")

    def _responder_2(self) -> None:
        self.bridge.poner_estado("speaking")
        self.bridge.poner_emocion("curiosidad", 0.5)
        self._decir(RESPUESTA_2)

    def _decir(self, texto: str) -> None:
        if self._hablar is None:
            return
        try:
            self._hablar(texto)
        except Exception:  # noqa: BLE001 — sin voz la demo sigue muda
            log.exception("La demo no pudo hablar")

    def _terminar(self) -> None:
        self._cerrar()
        self.terminado = True
