"""Gasto de la API de Claude: contador persistente y presupuesto local.

Cada respuesta de Claude trae `usage` (tokens de entrada, salida y de caché).
Aquí se convierte a dólares con los precios de `config.yaml` y se acumula por
día y por mes en `data/claude_usage.json`, de modo que el gasto sobrevive a
reinicios y lo comparten la CLI y el HUD (escritura con `filelock`).

El presupuesto (`claude.presupuesto_diario_usd` / `presupuesto_mensual_usd`)
es LOCAL: al alcanzarlo, `excedido()` devuelve el periodo agotado y el cliente
híbrido deja de llamar a Claude hasta el día o el mes siguiente. No sustituye
al límite de la Consola de Anthropic; evita llegar a él.

El costo es una ESTIMACIÓN hecha con los precios configurados: la factura
real es la de la Consola.
"""
from __future__ import annotations

import contextlib
import json
import os
from datetime import datetime
from pathlib import Path

from filelock import FileLock
from filelock import Timeout as FileLockTimeout

from jarvis_local import config as _config
from jarvis_local.logging_config import get_logger

logger = get_logger("claude_usage")

CAMPOS = ("input_tokens", "output_tokens",
          "cache_creation_input_tokens", "cache_read_input_tokens")

# Claude Haiku 5.5, USD por millón de tokens (prompts de hasta 100k tokens).
# Fuente: https://platform.claude.com/docs/en/about-claude/pricing
# (consultada el 2026-11-29). `config.yaml` manda; esto es solo el respaldo.
PRECIOS_POR_DEFECTO = {
    "entrada": 0.10,
    "salida": 0.50,
    "cache_escritura": 0.125,   # escritura de caché de 5 minutos
    "cache_lectura": 0.01,
}
# Por encima de este tamaño de prompt la tarifa de Haiku 5.5 se multiplica.
PROMPT_LARGO_TOKENS = 100_000
PROMPT_LARGO_FACTOR = 5.0

_DIAS_A_CONSERVAR = 62
_MESES_A_CONSERVAR = 24
_LOCK_TIMEOUT_S = 5


def _ruta() -> Path:
    return _config.BASE_DIR / "data" / "claude_usage.json"


def _ahora() -> datetime:
    """Reloj inyectable: los tests lo sustituyen para cruzar de día o mes."""
    return datetime.now()


def _cfg() -> dict:
    return _config.get_config().get("claude") or {}


def _num(valor, defecto: float) -> float:
    try:
        n = float(valor)
    except (TypeError, ValueError):
        return defecto
    return n if n >= 0 else defecto


def precios(modelo: str = "") -> dict[str, float]:
    """Precios del modelo: `precios_por_modelo.<modelo>` si está configurado
    (Haiku y Sonnet cuestan ~20x distinto), si no `precios_usd_por_mtok`."""
    cfg = _cfg()
    por_modelo = cfg.get("precios_por_modelo") or {}
    base = (por_modelo.get(modelo) if modelo and isinstance(por_modelo, dict) else None) \
        or cfg.get("precios_usd_por_mtok") or {}
    return {k: _num(base.get(k), v) for k, v in PRECIOS_POR_DEFECTO.items()}


def presupuestos() -> tuple[float, float]:
    """(diario, mensual) en USD. 0 = sin límite."""
    cfg = _cfg()
    return (_num(cfg.get("presupuesto_diario_usd"), 0.0),
            _num(cfg.get("presupuesto_mensual_usd"), 0.0))


def tokens_de(usage: dict | None) -> dict[str, int]:
    """Los cuatro contadores de `usage` como enteros (0 si faltan)."""
    usage = usage or {}
    salida = {}
    for campo in CAMPOS:
        try:
            salida[campo] = max(0, int(usage.get(campo) or 0))
        except (TypeError, ValueError):
            salida[campo] = 0
    return salida


def costo_usd(usage: dict | None, modelo: str = "") -> float:
    """Costo estimado de UNA respuesta según su `usage`."""
    t = tokens_de(usage)
    p = precios(modelo)
    costo = (t["input_tokens"] * p["entrada"]
             + t["output_tokens"] * p["salida"]
             + t["cache_creation_input_tokens"] * p["cache_escritura"]
             + t["cache_read_input_tokens"] * p["cache_lectura"]) / 1_000_000
    prompt = (t["input_tokens"] + t["cache_creation_input_tokens"]
              + t["cache_read_input_tokens"])
    cfg = _cfg()
    if prompt > _num(cfg.get("prompt_largo_tokens"), PROMPT_LARGO_TOKENS):
        costo *= _num(cfg.get("prompt_largo_factor"), PROMPT_LARGO_FACTOR)
    return costo


# ── persistencia ────────────────────────────────────────────────────────


def _vacio() -> dict:
    return {"dias": {}, "meses": {}, "avisos": {}}


def _leer() -> dict:
    ruta = _ruta()
    try:
        datos = json.loads(ruta.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return _vacio()
    except (OSError, ValueError) as e:
        logger.warning(f"claude_usage.json ilegible ({e}); se parte de cero")
        return _vacio()
    if not isinstance(datos, dict):
        return _vacio()
    for clave in ("dias", "meses", "avisos"):
        if not isinstance(datos.get(clave), dict):
            datos[clave] = {}
    return datos


def _guardar(datos: dict) -> None:
    ruta = _ruta()
    tmp = ruta.with_name(ruta.stem + ".tmp.json")
    tmp.write_text(json.dumps(datos, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    os.replace(tmp, ruta)


def _recortar(tabla: dict, maximo: int) -> None:
    for clave in sorted(tabla)[:-maximo]:
        del tabla[clave]


def _modificar(fn) -> bool:
    """Aplica `fn(datos)` bajo candado y guarda. False si no se pudo."""
    ruta = _ruta()
    try:
        ruta.parent.mkdir(parents=True, exist_ok=True)
        with FileLock(str(ruta) + ".lock", timeout=_LOCK_TIMEOUT_S):
            datos = _leer()
            fn(datos)
            _guardar(datos)
        return True
    except (FileLockTimeout, OSError) as e:
        logger.warning(f"No se pudo guardar el gasto de Claude: {e}")
        with contextlib.suppress(OSError):
            ruta.with_name(ruta.stem + ".tmp.json").unlink()
        return False


def _claves(ahora: datetime | None = None) -> tuple[str, str]:
    ahora = ahora or _ahora()
    return ahora.strftime("%Y-%m-%d"), ahora.strftime("%Y-%m")


def registrar(usage: dict | None, modelo: str = "") -> float:
    """Suma una respuesta al contador del día y del mes. Devuelve su costo.

    Nunca lanza: una respuesta ya pagada no debe perderse porque falle su
    contabilidad."""
    if not usage:
        return 0.0
    try:
        tokens = tokens_de(usage)
        costo = costo_usd(usage, modelo)
        dia, mes = _claves()

        def _sumar(datos: dict) -> None:
            for tabla, clave in ((datos["dias"], dia), (datos["meses"], mes)):
                fila = tabla.setdefault(clave, {})
                fila["llamadas"] = int(fila.get("llamadas", 0)) + 1
                for campo, n in tokens.items():
                    fila[campo] = int(fila.get(campo, 0)) + n
                fila["usd"] = round(float(fila.get("usd", 0.0)) + costo, 8)
                if modelo:
                    fila["modelo"] = modelo
            _recortar(datos["dias"], _DIAS_A_CONSERVAR)
            _recortar(datos["meses"], _MESES_A_CONSERVAR)

        _modificar(_sumar)
        return costo
    except Exception as e:  # noqa: BLE001 — la contabilidad nunca tumba un turno
        logger.warning(f"Error registrando el gasto de Claude: {e}")
        return 0.0


# ── consulta ────────────────────────────────────────────────────────────


def gasto() -> dict:
    """Gastado hoy y en el mes, límites y lo que queda (None = sin límite)."""
    datos = _leer()
    dia, mes = _claves()
    fila_dia = datos["dias"].get(dia) or {}
    fila_mes = datos["meses"].get(mes) or {}
    hoy = float(fila_dia.get("usd", 0.0))
    del_mes = float(fila_mes.get("usd", 0.0))
    lim_dia, lim_mes = presupuestos()
    return {
        "hoy": hoy,
        "mes": del_mes,
        "llamadas_hoy": int(fila_dia.get("llamadas", 0)),
        "llamadas_mes": int(fila_mes.get("llamadas", 0)),
        "limite_diario": lim_dia,
        "limite_mensual": lim_mes,
        "queda_hoy": max(0.0, lim_dia - hoy) if lim_dia else None,
        "queda_mes": max(0.0, lim_mes - del_mes) if lim_mes else None,
    }


def excedido() -> str:
    """"mensual", "diario" o "" según el presupuesto que esté agotado."""
    g = gasto()
    if g["limite_mensual"] and g["mes"] >= g["limite_mensual"]:
        return "mensual"
    if g["limite_diario"] and g["hoy"] >= g["limite_diario"]:
        return "diario"
    return ""


def _tramo(etiqueta: str, gastado: float, limite: float, queda) -> str:
    if not limite:
        return f"{etiqueta} USD {gastado:.4f} (sin límite)"
    return f"{etiqueta} USD {gastado:.4f} de {limite:.2f} (queda {queda:.2f})"


def resumen() -> str:
    """Una línea para /estado y el doctor."""
    g = gasto()
    return ("Gasto Claude: "
            + _tramo("hoy", g["hoy"], g["limite_diario"], g["queda_hoy"])
            + " · "
            + _tramo("mes", g["mes"], g["limite_mensual"], g["queda_mes"]))


def tomar_aviso() -> str:
    """Aviso de presupuesto agotado, UNA sola vez por periodo.

    Devuelve el texto la primera vez que se pide con el presupuesto agotado
    y "" después (también tras reiniciar: queda anotado en el archivo)."""
    tipo = excedido()
    if not tipo:
        return ""
    dia, mes = _claves()
    periodo = mes if tipo == "mensual" else dia
    if (_leer()["avisos"].get(tipo)) == periodo:
        return ""
    nuevo = False

    def _marcar(datos: dict) -> None:
        nonlocal nuevo
        if datos["avisos"].get(tipo) != periodo:
            datos["avisos"][tipo] = periodo
            nuevo = True

    if not _modificar(_marcar) or not nuevo:
        return ""
    lim_dia, lim_mes = presupuestos()
    if tipo == "mensual":
        return (f"Aviso, senor: se alcanzó el presupuesto mensual de Claude "
                f"(USD {lim_mes:.2f}). Sigo con el modelo local hasta el mes "
                "que viene.")
    return (f"Aviso, senor: se alcanzó el presupuesto diario de Claude "
            f"(USD {lim_dia:.2f}). Sigo con el modelo local hasta mañana.")
