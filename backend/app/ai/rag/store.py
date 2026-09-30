"""Vector store for policy chunks. Deliberately separate from the LeaveDesk (MySQL) database.

- SqliteVectorStore: default; a local SQLite file, exact cosine search in Python (the corpus is small).
- PgVectorStore: PostgreSQL + pgvector (`AI_STORE_URL=postgresql://...`), similarity search in SQL.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Protocol

from .documents import ALL, Chunk, PolicyDoc
from .embeddings import cosine

_DOC_COLS = ("id", "title", "body", "version", "effective", "countries", "leave_types", "owner", "source")


class VectorStore(Protocol):
    def list_docs(self) -> list[PolicyDoc]: ...
    def get_doc(self, doc_id: str) -> PolicyDoc | None: ...
    def upsert_doc(self, doc: PolicyDoc) -> None: ...
    def delete_doc(self, doc_id: str) -> None: ...
    def replace_chunks(self, chunks: list[Chunk], vectors: list[list[float]]) -> None: ...
    def chunks(self, country: str | None) -> list[Chunk]: ...
    def vector_search(self, vector: list[float], country: str | None, k: int) -> list[tuple[Chunk, float]]: ...
    def get_meta(self, key: str) -> str | None: ...
    def set_meta(self, key: str, value: str) -> None: ...


def _doc_from_row(row) -> PolicyDoc:
    d = dict(zip(_DOC_COLS, row))
    d["countries"] = json.loads(d["countries"]) if isinstance(d["countries"], str) else d["countries"]
    d["leave_types"] = json.loads(d["leave_types"]) if isinstance(d["leave_types"], str) else d["leave_types"]
    return PolicyDoc(**d)


def _chunk_from(d: dict) -> Chunk:
    for k in ("countries", "leave_types"):
        if isinstance(d[k], str):
            d[k] = json.loads(d[k])
    return Chunk(**{k: d[k] for k in Chunk.__dataclass_fields__})


class SqliteVectorStore:
    def __init__(self, path: str):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._path = path
        self._lock = threading.Lock()
        self._cache: list[tuple[Chunk, list[float]]] | None = None
        with self._conn() as c:
            c.executescript(
                """
                CREATE TABLE IF NOT EXISTS ai_policy_docs (
                    id TEXT PRIMARY KEY, title TEXT, body TEXT, version TEXT, effective TEXT,
                    countries TEXT, leave_types TEXT, owner TEXT, source TEXT,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP);
                CREATE TABLE IF NOT EXISTS ai_policy_chunks (
                    id TEXT PRIMARY KEY, doc_id TEXT, doc_title TEXT, section TEXT, heading TEXT, path TEXT,
                    text TEXT, countries TEXT, leave_types TEXT, embedding TEXT);
                CREATE TABLE IF NOT EXISTS ai_meta (key TEXT PRIMARY KEY, value TEXT);
                """
            )

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._path, timeout=30, check_same_thread=False)
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def list_docs(self) -> list[PolicyDoc]:
        with self._conn() as c:
            return [_doc_from_row(r) for r in c.execute(f"SELECT {', '.join(_DOC_COLS)} FROM ai_policy_docs ORDER BY title")]

    def get_doc(self, doc_id: str) -> PolicyDoc | None:
        with self._conn() as c:
            row = c.execute(f"SELECT {', '.join(_DOC_COLS)} FROM ai_policy_docs WHERE id = ?", (doc_id,)).fetchone()
        return _doc_from_row(row) if row else None

    def upsert_doc(self, doc: PolicyDoc) -> None:
        values = (doc.id, doc.title, doc.body, doc.version, doc.effective, json.dumps(doc.countries), json.dumps(doc.leave_types), doc.owner, doc.source)
        with self._conn() as c:
            c.execute(
                f"INSERT INTO ai_policy_docs ({', '.join(_DOC_COLS)}) VALUES (?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET title=excluded.title, body=excluded.body, version=excluded.version, "
                "effective=excluded.effective, countries=excluded.countries, leave_types=excluded.leave_types, "
                "owner=excluded.owner, source=excluded.source, updated_at=CURRENT_TIMESTAMP",
                values,
            )

    def delete_doc(self, doc_id: str) -> None:
        with self._conn() as c:
            c.execute("DELETE FROM ai_policy_docs WHERE id = ?", (doc_id,))

    def replace_chunks(self, chunks: list[Chunk], vectors: list[list[float]]) -> None:
        with self._lock, self._conn() as c:
            c.execute("DELETE FROM ai_policy_chunks")
            c.executemany(
                "INSERT INTO ai_policy_chunks VALUES (?,?,?,?,?,?,?,?,?,?)",
                [
                    (ch.id, ch.doc_id, ch.doc_title, ch.section, ch.heading, ch.path, ch.text, json.dumps(ch.countries), json.dumps(ch.leave_types), json.dumps(v))
                    for ch, v in zip(chunks, vectors)
                ],
            )
            self._cache = None

    def _all(self) -> list[tuple[Chunk, list[float]]]:
        with self._lock:
            if self._cache is None:
                with self._conn() as c:
                    c.row_factory = sqlite3.Row
                    rows = c.execute("SELECT * FROM ai_policy_chunks").fetchall()
                self._cache = [(_chunk_from(dict(r)), json.loads(r["embedding"])) for r in rows]
            return self._cache

    def chunks(self, country: str | None) -> list[Chunk]:
        return [ch for ch, _ in self._all() if ch.applies_to(country)]

    def vector_search(self, vector: list[float], country: str | None, k: int) -> list[tuple[Chunk, float]]:
        scored = [(ch, cosine(vector, v)) for ch, v in self._all() if ch.applies_to(country)]
        return sorted(scored, key=lambda x: -x[1])[:k]

    def get_meta(self, key: str) -> str | None:
        with self._conn() as c:
            row = c.execute("SELECT value FROM ai_meta WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def set_meta(self, key: str, value: str) -> None:
        with self._conn() as c:
            c.execute("INSERT INTO ai_meta VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))


class PgVectorStore:
    """PostgreSQL + pgvector. Requires `pip install "psycopg[binary]"` and the `vector` extension."""

    def __init__(self, url: str, dim: int):
        import psycopg  # optional dependency

        self._psycopg = psycopg
        self._url = url.replace("postgresql+psycopg://", "postgresql://")
        self._dim = dim
        with self._conn() as c:
            c.execute("CREATE EXTENSION IF NOT EXISTS vector")
            c.execute(
                "CREATE TABLE IF NOT EXISTS ai_policy_docs (id TEXT PRIMARY KEY, title TEXT, body TEXT, version TEXT, "
                "effective TEXT, countries JSONB, leave_types JSONB, owner TEXT, source TEXT, updated_at TIMESTAMPTZ DEFAULT now())"
            )
            c.execute(
                f"CREATE TABLE IF NOT EXISTS ai_policy_chunks (id TEXT PRIMARY KEY, doc_id TEXT, doc_title TEXT, section TEXT, "
                f"heading TEXT, path TEXT, text TEXT, countries JSONB, leave_types JSONB, embedding vector({dim}))"
            )
            c.execute("CREATE TABLE IF NOT EXISTS ai_meta (key TEXT PRIMARY KEY, value TEXT)")

    def _conn(self):
        return self._psycopg.connect(self._url, autocommit=True)

    @staticmethod
    def _vec(v: list[float]) -> str:
        return "[" + ",".join(f"{x:.6f}" for x in v) + "]"

    def list_docs(self) -> list[PolicyDoc]:
        with self._conn() as c:
            return [_doc_from_row(r) for r in c.execute(f"SELECT {', '.join(_DOC_COLS)} FROM ai_policy_docs ORDER BY title")]

    def get_doc(self, doc_id: str) -> PolicyDoc | None:
        with self._conn() as c:
            row = c.execute(f"SELECT {', '.join(_DOC_COLS)} FROM ai_policy_docs WHERE id = %s", (doc_id,)).fetchone()
        return _doc_from_row(row) if row else None

    def upsert_doc(self, doc: PolicyDoc) -> None:
        with self._conn() as c:
            c.execute(
                f"INSERT INTO ai_policy_docs ({', '.join(_DOC_COLS)}) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) "
                "ON CONFLICT (id) DO UPDATE SET title=EXCLUDED.title, body=EXCLUDED.body, version=EXCLUDED.version, "
                "effective=EXCLUDED.effective, countries=EXCLUDED.countries, leave_types=EXCLUDED.leave_types, "
                "owner=EXCLUDED.owner, source=EXCLUDED.source, updated_at=now()",
                (doc.id, doc.title, doc.body, doc.version, doc.effective, json.dumps(doc.countries), json.dumps(doc.leave_types), doc.owner, doc.source),
            )

    def delete_doc(self, doc_id: str) -> None:
        with self._conn() as c:
            c.execute("DELETE FROM ai_policy_docs WHERE id = %s", (doc_id,))

    def replace_chunks(self, chunks: list[Chunk], vectors: list[list[float]]) -> None:
        with self._conn() as c, c.transaction():
            c.execute("DELETE FROM ai_policy_chunks")
            with c.cursor() as cur:
                cur.executemany(
                    "INSERT INTO ai_policy_chunks VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::vector)",
                    [
                        (ch.id, ch.doc_id, ch.doc_title, ch.section, ch.heading, ch.path, ch.text, json.dumps(ch.countries), json.dumps(ch.leave_types), self._vec(v))
                        for ch, v in zip(chunks, vectors)
                    ],
                )

    _CHUNK_SELECT = "SELECT id, doc_id, doc_title, section, heading, path, text, countries, leave_types FROM ai_policy_chunks"

    def _rows_to_chunks(self, rows) -> list[Chunk]:
        keys = ("id", "doc_id", "doc_title", "section", "heading", "path", "text", "countries", "leave_types")
        return [_chunk_from(dict(zip(keys, r))) for r in rows]

    def chunks(self, country: str | None) -> list[Chunk]:
        with self._conn() as c:
            rows = c.execute(self._CHUNK_SELECT + " WHERE countries ?| %s", ([ALL, (country or ALL).upper()],)).fetchall()
        return self._rows_to_chunks(rows)

    def vector_search(self, vector: list[float], country: str | None, k: int) -> list[tuple[Chunk, float]]:
        q = self._vec(vector)
        with self._conn() as c:
            rows = c.execute(
                self._CHUNK_SELECT.replace("SELECT id,", "SELECT 1 - (embedding <=> %s::vector) AS score, id,")
                + " WHERE countries ?| %s ORDER BY embedding <=> %s::vector LIMIT %s",
                (q, [ALL, (country or ALL).upper()], q, k),
            ).fetchall()
        return list(zip(self._rows_to_chunks([r[1:] for r in rows]), [float(r[0]) for r in rows]))

    def get_meta(self, key: str) -> str | None:
        with self._conn() as c:
            row = c.execute("SELECT value FROM ai_meta WHERE key = %s", (key,)).fetchone()
        return row[0] if row else None

    def set_meta(self, key: str, value: str) -> None:
        with self._conn() as c:
            c.execute("INSERT INTO ai_meta VALUES (%s, %s) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", (key, value))
