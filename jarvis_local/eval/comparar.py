"""
Compara un proveedor (Claude u Ollama) en los casos que el parser no resuelve.

Uso:
    python -m jarvis_local.eval.comparar salida.json            # proveedor activo
    JARVIS_NO_CLAUDE=1 python -m jarvis_local.eval.comparar ... # solo Ollama

Mide, por caso: acierto de herramienta, acierto de argumentos, latencia y, si
el cliente los expone (HybridClient), tokens y costo. No ejecuta acciones: usa
el arnes de `harness.py`, que sustituye el ejecutor por un doble.
"""
import json
import sys
import threading
import unicodedata
from pathlib import Path

from jarvis_local.eval.cases import es_correcto
from jarvis_local.eval.cases_agente import todos
from jarvis_local.eval.harness import trace_message

_TOKENS = ("input_tokens", "output_tokens",
           "cache_creation_input_tokens", "cache_read_input_tokens")


def _plano(valor) -> str:
    texto = unicodedata.normalize("NFD", str(valor).lower())
    return "".join(c for c in texto if unicodedata.category(c) != "Mn")


def args_correctos(esperados: dict, obtenidos: dict) -> bool | None:
    """True/False, o None si el caso no evalua argumentos."""
    comprobables = {k: v for k, v in (esperados or {}).items() if k in obtenidos}
    if not esperados:
        return None
    if not comprobables:
        return False
    return all(_plano(frag) in _plano(obtenidos[k])
               for k, frag in comprobables.items())


def medir_caso(jarvis, entrada, esperado, args_esperados, categoria) -> dict:
    cliente = jarvis.client
    if hasattr(cliente, "iniciar_turno"):
        cliente.iniciar_turno()
    tr = trace_message(jarvis, entrada)
    llamadas = list(getattr(cliente, "llamadas_turno", None) or [])
    ok = es_correcto(esperado, tr.tools)
    ok_args = None
    if esperado is not None and ok:
        ok_args = args_correctos(args_esperados, tr.args[0] if tr.args else {})
    return {
        "entrada": entrada, "categoria": categoria, "esperado": esperado,
        "capa": tr.capa, "obtenido": tr.tools, "args": tr.args,
        "ok": ok, "ok_args": ok_args, "segundos": round(tr.segundos, 2),
        "proveedores": [c.get("proveedor") for c in llamadas],
        "tokens": {k: sum(int(c.get(k) or 0) for c in llamadas) for k in _TOKENS},
        "usd": round(sum(float(c.get("usd") or 0) for c in llamadas), 6),
        "respuesta": (tr.respuesta or "")[:160],
    }


def resumir(registros: list[dict]) -> dict:
    """Totales sobre los casos que llegaron al modelo (no los del parser)."""
    modelo = [r for r in registros if r["capa"] in ("agente", "chat")]
    herr = [r for r in modelo if r["categoria"] == "herramienta"]
    conv = [r for r in modelo if r["categoria"] == "conversacion"]
    con_args = [r for r in herr if r["ok_args"] is not None]
    n = max(1, len(modelo))
    return {
        "casos": len(registros),
        "resueltos_por_parser": len(registros) - len(modelo),
        "herramienta_ok": sum(r["ok"] for r in herr),
        "herramienta_total": len(herr),
        "args_ok": sum(bool(r["ok_args"]) for r in con_args),
        "args_total": len(con_args),
        "conversacion_ok": sum(r["ok"] for r in conv),
        "conversacion_total": len(conv),
        "segundos_medio": round(sum(r["segundos"] for r in modelo) / n, 2),
        "tokens_entrada_medio": round(sum(
            r["tokens"]["input_tokens"] + r["tokens"]["cache_read_input_tokens"]
            + r["tokens"]["cache_creation_input_tokens"] for r in modelo) / n),
        "tokens_salida_medio": round(
            sum(r["tokens"]["output_tokens"] for r in modelo) / n),
        "usd_total": round(sum(r["usd"] for r in modelo), 6),
    }


def main(salida: str = "") -> dict:
    from jarvis_local.jarvis import Jarvis

    jarvis = Jarvis()
    for hilo in threading.enumerate():   # la seleccion semantica, ya caliente
        if hilo.name == "jarvis-warmup":
            hilo.join()
    registros = []
    for entrada, esperado, args_esperados, categoria in todos():
        r = medir_caso(jarvis, entrada, esperado, args_esperados, categoria)
        registros.append(r)
        marca = "OK  " if r["ok"] else "FAIL"
        marca_args = {None: "-", True: "ok", False: "MAL"}[r["ok_args"]]
        print(f"[{marca}] args={marca_args:3} {r['segundos']:5.1f}s [{r['capa']:7}] "
              f"{entrada[:46]:48} -> {','.join(r['obtenido']) or '(ninguna)'} "
              f"{json.dumps(r['args'], ensure_ascii=False)[:70]}")
    resumen = resumir(registros)
    print("\n" + json.dumps(resumen, ensure_ascii=False, indent=1))
    if salida:
        Path(salida).write_text(json.dumps(
            {"resumen": resumen, "registros": registros},
            ensure_ascii=False, indent=1), encoding="utf-8")
    return resumen


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "")
