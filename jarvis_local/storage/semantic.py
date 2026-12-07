"""
JARVIS Local - Búsqueda en las memorias por palabras clave.

Sin embeddings ni modelos locales: el solapamiento de palabras (Jaccard
simple) basta para recuperar lo guardado con `/memoria` y el recuerdo
automático. El razonamiento fino lo hace Claude con el contexto que se le da.
"""
from pathlib import Path

MIN_SCORE = 0.15   # solapamiento mínimo para considerar relevante una memoria


def _palabras(texto: str) -> set[str]:
    return {w for w in texto.lower().split() if len(w) > 3}


def keyword_scores(query: str, textos: list[str]) -> list[float]:
    """Solapamiento de palabras entre la consulta y cada texto (Jaccard)."""
    q = _palabras(query)
    if not q:
        return [0.0] * len(textos)
    out = []
    for t in textos:
        p = _palabras(t)
        out.append(len(q & p) / len(q | p) if p else 0.0)
    return out


class KeywordIndex:
    """Índice de memorias por palabras clave (sin estado en disco)."""

    def __init__(self, data_dir: Path | None = None):
        self.data_dir = data_dir

    def search(self, query: str, items: list[dict], top_k: int = 3,
               min_score: float = MIN_SCORE) -> list[tuple[dict, float]]:
        """Memorias más parecidas a la consulta, con su puntaje (0-1)."""
        if not items:
            return []
        scores = keyword_scores(query, [it["text"] for it in items])
        pares = sorted(zip(items, scores, strict=False), key=lambda x: -x[1])
        return [(m, s) for m, s in pares[:top_k] if s >= min_score]
