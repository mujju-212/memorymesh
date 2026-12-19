"""Rebuildable ws_claim_vec index, brute-force cosine search, and RRF fusion."""
from __future__ import annotations

import array
import hashlib
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Iterator, Sequence

from memorymesh.core.engine import MemoryMesh
from memorymesh.scope_sql import scope_sql, subject_visible
from memorymesh.search.embeddings import Embedder, default_embedder

_VEC_SCHEMA = """
CREATE TABLE IF NOT EXISTS ws_claim_vec (
    fact_id     TEXT PRIMARY KEY,
    entity_id   TEXT NOT NULL,
    model       TEXT NOT NULL,
    dim         INTEGER NOT NULL,
    text_sha256 TEXT NOT NULL,
    vec         BLOB NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ws_claim_vec_entity ON ws_claim_vec(entity_id);
"""

_INDEXABLE_STATUSES = {"ACTIVE", "SUSPECT", "DISPUTED"}


@contextmanager
def _connect(db_path: str | Path) -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(str(db_path), timeout=30.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout=30000")
        conn.execute("PRAGMA journal_mode=WAL")
        yield conn
    finally:
        conn.close()


def _pack(vec: Sequence[float]) -> bytes:
    return array.array("f", vec).tobytes()


def _unpack(blob: bytes) -> array.array:
    arr = array.array("f")
    arr.frombytes(blob)
    return arr


def _dot(a: Sequence[float], b: Sequence[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


def _fact_text(fact: dict, quote: str = "", source_id: str = "") -> str:
    """Build Anthropic-style contextual chunk text combining entity, source, date, scope, and verbatim quote."""
    ctx = " ".join(f"{k}={v}" for k, v in sorted((fact.get("context") or {}).items()))
    vf = str(fact.get("valid_from") or "")[:10]
    header_parts = [f"Entity: {fact['entity_id']}"]
    if source_id:
        header_parts.append(f"Source: {source_id}")
    if vf:
        header_parts.append(f"Date: {vf}")
    if ctx:
        header_parts.append(f"Scope: {ctx}")
    header = " | ".join(header_parts)
    pred = str(fact["predicate"]).replace("_", " ")
    base = f"[{header}] {pred} = {fact['value']}"
    if quote:
        base += f" — Quote: {quote}"
    return base.strip()


def rrf_fuse(rankings: Sequence[Sequence[str]], *, k: int = 60, limit: int = 30) -> list[tuple[str, float]]:
    """Reciprocal Rank Fusion over multiple ordered ID lists."""
    scores: dict[str, float] = {}
    for ranking in rankings:
        for rank, item_id in enumerate(ranking, start=1):
            scores[item_id] = scores.get(item_id, 0.0) + 1.0 / (k + rank)
    return sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]


class VectorIndex:
    """Rebuildable vector table storing L2-normalized float32 embeddings per fact."""

    def __init__(self, db_path: str | Path, embedder: Embedder | None = None) -> None:
        self.db_path = str(db_path)
        self.embedder = embedder or default_embedder(prefer_onnx=True)
        with _connect(self.db_path) as conn:
            conn.executescript(_VEC_SCHEMA)

    def has_vectors(self) -> bool:
        """Return True if ws_claim_vec contains at least one vector row."""
        with _connect(self.db_path) as conn:
            return bool(conn.execute("SELECT 1 FROM ws_claim_vec LIMIT 1").fetchone())

    def sync_from_facts(self, facts: Iterable[dict], *, store: object | None = None) -> dict[str, int]:
        """Incrementally embed new/changed indexable facts (with contextual quote headers) and prune inactive ones."""
        indexable = [f for f in facts if f.get("status") in _INDEXABLE_STATUSES]
        events_by_id: dict[str, Any] = {}
        blobs_by_hash: dict[str, str] = {}
        if store is not None:
            missing_quote_ids = [str(f["fact_id"]) for f in indexable if not f.get("quote")]
            if missing_quote_ids:
                try:
                    if hasattr(store, "get_events_by_ids"):
                        events_by_id = store.get_events_by_ids(missing_quote_ids)  # type: ignore[attr-defined]
                    else:
                        for fid in missing_quote_ids:
                            ev = store.get_event(fid)  # type: ignore[attr-defined]
                            if ev is not None:
                                events_by_id[fid] = ev
                    q_shas = [
                        str(ev.payload["quote_sha256"])
                        for ev in events_by_id.values()
                        if ev.payload.get("quote_sha256")
                    ]
                    if q_shas:
                        if hasattr(store, "get_blobs_by_hashes"):
                            blobs_by_hash = store.get_blobs_by_hashes(q_shas)  # type: ignore[attr-defined]
                        else:
                            for sha in dict.fromkeys(q_shas):
                                content = store.get_blob(sha)  # type: ignore[attr-defined]
                                if content is not None:
                                    blobs_by_hash[sha] = content
                except Exception:
                    events_by_id = {}
                    blobs_by_hash = {}

        live: dict[str, tuple[str, str, str]] = {}
        for f in indexable:
            quote = str(f.get("quote") or "")
            source_id = str(f.get("source_id") or "")
            if not quote and store is not None:
                ev = events_by_id.get(str(f["fact_id"]))
                if ev is not None:
                    q_sha = ev.payload.get("quote_sha256")
                    if q_sha:
                        quote = blobs_by_hash.get(str(q_sha), "")
                    source_id = source_id or str(ev.payload.get("source_id") or "")
            txt = _fact_text(f, quote=quote, source_id=source_id)
            sha = hashlib.sha256(txt.encode("utf-8")).hexdigest()
            live[str(f["fact_id"])] = (str(f["entity_id"]), txt, sha)

        with _connect(self.db_path) as conn:
            existing = {
                str(r["fact_id"]): (str(r["model"]), str(r["text_sha256"]))
                for r in conn.execute("SELECT fact_id, model, text_sha256 FROM ws_claim_vec").fetchall()
            }

        to_embed: list[tuple[str, str, str, str]] = []
        for fid, (ent, txt, sha) in live.items():
            prev = existing.get(fid)
            if prev is None or prev != (self.embedder.model_name, sha):
                to_embed.append((fid, ent, txt, sha))

        stale_ids = [fid for fid in existing if fid not in live]
        vectors = self.embedder.embed([t[2] for t in to_embed]) if to_embed else []
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")

        with _connect(self.db_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                if stale_ids:
                    for i in range(0, len(stale_ids), 500):
                        chunk = stale_ids[i : i + 500]
                        ph = ",".join("?" for _ in chunk)
                        conn.execute(f"DELETE FROM ws_claim_vec WHERE fact_id IN ({ph})", chunk)
                if to_embed:
                    conn.executemany(
                        "INSERT OR REPLACE INTO ws_claim_vec(fact_id,entity_id,model,dim,text_sha256,vec,updated_at) "
                        "VALUES(?,?,?,?,?,?,?)",
                        [
                            (fid, ent, self.embedder.model_name, self.embedder.dim, sha, _pack(vec), now_iso)
                            for (fid, ent, _, sha), vec in zip(to_embed, vectors)
                        ],
                    )
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise

        return {"embedded": len(to_embed), "pruned": len(stale_ids), "total": len(live)}

    def sync_partition(self, partition_facts: Sequence[dict], *, store: object | None = None) -> dict[str, int]:
        """Incrementally sync only the facts belonging to one (entity, predicate) partition."""
        live: dict[str, tuple[str, str, str]] = {}
        dead_ids: list[str] = []
        for f in partition_facts:
            fid = str(f["fact_id"])
            if f.get("status") not in _INDEXABLE_STATUSES:
                dead_ids.append(fid)
                continue
            quote = str(f.get("quote") or "")
            source_id = str(f.get("source_id") or "")
            if store is not None and not quote:
                try:
                    ev = store.get_event(fid)  # type: ignore[attr-defined]
                    if ev is not None:
                        q_sha = ev.payload.get("quote_sha256")
                        if q_sha:
                            quote = store.get_blob(q_sha) or ""  # type: ignore[attr-defined]
                        source_id = source_id or str(ev.payload.get("source_id") or "")
                except Exception:
                    pass
            txt = _fact_text(f, quote=quote, source_id=source_id)
            sha = hashlib.sha256(txt.encode("utf-8")).hexdigest()
            live[fid] = (str(f["entity_id"]), txt, sha)

        if not live and not dead_ids:
            return {"embedded": 0, "pruned": 0, "total": 0}

        with _connect(self.db_path) as conn:
            existing: dict[str, tuple[str, str]] = {}
            if live:
                lids = list(live.keys())
                for i in range(0, len(lids), 500):
                    chunk = lids[i : i + 500]
                    ph = ",".join("?" for _ in chunk)
                    for r in conn.execute(
                        f"SELECT fact_id, model, text_sha256 FROM ws_claim_vec WHERE fact_id IN ({ph})",
                        chunk,
                    ).fetchall():
                        existing[str(r["fact_id"])] = (str(r["model"]), str(r["text_sha256"]))
            to_embed = [
                (fid, ent, txt, sha)
                for fid, (ent, txt, sha) in live.items()
                if existing.get(fid) != (self.embedder.model_name, sha)
            ]
            vectors = self.embedder.embed([t[2] for t in to_embed]) if to_embed else []
            now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
            conn.execute("BEGIN IMMEDIATE")
            try:
                if dead_ids:
                    for i in range(0, len(dead_ids), 500):
                        chunk = dead_ids[i : i + 500]
                        ph = ",".join("?" for _ in chunk)
                        conn.execute(f"DELETE FROM ws_claim_vec WHERE fact_id IN ({ph})", chunk)
                if to_embed:
                    conn.executemany(
                        "INSERT OR REPLACE INTO ws_claim_vec(fact_id,entity_id,model,dim,text_sha256,vec,updated_at) "
                        "VALUES(?,?,?,?,?,?,?)",
                        [
                            (fid, ent, self.embedder.model_name, self.embedder.dim, sha, _pack(vec), now_iso)
                            for (fid, ent, _, sha), vec in zip(to_embed, vectors)
                        ],
                    )
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        return {"embedded": len(to_embed), "pruned": len(dead_ids), "total": len(live)}

    def search(
        self,
        query: str,
        *,
        limit: int = 30,
        scope_filter: tuple[str, str | None, str] | None = None,
    ) -> list[tuple[str, float]]:
        """Brute-force cosine similarity search (fast up to ~50k facts)."""
        if not query or not query.strip():
            return []
        q_vec = self.embedder.embed([query])[0]
        with _connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT fact_id, entity_id, vec FROM ws_claim_vec WHERE model=?",
                (self.embedder.model_name,),
            ).fetchall()

        scored: list[tuple[str, float]] = []
        for r in rows:
            ent = str(r["entity_id"])
            if scope_filter and not subject_visible(ent, *scope_filter):
                continue
            score = _dot(q_vec, _unpack(r["vec"]))
            if score > 0.0:
                scored.append((str(r["fact_id"]), float(score)))
        scored.sort(key=lambda kv: (-kv[1], kv[0]))
        return scored[:limit]


def hybrid_search(
    mesh: MemoryMesh,
    vec_index: VectorIndex,
    query: str,
    *,
    limit: int = 20,
    scope_filter: tuple[str, str | None, str] | None = None,
    extra_fact_ids: Sequence[str] = (),
) -> list[dict]:
    """Fuse FTS5 keyword hits, vector similarity hits, and optional code-graph hits via RRF."""
    sw = (
        scope_sql(scope_filter[0], scope_filter[1], scope=scope_filter[2], column="f.entity_id")
        if scope_filter and scope_filter[2] != "all"
        else None
    )
    fts_raw = (
        mesh.store.search_fts(query, limit=limit * 3, scope_where=sw)
        if sw is not None
        else mesh.store.search_fts(query, limit=limit * 3)
    )
    vec_hits = [fid for fid, _ in vec_index.search(query, limit=limit * 3, scope_filter=scope_filter)]

    rankings: list[Sequence[str]] = [fts_raw, vec_hits]
    if extra_fact_ids:
        rankings.append(list(extra_fact_ids))

    from memorymesh.core.retrieval import is_fact_expired

    fused = rrf_fuse(rankings, k=60, limit=limit * 2)
    out: list[dict] = []
    for fid, score in fused:
        fact = mesh.store.get_fact(fid)
        if fact is None or fact.get("status") not in _INDEXABLE_STATUSES:
            continue
        if is_fact_expired(fact):
            continue
        if scope_filter and not subject_visible(str(fact["entity_id"]), *scope_filter):
            continue
        out.append({**fact, "rrf_score": round(score, 6)})
        if len(out) >= limit:
            break
    return out
