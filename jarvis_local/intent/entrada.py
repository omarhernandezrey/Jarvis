"""Calidad de la entrada que llega a `Jarvis.chat()` (PLAN_CEREBRO D2).

Un texto tecleado y una transcripción de Whisper no merecen la misma
confianza: la segunda puede traer palabras cambiadas («abre Word» ->
«abre el volumen»). Este objeto viaja con el texto para que el enrutado
no convierta una transcripción dudosa en una orden ejecutable.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

# Peor `avg_logprob` por segmento por debajo del cual la transcripción se
# trata como dudosa. Elegido con la matriz de docs/PLAN_CEREBRO.md §5.2;
# se puede ajustar en config.yaml -> voice.stt_confianza_dudosa.
UMBRAL_DUDOSA_POR_DEFECTO = -0.5

NOTA_VOZ_DUDOSA = (
    "[Nota del sistema: este mensaje viene del reconocimiento de voz con "
    "confianza BAJA y puede tener palabras mal transcritas (p. ej. un nombre "
    "de aplicación convertido en otra palabra). NO ejecute ninguna "
    "herramienta que cambie algo (abrir, cerrar, volumen, enviar, borrar…): "
    "diga en una frase lo que entendió y pregunte si es eso. Las consultas "
    "que solo leen (hora, clima) sí puede responderlas.]"
)


@dataclass(frozen=True)
class CalidadEntrada:
    origen: str = "texto"              # "texto" | "voz"
    confianza: float | None = None     # peor avg_logprob de Whisper (0 = seguro)
    umbral: float = UMBRAL_DUDOSA_POR_DEFECTO

    @property
    def dudosa(self) -> bool:
        """Transcripción de voz con confianza medida por debajo del umbral."""
        if self.origen != "voz" or self.confianza is None:
            return False
        try:
            c = float(self.confianza)
        except (TypeError, ValueError):
            return False
        if math.isnan(c):
            return False
        return c < self.umbral

    @classmethod
    def de_voz(cls, confianza: float | None, cfg: dict | None = None) -> CalidadEntrada:
        """Entrada de voz con el umbral de `config.yaml` (voice) si lo hay."""
        umbral = UMBRAL_DUDOSA_POR_DEFECTO
        valor = (cfg or {}).get("stt_confianza_dudosa")
        try:
            if valor is not None and -5.0 <= float(valor) <= 0.0:
                umbral = float(valor)
        except (TypeError, ValueError):
            pass
        return cls(origen="voz", confianza=confianza, umbral=umbral)


TEXTO = CalidadEntrada()
