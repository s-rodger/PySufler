"""Profile-specific embedding routes and incremental local vector cache."""
from contextlib import closing
from hashlib import sha256
import json
import re
import sqlite3
from urllib.parse import urlsplit

import numpy as np

from .streaming import http_events


def _route(settings, dim=None):
    profile = [settings["url"],settings["model"],settings.get("api")]
    data = [1,*profile,dim,750] if dim is not None else profile
    return sha256(json.dumps(data,ensure_ascii=False).encode()).hexdigest()


def embedding_settings(url, model, api="ollama", enabled=True):
    if not isinstance(url, str) or not isinstance(model, str) or len(url) > 160 or len(model) > 120:
        raise ValueError()
    url, model = url.strip(), model.strip()
    if not model:
        return {"url": "", "model": "", "api": "ollama", "enabled": False}
    parts = urlsplit(url)
    if (api not in ("ollama", "openai") or parts.scheme not in ("http", "https") or not parts.hostname
            or parts.username is not None or parts.query or parts.fragment or any(char.isspace() for char in url)
            or "\\" in url or "%" in parts.netloc
            or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:/-]*", model)):
        raise RuntimeError("Укажите HTTP(S)-адрес без ключа и имя embeddings-модели.")
    if parts.port == 0:
        raise ValueError()
    path = parts.path.rstrip("/")
    if api == "ollama":
        if not path.endswith("/api/embed"):
            path = path + ("/embed" if path.endswith("/api") else "/api/embed")
    elif not path.endswith("/embeddings"):
        path = (path or "/v1") + "/embeddings"
    return {"url": parts.scheme + "://" + parts.netloc + path, "model": model, "api": api,
            "enabled": enabled is True}


def allow_route(settings, scope, llm):
    endpoint = urlsplit(settings["url"])
    if scope == "work":
        gateway = urlsplit(llm.get("llm_url", ""))
        if (not llm.get("_work_gateway") or endpoint.scheme != "https" or gateway.scheme != "https"
                or (endpoint.hostname, endpoint.port or 443) != (gateway.hostname, gateway.port or 443)):
            raise RuntimeError("Для рабочей памяти выберите embeddings на том же разрешённом HTTPS-шлюзе.")
    if settings.get("key") and endpoint.scheme != "https" and endpoint.hostname not in ("localhost", "127.0.0.1", "::1"):
        raise RuntimeError("Для передачи ключа по сети требуется HTTPS.")


def _vectors(settings, texts, token):
    headers = {"Authorization": "Bearer " + settings["key"]} if settings.get("key") else {}
    native = settings.get("api", "ollama") == "ollama"
    result = list(http_events(settings["url"], headers, {"model": settings["model"], "input": texts},
                              native, 15, token, 4))
    values = ()
    if len(result) == 1:
        if native:
            values = result[0]["embeddings"]
        else:
            items = sorted(result[0]["data"], key=lambda item: item["index"])
            if [item["index"] for item in items] != list(range(len(texts))):
                raise RuntimeError("Embeddings вернули некорректные индексы.")
            values = [item["embedding"] for item in items]
    if len(values) != len(texts):
        raise RuntimeError("Embeddings вернули неверное число векторов.")
    vectors = np.asarray(values, dtype=np.float64)
    if vectors.ndim != 2 or not 1 <= vectors.shape[1] <= 8192 or not np.isfinite(vectors).all():
        raise RuntimeError("Embeddings вернули некорректные векторы.")
    norms = np.linalg.norm(vectors, axis=1)
    if not np.isfinite(norms).all() or np.any(norms == 0):
        raise RuntimeError("Embeddings вернули некорректные векторы.")
    return vectors / norms[:, None]


class VectorCache:
    def __init__(self, library):
        self.library = library
        self.path = library.root / "vectors-v1.sqlite3"

    @staticmethod
    def identity(row):
        digest = sha256(row["text"][:750].encode("utf-8")).hexdigest()
        return row["id"], f"{row.get('revision',0)}:{digest}"

    def connect(self):
        self.library.path("0" * 32)
        if self.path.is_symlink() or self.path.exists() and self.path.stat().st_nlink != 1:
            raise RuntimeError("Кэш embeddings должен быть обычным локальным файлом.")
        db = sqlite3.connect(self.path, timeout=5)
        db.execute("PRAGMA trusted_schema=OFF")
        db.executescript("""CREATE TABLE IF NOT EXISTS scope (id TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS dimensions (profile TEXT PRIMARY KEY, dimension INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS vectors (
            route TEXT, fact TEXT, rev TEXT, vector BLOB, PRIMARY KEY(route,fact,rev));""")
        with db:
            db.execute("INSERT INTO scope SELECT ? WHERE NOT EXISTS (SELECT 1 FROM scope)", (self.library.key,))
            authorized = db.execute("SELECT id FROM scope").fetchall() == [(self.library.key,)]
        if not authorized:
            db.close()
            raise RuntimeError("Кэш принадлежит другой библиотеке.")
        return db

    def known(self, settings, dim=None, *, keys_only=False):
        if dim is None and not self.path.exists():
            return {}
        with closing(self.connect()) as db, db:
            profile = _route(settings)
            if dim is None:
                row = db.execute("SELECT dimension FROM dimensions WHERE profile=?", (profile,)).fetchone()
                if row is None:
                    return {}
                dim = row[0]
            else:
                db.execute("INSERT OR REPLACE INTO dimensions VALUES (?,?)", (profile,dim))
            if keys_only:
                return {(fact,rev) for fact,rev in db.execute(
                    "SELECT fact,rev FROM vectors WHERE route=?",(_route(settings,dim),))}
            return {(fact,rev):value for fact,rev,value in db.execute(
                "SELECT fact,rev,vector FROM vectors WHERE route=?",(_route(settings,dim),))}

    def write(self, route, batch, vectors):
        with closing(self.connect()) as db, db:
            db.executemany("INSERT OR REPLACE INTO vectors VALUES (?,?,?,?)", (
                (route, *self.identity(row), vec.astype("<f4").tobytes()) for row,vec in zip(batch,vectors)))

    def status(self, settings, rows):
        entries = self.known(settings,keys_only=True) if settings.get("model") else set()
        return {"indexed":sum(self.identity(row) in entries for row in rows),"total":len(rows)}

    def prune(self, current):
        if not self.path.exists():
            return
        with closing(self.connect()) as db, db:
            prior = db.execute("SELECT DISTINCT fact,rev FROM vectors").fetchall()
            db.executemany("DELETE FROM vectors WHERE fact=? AND rev=?",
                           (row for row in prior if row not in current))


def probe(settings, token):
    return int(_vectors(settings, ["Тест подключения PySufler."], token).shape[1])


def index(settings, pool, token, cache, progress):
    if not pool:
        return {"indexed":0,"total":0}
    dim = probe(settings,token)
    entries = cache.known(settings,dim)
    missing = [row for row in pool if cache.identity(row) not in entries]
    ready = len(pool)-len(missing)
    for start in range(0,len(missing),16):
        token.check()
        batch = missing[start:start+16]
        progress(f"Индексация embeddings · {ready} из {len(pool)}")
        vectors = _vectors(settings,[r["text"][:750] for r in batch],token)
        if vectors.shape[1] != dim:
            raise RuntimeError("Размерность embeddings изменилась.")
        cache.write(_route(settings,dim),batch,vectors)
        ready += len(batch)
    return {"indexed":ready,"total":len(pool)}


def _rank(settings, query, pool, token, cache):
    query_vector = _vectors(settings, [query], token)[0]
    route = _route(settings, int(query_vector.size))
    existing = cache.known(settings, int(query_vector.size)) if cache else {}
    missing, matches = [], []
    for row in pool:
        found = existing.get(VectorCache.identity(row))
        if found is None or len(found) != query_vector.size * 4:
            missing.append(row)
        else:
            matches.append((np.frombuffer(found, dtype="<f4") @ query_vector, row))
    for start in range(0, min(len(missing), 48), 16):
        token.check()
        batch = missing[start:start+16]
        vectors = _vectors(settings, [row["text"][:750] for row in batch], token)
        if vectors.shape[1] != query_vector.size:
            raise RuntimeError("Размерность embeddings изменилась.")
        matches.extend(zip(vectors @ query_vector, batch))
        if cache:
            cache.write(route,batch,vectors)
    return matches


def hybrid_rank(settings, query, lexical, pool, token, limit=30, cache=None):
    matches = _rank(settings, query, pool, token, cache)
    # Keep lexical matches and add the most similar confirmed records.
    # A literal task or technical identifier must keep priority.
    matches.sort(key=lambda result: -result[0])
    results = {row["id"]: row for row in lexical[:max(1, limit//2)]}
    for score, row in matches[:12]:
        if score >= .35:
            results.setdefault(row["id"], row)
    for row in lexical:
        results.setdefault(row["id"], row)
    return list(results.values())[:limit]
