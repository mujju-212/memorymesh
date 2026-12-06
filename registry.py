"""Workspace/project registry stored in the workspace database (operational tables, not beliefs)."""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Optional

from memorymesh.workspace import Project, WorkspaceError

REGISTRY_SCHEMA_VERSION = 1

_SCHEMA = """
CREATE TABLE IF NOT EXISTS ws_meta(
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ws_projects(
  project_id      TEXT PRIMARY KEY,
  name            TEXT NOT NULL,
  rel_path        TEXT NOT NULL UNIQUE,
  created_at      TEXT NOT NULL,
  last_scan_at    TEXT,
  last_commit     TEXT,
  scanner_version TEXT
);
-- Used from Phase 3 (update). Machine-local: never synced.
CREATE TABLE IF NOT EXISTS ws_file_index(
  project_id      TEXT NOT NULL REFERENCES ws_projects(project_id) ON DELETE CASCADE,
  path            TEXT NOT NULL,
  scanner         TEXT NOT NULL,
  sha256          TEXT NOT NULL,
  size            INTEGER,
  scanner_version TEXT NOT NULL,
  episode_id      TEXT,
  status          TEXT NOT NULL CHECK(status IN ('active','deleted')),
  last_seen_at    TEXT NOT NULL,
  PRIMARY KEY(project_id, path, scanner)
);
CREATE INDEX IF NOT EXISTS idx_ws_file_index_status ON ws_file_index(project_id, status);
-- Phase 3. Machine-local, never synced.
CREATE TABLE IF NOT EXISTS ws_findings(
  project_id    TEXT NOT NULL REFERENCES ws_projects(project_id) ON DELETE CASCADE,
  path          TEXT NOT NULL,
  scanner       TEXT NOT NULL,
  subject_local TEXT NOT NULL,
  predicate     TEXT NOT NULL,
  value         TEXT NOT NULL,
  quote         TEXT NOT NULL,
  line          INTEGER,
  valid_from    TEXT NOT NULL,
  episode_id    TEXT,
  PRIMARY KEY(project_id, path, scanner, subject_local, predicate, value)
);
CREATE TABLE IF NOT EXISTS ws_pending(
  project_id TEXT NOT NULL REFERENCES ws_projects(project_id) ON DELETE CASCADE,
  kind       TEXT NOT NULL,
  ref        TEXT NOT NULL,
  payload    TEXT NOT NULL,
  created_at TEXT NOT NULL,
  PRIMARY KEY(project_id, kind, ref)
);
"""


class RegistryError(WorkspaceError):
    """Registry conflict (duplicate id/path, unknown project, newer schema)."""


@dataclass(frozen=True)
class ProjectEntry:
    project_id: str
    name: str
    rel_path: str
    created_at: str
    last_scan_at: Optional[str]
    last_commit: Optional[str]
    scanner_version: Optional[str]


@dataclass(frozen=True)
class FileEntry:
    project_id: str
    path: str
    scanner: str
    sha256: str
    size: Optional[int]
    scanner_version: str
    episode_id: Optional[str]
    status: str
    last_seen_at: str


@dataclass(frozen=True)
class StoredFinding:
    path: str
    scanner: str
    subject_local: str
    predicate: str
    value: str
    quote: str
    line: Optional[int]
    valid_from: str
    episode_id: Optional[str]


@dataclass(frozen=True)
class PairState:
    """Everything the registry remembers about one (file, scanner) after a successful emit."""

    path: str
    scanner: str
    sha256: str
    size: Optional[int]
    scanner_version: str
    episode_id: Optional[str]
    findings: tuple = ()


@dataclass(frozen=True)
class PendingItem:
    kind: str
    ref: str
    payload: dict
    created_at: str


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _entry(row: sqlite3.Row) -> ProjectEntry:
    return ProjectEntry(
        project_id=row["project_id"],
        name=row["name"],
        rel_path=row["rel_path"],
        created_at=row["created_at"],
        last_scan_at=row["last_scan_at"],
        last_commit=row["last_commit"],
        scanner_version=row["scanner_version"],
    )


@contextmanager
def _connect(db_path: str) -> Iterator[sqlite3.Connection]:
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout=30000")
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        yield conn
    finally:
        conn.close()


@contextmanager
def _tx(conn: sqlite3.Connection) -> Iterator[None]:
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


class ProjectRegistry:
    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)
        self._init_schema()

    def _init_schema(self) -> None:
        with _connect(self.db_path) as conn:
            conn.executescript(_SCHEMA)
            row = conn.execute(
                "SELECT value FROM ws_meta WHERE key='schema_version'"
            ).fetchone()
            if row is None:
                conn.execute(
                    "INSERT OR IGNORE INTO ws_meta(key,value) VALUES('schema_version', ?)",
                    (str(REGISTRY_SCHEMA_VERSION),),
                )
            elif int(row["value"]) > REGISTRY_SCHEMA_VERSION:
                raise RegistryError(
                    f"{self.db_path} has registry schema v{row['value']}, "
                    f"this MemoryMesh supports v{REGISTRY_SCHEMA_VERSION}"
                )

    def register(self, project: Project, *, allow_move: bool = False) -> ProjectEntry:
        with _connect(self.db_path) as conn, _tx(conn):
            by_id = conn.execute(
                "SELECT * FROM ws_projects WHERE project_id=?", (project.project_id,)
            ).fetchone()
            by_path = conn.execute(
                "SELECT * FROM ws_projects WHERE rel_path=?", (project.rel_path,)
            ).fetchone()
            if by_path is not None and by_path["project_id"] != project.project_id:
                raise RegistryError(
                    f"path {project.rel_path!r} is already registered as project "
                    f"{by_path['project_id']!r}"
                )
            if by_id is None:
                conn.execute(
                    "INSERT INTO ws_projects(project_id,name,rel_path,created_at) VALUES(?,?,?,?)",
                    (project.project_id, project.name, project.rel_path, _now()),
                )
            else:
                if by_id["rel_path"] != project.rel_path and not allow_move:
                    raise RegistryError(
                        f"project {project.project_id!r} is registered at {by_id['rel_path']!r}, "
                        f"not {project.rel_path!r}; pass --move if the folder was moved"
                    )
                conn.execute(
                    "UPDATE ws_projects SET name=?, rel_path=? WHERE project_id=?",
                    (project.name, project.rel_path, project.project_id),
                )
            row = conn.execute(
                "SELECT * FROM ws_projects WHERE project_id=?", (project.project_id,)
            ).fetchone()
            entry = _entry(row)
        return entry

    def list_projects(self) -> list[ProjectEntry]:
        with _connect(self.db_path) as conn:
            rows = conn.execute("SELECT * FROM ws_projects ORDER BY project_id").fetchall()
            return [_entry(r) for r in rows]

    def get(self, project_id: str) -> Optional[ProjectEntry]:
        with _connect(self.db_path) as conn:
            row = conn.execute(
                "SELECT * FROM ws_projects WHERE project_id=?", (project_id,)
            ).fetchone()
            return _entry(row) if row else None

    def remove(self, project_id: str) -> bool:
        """Remove the registry row (and file_index rows). Memory events are immutable and stay."""
        with _connect(self.db_path) as conn, _tx(conn):
            cur = conn.execute("DELETE FROM ws_projects WHERE project_id=?", (project_id,))
            return cur.rowcount > 0

    def mark_scanned(
        self, project_id: str, *, commit: Optional[str], scanner_version: str
    ) -> None:
        with _connect(self.db_path) as conn, _tx(conn):
            cur = conn.execute(
                "UPDATE ws_projects SET last_scan_at=?, last_commit=?, scanner_version=? "
                "WHERE project_id=?",
                (_now(), commit, scanner_version, project_id),
            )
            if cur.rowcount == 0:
                raise RegistryError(f"unknown project {project_id!r}")

    def upsert_files(self, project_id: str, rows: list[dict]) -> None:
        """rows: dicts with path, scanner, sha256, size, scanner_version, episode_id."""
        if not rows:
            return
        now = _now()
        with _connect(self.db_path) as conn, _tx(conn):
            for r in rows:
                conn.execute(
                    "INSERT INTO ws_file_index(project_id,path,scanner,sha256,size,scanner_version,"
                    "episode_id,status,last_seen_at) VALUES(?,?,?,?,?,?,?,'active',?) "
                    "ON CONFLICT(project_id,path,scanner) DO UPDATE SET sha256=excluded.sha256,"
                    "size=excluded.size,scanner_version=excluded.scanner_version,"
                    "episode_id=excluded.episode_id,status='active',last_seen_at=excluded.last_seen_at",
                    (
                        project_id,
                        r["path"],
                        r["scanner"],
                        r["sha256"],
                        r.get("size"),
                        r["scanner_version"],
                        r.get("episode_id"),
                        now,
                    ),
                )

    def list_files(self, project_id: str, *, status: Optional[str] = None) -> list[FileEntry]:
        sql, args = "SELECT * FROM ws_file_index WHERE project_id=?", [project_id]
        if status:
            sql += " AND status=?"
            args.append(status)
        with _connect(self.db_path) as conn:
            rows = conn.execute(sql + " ORDER BY path, scanner", args).fetchall()
            return [FileEntry(**{k: r[k] for k in r.keys()}) for r in rows]

    # ---------------------------------------------------------------- findings
    def get_findings(self, project_id: str) -> dict[tuple[str, str], list[StoredFinding]]:
        """Return {(path, scanner): [StoredFinding, ...]}."""
        with _connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT * FROM ws_findings WHERE project_id=? "
                "ORDER BY path, scanner, subject_local, predicate, value",
                (project_id,),
            ).fetchall()
        out: dict[tuple[str, str], list[StoredFinding]] = {}
        for r in rows:
            data = {k: r[k] for k in r.keys() if k != "project_id"}
            out.setdefault((r["path"], r["scanner"]), []).append(StoredFinding(**data))
        return out

    def commit_pairs(self, project_id: str, states: list[PairState]) -> None:
        """Replace ws_findings + ws_file_index rows for each PairState atomically."""
        if not states:
            return
        now = _now()
        with _connect(self.db_path) as conn, _tx(conn):
            for s in states:
                conn.execute(
                    "DELETE FROM ws_findings WHERE project_id=? AND path=? AND scanner=?",
                    (project_id, s.path, s.scanner),
                )
                conn.executemany(
                    "INSERT OR REPLACE INTO ws_findings(project_id,path,scanner,subject_local,"
                    "predicate,value,quote,line,valid_from,episode_id) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    [
                        (
                            project_id,
                            f.path,
                            f.scanner,
                            f.subject_local,
                            f.predicate,
                            f.value,
                            f.quote,
                            f.line,
                            f.valid_from,
                            f.episode_id,
                        )
                        for f in s.findings
                    ],
                )
                conn.execute(
                    "INSERT INTO ws_file_index(project_id,path,scanner,sha256,size,scanner_version,"
                    "episode_id,status,last_seen_at) VALUES(?,?,?,?,?,?,?,'active',?) "
                    "ON CONFLICT(project_id,path,scanner) DO UPDATE SET sha256=excluded.sha256,"
                    "size=excluded.size,scanner_version=excluded.scanner_version,"
                    "episode_id=excluded.episode_id,status='active',last_seen_at=excluded.last_seen_at",
                    (
                        project_id,
                        s.path,
                        s.scanner,
                        s.sha256,
                        s.size,
                        s.scanner_version,
                        s.episode_id,
                        now,
                    ),
                )

    def mark_pairs_deleted(self, project_id: str, pairs: list[tuple[str, str]]) -> None:
        """Drop findings for removed (path, scanner) pairs and mark index rows deleted."""
        if not pairs:
            return
        now = _now()
        with _connect(self.db_path) as conn, _tx(conn):
            for path, scanner in pairs:
                conn.execute(
                    "DELETE FROM ws_findings WHERE project_id=? AND path=? AND scanner=?",
                    (project_id, path, scanner),
                )
                conn.execute(
                    "UPDATE ws_file_index SET status='deleted', last_seen_at=? "
                    "WHERE project_id=? AND path=? AND scanner=?",
                    (now, project_id, path, scanner),
                )

    # ----------------------------------------------------------------- pending
    def add_pending(self, project_id: str, items: list[tuple[str, str, dict]]) -> None:
        """Queue [(kind, ref, payload_dict)]. Same (kind, ref) replaces earlier item."""
        if not items:
            return
        now = _now()
        with _connect(self.db_path) as conn, _tx(conn):
            for kind, ref, payload in items:
                conn.execute(
                    "INSERT OR REPLACE INTO ws_pending(project_id,kind,ref,payload,created_at) "
                    "VALUES(?,?,?,?,?)",
                    (project_id, kind, ref, json.dumps(payload, sort_keys=True), now),
                )

    def list_pending(self, project_id: str) -> list[PendingItem]:
        with _connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT * FROM ws_pending WHERE project_id=? ORDER BY created_at, kind, ref",
                (project_id,),
            ).fetchall()
        return [
            PendingItem(r["kind"], r["ref"], json.loads(r["payload"]), r["created_at"])
            for r in rows
        ]

    def ack_pending(self, project_id: str, refs: Optional[list[str]] = None) -> int:
        """Remove pending items (all when refs is None). Returns count removed."""
        with _connect(self.db_path) as conn, _tx(conn):
            if refs is None:
                return conn.execute(
                    "DELETE FROM ws_pending WHERE project_id=?", (project_id,)
                ).rowcount
            return sum(
                conn.execute(
                    "DELETE FROM ws_pending WHERE project_id=? AND ref=?",
                    (project_id, r),
                ).rowcount
                for r in refs
            )

    # -------------------------------------------------------------------- meta
    def get_meta(self, key: str) -> Optional[str]:
        with _connect(self.db_path) as conn:
            row = conn.execute("SELECT value FROM ws_meta WHERE key=?", (key,)).fetchone()
            return row["value"] if row else None

    def set_meta(self, key: str, value: str) -> None:
        with _connect(self.db_path) as conn, _tx(conn):
            conn.execute(
                "INSERT INTO ws_meta(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )
