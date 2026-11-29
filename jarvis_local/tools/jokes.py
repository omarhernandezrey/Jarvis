"""
JARVIS Local - Chistes (Fase 4)
Chistes en espanol, 100% offline, con el tono formal de JARVIS.
"""
import random
import re
import unicodedata

from jarvis_local.safety.policy import ActionPlan, ActionStatus, RiskLevel

_JOKES = [
    "Por que los programadores confunden Halloween con Navidad? Porque OCT 31 es igual a DEC 25.",
    "Un byte le pregunta a otro: estas mal? Y el otro responde: no, solo un poco apagado.",
    "Cuantos programadores hacen falta para cambiar un bombillo? Ninguno, es un problema de hardware.",
    "Que le dijo un bit al otro? Nos vemos en el bus.",
    "Hay 10 tipos de personas: las que entienden binario y las que no.",
    "Por que el computador fue al medico? Porque tenia un virus.",
    "Que hace una abeja en el gimnasio? Zum-ba.",
    "Como se despiden los quimicos? Acido un placer.",
    "Que le dice un jaguar a otro jaguar? Jaguar you?",
    "Por que las focas del circo miran siempre hacia arriba? Porque es donde estan los focos.",
    "Que le dice el cero al ocho? Bonito cinturon.",
    "Como llama el vaquero a su hija? Hiiiiiiiiiija.",
    "Que hace un pez? Nada.",
    "Cual es el cafe mas peligroso del mundo? El ex-preso.",
    "Por que el libro de matematicas estaba triste? Porque tenia muchos problemas.",
    "Mi codigo funciona y no se por que. Mi codigo no funciona y tampoco se por que.",
    "Un SQL entra a un bar, se acerca a dos mesas y pregunta: puedo unirme (JOIN)?",
    "No es un bug, senor, es una funcionalidad no documentada.",
]


# Temas con chistes guardados: palabras que identifican el tema en la
# PETICION ("de programadores") y en el CHISTE (para clasificarlo).
_TEMAS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "programacion": (
        ("program", "informatic", "computador", "computacion", "ordenador",
         "codigo", "software", "desarrollador", "ingeniero", "sistemas", "geek"),
        ("programador", "byte", "bit ", "binario", "computador", "codigo",
         "sql", "bug"),
    ),
    "animales": (
        ("animal", "abeja", "jaguar", "foca", "pez", "peces"),
        ("abeja", "jaguar", "foca", "pez"),
    ),
    "matematicas": (
        ("matematic", "numero"),
        ("matematicas", "cero"),
    ),
}


def _plano(texto: str) -> str:
    sin = unicodedata.normalize("NFD", texto or "")
    return "".join(c for c in sin if unicodedata.category(c) != "Mn").lower()


def tema_conocido(tema: str) -> str:
    """Nombre canonico del tema ("programadores" -> "programacion") o ""."""
    plano = _plano(tema)
    for nombre, (claves, _) in _TEMAS.items():
        if any(re.search(rf"\b{re.escape(c)}", plano) for c in claves):
            return nombre
    return ""


def chistes_de(tema: str) -> list[str]:
    """Chistes guardados del tema canonico (vacio si no hay)."""
    marcas = _TEMAS.get(tema, ((), ()))[1]
    return [j for j in _JOKES if any(m in _plano(j) + " " for m in marcas)]


def tell_joke(tema: str = "") -> ActionPlan:
    """Chiste al azar; con `tema`, uno de ese tema si hay guardados.

    Si se pide un tema que no existe aqui se dice, en vez de colar un chiste
    de otra cosa como si fuera del tema pedido."""
    tema = (tema or "").strip()
    plan = ActionPlan(action="chiste", params={"tema": tema} if tema else {},
                      risk=RiskLevel.READ, reason="Contar un chiste (offline)")
    candidatos = chistes_de(tema_conocido(tema)) if tema else []
    if candidatos:
        plan.result = random.choice(candidatos)
    elif tema:
        plan.result = (f"No tengo chistes de {tema} guardados, senor. "
                       f"Le cuento otro: {random.choice(_JOKES)}")
    else:
        plan.result = random.choice(_JOKES)
    plan.status = ActionStatus.EXECUTED
    return plan
