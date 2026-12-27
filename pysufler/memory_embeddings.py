"""Optional local-only embeddings and bounded cosine ranking for memory."""
import re
from urllib.parse import urlsplit

import numpy as np

from .streaming import http_events


def embedding_settings(url, model):
    if not isinstance(url, str) or not isinstance(model, str) or len(url) > 160 or len(model) > 120:
        raise ValueError()
    url, model = url.strip(), model.strip()
    if not model:
        return {"url": "", "model": ""}
    parts = urlsplit(url)
    if (parts.scheme != "http" or parts.hostname not in ("127.0.0.1", "::1") or parts.username is not None
            or parts.query or parts.fragment or parts.path.rstrip("/") not in ("", "/api/embed")
            or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:/-]*", model)):
        raise RuntimeError("Укажите локальный Ollama на 127.0.0.1 или ::1 и имя embeddings-модели.")
    if parts.port == 0:
        raise ValueError()
    return {"url": "http://" + parts.netloc + "/api/embed", "model": model}


def _vectors(settings, texts, token):
    result = list(http_events(settings["url"], {}, {"model": settings["model"], "input": texts},
                              True, 12, token, 3))
    values = result[0]["embeddings"] if len(result) == 1 else ()
    if len(values) != len(texts):
        raise RuntimeError("Embeddings вернули неверное число векторов.")
    vectors = np.asarray(values, dtype=np.float64)
    if vectors.ndim != 2 or not 1 <= vectors.shape[1] <= 8192 or not np.isfinite(vectors).all():
        raise RuntimeError("Embeddings вернули некорректные векторы.")
    norms = np.linalg.norm(vectors, axis=1)
    if not np.isfinite(norms).all() or np.any(norms == 0):
        raise RuntimeError("Embeddings вернули некорректные векторы.")
    return vectors / norms[:, None]


def hybrid_rank(settings, query, lexical, pool, token, limit=30):
    query_vector = _vectors(settings, [query], token)[0]
    matches = []
    for start in range(0, len(pool), 16):
        token.check()
        batch = pool[start:start+16]
        vectors = _vectors(settings, [row["text"][:750] for row in batch], token)
        if vectors.shape[1] != query_vector.size:
            raise RuntimeError("Размерность embeddings изменилась.")
        matches.extend(zip(vectors @ query_vector, batch))
    # Keep lexical matches and add the most similar confirmed records.
    # A literal task or technical identifier must keep priority.
    matches.sort(key=lambda result: -result[0])
    results = {row["id"]: row for row in lexical}
    for score, row in matches[:12]:
        if score >= .35:
            results.setdefault(row["id"], row)
    return list(results.values())[:limit]
