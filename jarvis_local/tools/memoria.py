"""
JARVIS Local - Herramientas de la memoria persistente (Fase 2)

- `que_recuerdas`: Jarvis cuenta lo que sabe del usuario (todo o sobre un tema).
- `ver_memoria`: lo mismo como PAYLOAD serializable, para que la tablet lo
  pinte como tarjeta (Fase 8). Aquí solo se construye y se emite por un gancho.
- `olvidar`: borra un dato o toda la memoria. Es DELETE: `plan_olvidar` NO
  borra nada, deja un plan pendiente; solo `execute_olvidar`, tras /confirmar,
  borra de los tres almacenes (memorias, perfil y diario).
- `anotar_en_perfil`: clasifica un dato de `recordar` y lo lleva al perfil.

Todo es local y todo texto que sale de aquí pasa por `redact_secrets`.
"""
import contextlib
import json
import re
import unicodedata
import uuid
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from jarvis_local.logging_config import get_logger
from jarvis_local.safety.policy import ActionPlan, ActionStatus, RiskLevel, policy
from jarvis_local.safety.secrets import redact_secrets
from jarvis_local.utf16 import recortar_utf16

logger = get_logger("tools.memoria")

# Fase 8 conecta aquí la tablet: recibe el payload de `ver_memoria`.
_tarjeta_hook: Callable[[dict], None] | None = None
# Último payload emitido (por si la vista se conecta después de pedirlo).
ultima_tarjeta: dict | None = None

# Mismo tope que un mensaje del puente Py<->JS (ui/robot/puente.py: MAX_TEXTO).
MAX_PAYLOAD_CHARS = 4000
MAX_RECUERDOS_PAYLOAD = 20
MAX_TEXTO_PAYLOAD = 200
MIN_CHARS_OLVIDAR = 3
MAX_VISTA_PREVIA = 5

# Lo que se va a olvidar NO viaja en los parámetros del plan (acabarían en la
# auditoría): se guarda aquí por token hasta que se confirme o se descarte.
_PENDIENTE: dict[str, str] = {}

_TODO = re.compile(
    r"^(?:todo|toda|todo\s+lo\s+que\s+(?:sabes|recuerdas)(?:\s+(?:de|sobre)\s+mi)?"
    r"|toda\s+(?:la|tu)\s+memoria|(?:la|tu)\s+memoria(?:\s+entera)?)$")


def _data_dir() -> Path:
    from jarvis_local.config import BASE_DIR
    return BASE_DIR / "data"


def _plano(texto: str) -> str:
    """Minúsculas, sin tildes y con espacios simples: para comparar."""
    sin = "".join(c for c in unicodedata.normalize("NFD", str(texto))
                  if unicodedata.category(c) != "Mn" or c == "̃")
    return " ".join(unicodedata.normalize("NFC", sin).casefold().split())


def _seguro(texto, maximo: int = MAX_TEXTO_PAYLOAD) -> str:
    limpio, _ = redact_secrets(" ".join(str(texto).split()))
    return recortar_utf16(limpio, maximo)


def _almacenes(data_dir: Path | None = None):
    from jarvis_local.storage.diario import Diario
    from jarvis_local.storage.memory import MemoryStore
    from jarvis_local.storage.perfil import PerfilStore
    base = data_dir or _data_dir()
    return MemoryStore(base), PerfilStore(base), Diario(base)


def _coincide_con(que: str) -> Callable[[str], bool]:
    """Un texto coincide si contiene la frase, o todas sus palabras
    significativas (>3 letras) cuando la frase tiene al menos dos."""
    # "olvida lo de MI proyecto": el determinante inicial no forma parte del dato.
    frase = re.sub(r"^(?:mi|mis|el|la|los|las|un|una|lo)\s+", "", _plano(que))
    palabras = [p for p in re.findall(r"\w+", frase) if len(p) > 3]

    def _coincide(texto: str) -> bool:
        plano = _plano(texto)
        if frase and frase in plano:
            return True
        return len(palabras) >= 2 and all(p in plano for p in palabras)
    return _coincide


# ── perfil desde `recordar` ───────────────────────────────────────────────

_NOMBRE = re.compile(r"\b(?:me\s+llamo|mi\s+nombre\s+es)\s+([a-zñ]+(?:\s+[a-zñ]+){0,3})")
_REGLAS_PERFIL = (
    ("proyectos", re.compile(r"\b(?:proyectos?|estoy\s+(?:trabajando|desarrollando|"
                             r"construyendo)|trabajo\s+en)\b")),
    ("rutinas", re.compile(r"\b(?:todos\s+los|todas\s+las|cada\s+(?:dia|manana|tarde|"
                           r"noche|semana|lunes|martes|miercoles|jueves|viernes|sabado|"
                           r"domingo)|suelo|acostumbro|siempre\s+\w+.*\ba\s+las?\b)")),
    ("preferencias", re.compile(r"\b(?:prefiero|me\s+gustan?|me\s+encantan?|no\s+me\s+"
                                r"gustan?|odio|detesto|favorit[oa]s?)\b")),
)


def clasificar_dato(texto: str) -> tuple[str, str] | None:
    """(categoría del perfil, valor) para un dato de `recordar`, o None si es
    un recuerdo suelto que no pertenece al perfil."""
    plano = _plano(texto)
    m = _NOMBRE.search(plano)
    if m:
        return "nombre", m.group(1).title()
    for categoria, patron in _REGLAS_PERFIL:
        if patron.search(plano):
            return categoria, " ".join(str(texto).split())
    return None


def anotar_en_perfil(texto: str, data_dir: Path | None = None) -> str | None:
    """Lleva al perfil un dato recién recordado. Devuelve la categoría en la
    que entró, o None. Nunca lanza: es un añadido a `recordar`, no su efecto."""
    try:
        clasificado = clasificar_dato(texto)
        if clasificado is None:
            return None
        from jarvis_local.storage.perfil import PerfilStore
        categoria, valor = clasificado
        perfil = PerfilStore(data_dir or _data_dir())
        hecho = (perfil.set_nombre(valor) if categoria == "nombre"
                 else perfil.agregar(categoria, valor))
        return categoria if hecho else None
    except Exception as e:  # noqa: BLE001
        logger.warning(f"No se pudo anotar el dato en el perfil: {e}")
        return None


# ── ver_memoria: payload para la tarjeta ──────────────────────────────────

def payload_memoria(data_dir: Path | None = None,
                    reloj: Callable[[], datetime] = datetime.now) -> dict:
    """Todo lo que Jarvis recuerda, como dict serializable y ACOTADO (cabe en
    un mensaje del puente). Fase 8 lo convierte en la tarjeta `memoria`."""
    memorias, perfil_store, diario = _almacenes(data_dir)
    perfil = perfil_store.datos()
    items = memorias.list()
    ultimo = diario.ultimo_resumen()
    recuerdos = [{"id": str(it.get("id", ""))[:8],
                  "texto": _seguro(it.get("text", "")),
                  "fecha": str(it.get("created_at", ""))[:10]}
                 for it in reversed(items)][:MAX_RECUERDOS_PAYLOAD]
    payload = {
        "tipo": "memoria",
        "version": 1,
        "generado": reloj().isoformat(timespec="seconds"),
        "perfil": {"nombre": _seguro(perfil["nombre"]),
                   "proyectos": [_seguro(v) for v in perfil["proyectos"]],
                   "preferencias": [_seguro(v) for v in perfil["preferencias"]],
                   "rutinas": [_seguro(v) for v in perfil["rutinas"]]},
        "recuerdos": recuerdos,
        "ultima_sesion": ({"fecha": ultimo["ts"][:10],
                           "resumen": _seguro(ultimo["resumen"], 600)}
                          if ultimo else None),
        "temas_abiertos": [_seguro(t) for t in ultimo["temas_abiertos"]] if ultimo else [],
        "totales": {"recuerdos": len(items),
                    "perfil": bool(perfil["nombre"]) + sum(
                        len(perfil[c]) for c in ("proyectos", "preferencias", "rutinas"))},
    }
    # Recorte hasta que quepa: se quita siempre el último elemento (el más
    # viejo) de la lista MÁS LARGA, para que ninguna sección vacíe a las demás.
    # `totales` conserva las cifras reales.
    recortables = [payload["recuerdos"], payload["perfil"]["rutinas"],
                   payload["perfil"]["proyectos"], payload["perfil"]["preferencias"],
                   payload["temas_abiertos"]]
    while len(json.dumps(payload, ensure_ascii=False)) > MAX_PAYLOAD_CHARS:
        lista = max(recortables, key=len)
        if not lista:
            break
        lista.pop()
    return payload


def _texto_de(payload: dict, filtro: Callable[[str], bool] | None = None) -> list[str]:
    """Líneas legibles del payload (todas, o solo las que pasan el filtro)."""
    def _ok(texto: str) -> bool:
        return bool(texto) and (filtro is None or filtro(texto))

    lineas: list[str] = []
    perfil = payload["perfil"]
    if _ok(perfil["nombre"]):
        lineas.append(f"Se llama {perfil['nombre']}.")
    for titulo, clave in (("Preferencias", "preferencias"), ("Proyectos", "proyectos"),
                          ("Rutinas", "rutinas")):
        valores = [v for v in perfil[clave] if _ok(v)]
        if valores:
            lineas.append(f"{titulo}: " + "; ".join(valores) + ".")
    recuerdos = [r["texto"] for r in payload["recuerdos"] if _ok(r["texto"])]
    if recuerdos:
        lineas.append("Recuerdos: " + "; ".join(recuerdos[:8]) + ".")
    sesion = payload["ultima_sesion"]
    if sesion and _ok(sesion["resumen"]):
        lineas.append(f"Última sesión ({sesion['fecha']}): {sesion['resumen']}")
    temas = [t for t in payload["temas_abiertos"] if _ok(t)]
    if temas:
        lineas.append("Temas abiertos: " + "; ".join(temas) + ".")
    return lineas


def que_recuerdas(sobre: str = "") -> str:
    """Lo que Jarvis recuerda del usuario; con `sobre`, solo de ese tema."""
    payload = payload_memoria()
    tema = " ".join(str(sobre or "").split())
    if _plano(tema) in ("", "mi", "de mi", "sobre mi", "todo", "yo"):
        lineas = _texto_de(payload)
        if not lineas:
            return "Todavía no tengo nada guardado sobre usted, señor."
        return "Esto es lo que recuerdo, señor:\n" + "\n".join(lineas)
    lineas = _texto_de(payload, _coincide_con(tema))
    if not lineas:
        return f"No tengo nada guardado sobre '{_seguro(tema, 80)}', señor."
    return f"Sobre '{_seguro(tema, 80)}' recuerdo esto, señor:\n" + "\n".join(lineas)


def ver_memoria() -> str:
    """Emite el payload de la tarjeta de memoria y devuelve su versión en texto."""
    global ultima_tarjeta
    payload = payload_memoria()
    ultima_tarjeta = payload
    if _tarjeta_hook is not None:
        try:
            _tarjeta_hook(payload)
        except Exception as e:  # noqa: BLE001 — la vista nunca tumba la herramienta
            logger.warning(f"El gancho de la tarjeta de memoria falló: {e}")
    lineas = _texto_de(payload)
    if not lineas:
        return "Mi memoria está vacía, señor: todavía no he guardado nada sobre usted."
    return "Esto es lo que tengo en memoria, señor:\n" + "\n".join(lineas)


# ── olvidar ───────────────────────────────────────────────────────────────

def _es_todo(que: str) -> bool:
    return bool(_TODO.match(_plano(que)))


def _error(plan: ActionPlan, mensaje: str) -> ActionPlan:
    plan.status = ActionStatus.ERROR
    plan.error = mensaje
    plan.result = mensaje
    return plan


def plan_olvidar(que: str, data_dir: Path | None = None) -> ActionPlan:
    """Prepara el olvido. NO borra nada: deja el plan pendiente de /confirmar."""
    plan = ActionPlan(action="olvidar_memoria", risk=RiskLevel.DELETE,
                      reason="Borrar de la memoria requiere confirmación")
    que = " ".join(str(que or "").split())
    if not que:
        return _error(plan, "No me dijo qué debo olvidar, señor.")

    memorias, perfil, diario = _almacenes(data_dir)
    todo = _es_todo(que)
    if todo:
        hay = bool(memorias.list()) or not perfil.vacio() or bool(diario.entradas())
        if not hay:
            return _error(plan, "No hay nada que olvidar, señor: mi memoria ya está vacía.")
        detalle = ("TODO lo que recuerdo de usted: "
                   f"{len(memorias.list())} recuerdos, su perfil y el diario de "
                   "conversaciones.")
    else:
        if len(_plano(que)) < MIN_CHARS_OLVIDAR:
            return _error(plan, "Necesito algo más concreto para saber qué olvidar, señor.")
        coincide = _coincide_con(que)
        hallados = ([it.get("text", "") for it in memorias.list()
                     if coincide(it.get("text", ""))] + perfil.buscar(coincide))
        en_diario = diario.contar(coincide)
        if not hallados and not en_diario:
            return _error(plan, "No encontré nada guardado que coincida con "
                                f"'{_seguro(que, 80)}', señor.")
        vista = "\n".join(f"    - {_seguro(t, 100)}" for t in hallados[:MAX_VISTA_PREVIA])
        resto = len(hallados) - MAX_VISTA_PREVIA
        detalle = (f"{len(hallados)} dato(s) guardado(s) y {en_diario} entrada(s) "
                   "del diario" + (f":\n{vista}" if vista else "")
                   + (f"\n    (y {resto} más)" if resto > 0 else ""))

    token = uuid.uuid4().hex[:12]
    _PENDIENTE.clear()               # solo hay un plan pendiente a la vez
    _PENDIENTE[token] = que
    plan.params = {"token": token, "todo": todo}
    plan.simulation_result = (f"[Plan pendiente] Olvidar {detalle}\n"
                              "Es irreversible.")
    plan.status = ActionStatus.PLANNED
    policy.pending_plan = plan
    return plan


def execute_olvidar(token: str, todo: bool = False,
                    data_dir: Path | None = None) -> ActionPlan:
    """Borra lo confirmado de memorias, perfil y diario, y COMPRUEBA releyendo
    el disco que ya no queda (D1 · VERIFY)."""
    from jarvis_local.memory_context import persistente

    plan = ActionPlan(action="olvidar_memoria", params={"todo": bool(todo)},
                      risk=RiskLevel.DELETE, status=ActionStatus.CONFIRMED)
    que = _PENDIENTE.pop(token, "")
    if not que:
        return _error(plan, "Ese plan de olvido ya no está disponible, señor. "
                            "Pídamelo de nuevo.")
    base = data_dir or _data_dir()
    memorias, perfil, diario = _almacenes(base)
    try:
        if todo:
            n_mem = len(memorias.list())
            memorias.clear()
            perfil.limpiar()
            diario.borrar_todo()
            # El índice semántico se deriva de las memorias: sin ellas, sobra.
            with contextlib.suppress(OSError):
                (base / "semantic_index.npz").unlink()
            memorias, perfil, diario = _almacenes(base)
            queda = bool(memorias.list()) or not perfil.vacio() or bool(diario.entradas())
            resumen = f"{n_mem} recuerdos, el perfil y el diario de conversaciones"
        else:
            coincide = _coincide_con(que)
            ids = [it["id"] for it in memorias.list() if coincide(it.get("text", ""))]
            for mem_id in ids:
                memorias.delete(mem_id)
            n_perfil = len(perfil.quitar(coincide))
            n_diario = diario.quitar(coincide)
            memorias, perfil, diario = _almacenes(base)
            queda = (any(coincide(it.get("text", "")) for it in memorias.list())
                     or bool(perfil.buscar(coincide)) or diario.contar(coincide) > 0)
            resumen = (f"{len(ids)} recuerdo(s), {n_perfil} dato(s) del perfil y "
                       f"{n_diario} entrada(s) del diario")
    except Exception as e:  # noqa: BLE001
        persistente.invalidar()
        return _error(plan, f"No pude completar el olvido, señor: {e}")

    # Lo olvidado no puede seguir entrando al prompt de esta sesión.
    persistente.invalidar()
    if queda:
        return _error(plan, "Intenté olvidarlo pero al releer la memoria todavía "
                            "aparece, señor. Vuelva a pedírmelo.")
    plan.status = ActionStatus.EXECUTED
    plan.result = f"Olvidado, señor: {resumen}."
    return plan
