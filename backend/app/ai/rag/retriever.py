"""Hybrid policy retrieval: vector similarity + BM25 keywords, filtered to the employee's country."""

from __future__ import annotations

import hashlib
import logging
import math
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache

from ..config import get_ai_settings
from .documents import ALL, Chunk, PolicyDoc, chunk, load_builtin
from .embeddings import Embedder, get_embedder, tokens
from .store import PgVectorStore, SqliteVectorStore, VectorStore

logger = logging.getLogger(__name__)

MIN_SCORE = 0.2


@dataclass
class Hit:
    chunk: Chunk
    score: float
    vector: float
    keyword: float

    def citation(self) -> dict:
        c = self.chunk
        return {
            "doc_id": c.doc_id,
            "doc_title": c.doc_title,
            "section": c.section,
            "heading": c.heading,
            "path": c.path,
            "snippet": c.text[:400],
            "score": round(self.score, 3),
            "chunk_id": c.id,
        }


MIN_COVERAGE = 0.45  # share of the query's (idf-weighted) terms a section must contain


def _bm25(query: list[str], docs: list[list[str]], k1: float = 1.4, b: float = 0.75) -> tuple[list[float], list[float]]:
    """BM25 scores, plus each document's idf-weighted coverage of the query terms (0-1).

    Coverage is absolute, unlike the normalised BM25 score: a question sharing only a common word
    ("company") with the corpus has low coverage everywhere and retrieves nothing.
    """
    if not docs:
        return [], []
    n = len(docs)
    avg = sum(len(d) for d in docs) / n or 1
    df = Counter(t for d in docs for t in set(d))
    terms = set(query)
    idf = {t: math.log(1 + (n - df.get(t, 0) + 0.5) / (df.get(t, 0) + 0.5)) for t in terms}
    total_idf = sum(idf.values()) or 1.0
    scores, coverage = [], []
    for d in docs:
        tf = Counter(d)
        s = 0.0
        for t in terms:
            if t in tf:
                s += idf[t] * tf[t] * (k1 + 1) / (tf[t] + k1 * (1 - b + b * len(d) / avg))
        scores.append(s)
        coverage.append(sum(idf[t] for t in terms if t in tf) / total_idf)
    return scores, coverage


class PolicyRetriever:
    def __init__(self, store: VectorStore, embedder: Embedder, policies_dir: str):
        self.store = store
        self.embedder = embedder
        self.policies_dir = policies_dir
        self._ready = False

    # ---- index ---------------------------------------------------------------

    def documents(self) -> list[PolicyDoc]:
        self.ensure_index()
        return self.store.list_docs()

    def _signature(self, docs: list[PolicyDoc]) -> str:
        raw = self.embedder.name + "|" + "|".join(sorted(f"{d.id}:{d.content_hash}" for d in docs))
        return hashlib.sha256(raw.encode()).hexdigest()

    def sync_builtin(self) -> None:
        """Copy the policy files into the store, unless HR has uploaded a replacement with the same id."""
        existing = {d.id: d for d in self.store.list_docs()}
        builtin_ids = set()
        for doc in load_builtin(self.policies_dir):
            builtin_ids.add(doc.id)
            current = existing.get(doc.id)
            if current is None or (current.source == "builtin" and current.content_hash != doc.content_hash):
                self.store.upsert_doc(doc)
        for doc in existing.values():
            if doc.source == "builtin" and doc.id not in builtin_ids:
                self.store.delete_doc(doc.id)

    def reindex(self, force: bool = False) -> dict:
        self.sync_builtin()
        docs = self.store.list_docs()
        sig = self._signature(docs)
        if not force and self.store.get_meta("index_signature") == sig:
            self._ready = True
            return {"reindexed": False, "documents": len(docs)}
        chunks = [c for d in docs for c in chunk(d)]
        vectors = self.embedder.embed([f"{c.doc_title}. {c.path}. {c.text}" for c in chunks])
        self.store.replace_chunks(chunks, vectors)
        self.store.set_meta("index_signature", sig)
        self.store.set_meta("embedder", self.embedder.name)
        self._ready = True
        logger.info("Policy index rebuilt: %d documents, %d chunks (%s)", len(docs), len(chunks), self.embedder.name)
        return {"reindexed": True, "documents": len(docs), "chunks": len(chunks)}

    def ensure_index(self) -> None:
        if not self._ready:
            self.reindex()

    # ---- search --------------------------------------------------------------

    def search(self, query: str, country: str | None, leave_types: list[str] | None = None, k: int = 4) -> list[Hit]:
        self.ensure_index()
        pool = self.store.chunks(country)
        if not pool:
            return []
        qtok = tokens(query)
        qvec = self.embedder.embed([query])[0]
        vec_scores = {c.id: s for c, s in self.store.vector_search(qvec, country, k=max(12, k * 3))}
        kw, cov = _bm25(qtok, [tokens(f"{c.doc_title} {c.path} {c.text}") for c in pool])
        kw_max = max(kw) if kw and max(kw) > 0 else 1.0
        wanted = {t.upper() for t in (leave_types or [])}
        hits = []
        for c, k_raw, coverage in zip(pool, kw, cov):
            if coverage < MIN_COVERAGE:
                continue
            v = max(vec_scores.get(c.id, 0.0), 0.0)
            kn = k_raw / kw_max
            score = 0.5 * v + 0.35 * kn + 0.15 * coverage
            if wanted and wanted & set(c.leave_types):
                score += 0.06
            if country and c.countries != [ALL] and country.upper() in c.countries:
                score += 0.04  # country-specific sections beat generic ones on a tie
            hits.append(Hit(c, score, v, kn))
        hits.sort(key=lambda h: -h.score)
        return [h for h in hits[:k] if h.score >= MIN_SCORE]


def _store() -> VectorStore:
    s = get_ai_settings()
    if s.store_url.startswith("postgresql"):
        return PgVectorStore(s.store_url, get_embedder(s.embeddings).dim)
    return SqliteVectorStore(s.sqlite_path or "./ai_store.db")


@lru_cache
def get_retriever() -> PolicyRetriever:
    s = get_ai_settings()
    return PolicyRetriever(_store(), get_embedder(s.embeddings), s.policies_dir)
