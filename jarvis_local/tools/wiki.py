"""
JARVIS Local - Wikipedia (Fase 4)
Habla de cualquier persona o tema via la API REST de Wikipedia en espanol.
"""
from urllib.parse import quote

import requests

from jarvis_local.safety.policy import ActionPlan, ActionStatus, RiskLevel

SUMMARY_URL = "https://es.wikipedia.org/api/rest_v1/page/summary/{}"
SEARCH_URL = "https://es.wikipedia.org/w/api.php"
# Wikipedia exige un User-Agent identificable
_HEADERS = {"User-Agent": "JARVIS-Local/1.0 (asistente personal offline)"}


MAX_OPCIONES = 6


def _search_titles(query: str, limit: int = 1) -> list[str]:
    """Titulos mas cercanos en Wikipedia, en orden de relevancia."""
    r = requests.get(SEARCH_URL, params={
        "action": "opensearch", "search": query, "limit": limit, "format": "json"},
        timeout=15, headers=_HEADERS)
    r.raise_for_status()
    data = r.json()
    titles = data[1] if len(data) > 1 else []
    return [t for t in titles if isinstance(t, str) and t.strip()]


def _search_title(query: str) -> str | None:
    """Busca el titulo mas cercano en Wikipedia."""
    titles = _search_titles(query, 1)
    return titles[0] if titles else None


def _desambiguacion(topic: str, title: str) -> str:
    """Pagina de desambiguacion: su extracto es una lista de acepciones sin
    datos («Rust puede referirse a: …»). Se devuelven los articulos concretos
    para que quien pregunta (el usuario o Claude) elija uno, en vez de un
    resumen que no responde nada (R2, PLAN_CEREBRO §6.1)."""
    opciones = [t for t in _search_titles(title, MAX_OPCIONES + 1) if t != title]
    if not opciones:
        return (f"«{topic}» es ambiguo en Wikipedia y no encontré artículos "
                "concretos, señor. ¿A cuál se refiere?")
    return (f"«{topic}» es ambiguo en Wikipedia (página de desambiguación). "
            "Artículos concretos: " + "; ".join(opciones[:MAX_OPCIONES]) +
            ". Consulte uno de esos títulos exactos para obtener datos.")


def wiki_summary(topic: str) -> ActionPlan:
    plan = ActionPlan(action="wikipedia", params={"tema": topic},
                      risk=RiskLevel.READ, reason=f"Consultar Wikipedia: {topic}")
    try:
        title = _search_title(topic) or topic
        r = requests.get(SUMMARY_URL.format(quote(title, safe="")), timeout=15,
                         headers={**_HEADERS, "accept": "application/json"})
        if r.status_code == 404:
            plan.status = ActionStatus.ERROR
            plan.result = f"No encontré información sobre '{topic}' en Wikipedia, señor."
            return plan
        r.raise_for_status()
        data = r.json()
        if data.get("type") == "disambiguation":
            plan.result = _desambiguacion(topic, data.get("title") or title)
            plan.status = ActionStatus.EXECUTED
            return plan
        extract = data.get("extract", "").strip()
        if not extract:
            plan.status = ActionStatus.ERROR
            plan.result = f"No encontré información sobre '{topic}' en Wikipedia, señor."
            return plan
        # Limitar a ~3 oraciones para respuesta hablada
        sentences = extract.split(". ")
        resumen = ". ".join(sentences[:3])
        if not resumen.endswith("."):
            resumen += "."
        plan.result = f"Según Wikipedia: {resumen}"
        plan.status = ActionStatus.EXECUTED
    except requests.RequestException as e:
        plan.status = ActionStatus.ERROR
        plan.error = str(e)
        plan.result = "No pude consultar Wikipedia, señor. Verifique su conexión a internet."
    return plan
