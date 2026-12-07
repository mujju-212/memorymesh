import sqlite3

import pytest

from memorymesh.registry import ProjectRegistry, RegistryError, _connect
from memorymesh.workspace import Project


def P(pid="api", rel="api", name="API"):
    return Project(pid, name, rel)


def test_register_and_list(tmp_path):
    reg = ProjectRegistry(tmp_path / "m.db")
    reg.register(P())
    [entry] = reg.list_projects()
    assert entry.project_id == "api" and entry.last_scan_at is None


def test_register_is_idempotent_and_updates_name(tmp_path):
    reg = ProjectRegistry(tmp_path / "m.db")
    reg.register(P())
    reg.register(P(name="Renamed"))
    assert [e.name for e in reg.list_projects()] == ["Renamed"]


def test_path_collision_with_other_id_rejected(tmp_path):
    reg = ProjectRegistry(tmp_path / "m.db")
    reg.register(P("api", "svc"))
    with pytest.raises(RegistryError):
        reg.register(P("web", "svc"))


def test_id_moves_only_with_allow_move(tmp_path):
    reg = ProjectRegistry(tmp_path / "m.db")
    reg.register(P("api", "api"))
    with pytest.raises(RegistryError):
        reg.register(P("api", "services/api"))
    reg.register(P("api", "services/api"), allow_move=True)
    assert reg.get("api").rel_path == "services/api"


def test_remove_and_cascade_file_index(tmp_path):
    db = tmp_path / "m.db"
    reg = ProjectRegistry(db)
    reg.register(P())
    with _connect(str(db)) as conn:
        conn.execute(
            "INSERT INTO ws_file_index VALUES('api','pyproject.toml','pyproject','abc',1,'1',NULL,'active','t')"
        )
    assert reg.remove("api") is True
    assert reg.remove("api") is False
    with _connect(str(db)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM ws_file_index").fetchone()[0] == 0


def test_schema_init_idempotent(tmp_path):
    ProjectRegistry(tmp_path / "m.db")
    ProjectRegistry(tmp_path / "m.db")


def test_newer_schema_refused(tmp_path):
    db = tmp_path / "m.db"
    ProjectRegistry(db)
    with _connect(str(db)) as conn:
        conn.execute("UPDATE ws_meta SET value='99' WHERE key='schema_version'")
    with pytest.raises(RegistryError):
        ProjectRegistry(db)


def test_coexists_with_existing_tables(tmp_path):
    db = tmp_path / "m.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE events(id TEXT)")
    conn.execute("INSERT INTO events VALUES('e1')")
    conn.commit()
    conn.close()
    reg = ProjectRegistry(db)
    reg.register(P())
    check = sqlite3.connect(db)
    assert check.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 1
    check.close()


def test_mark_scanned(tmp_path):
    reg = ProjectRegistry(tmp_path / "m.db")
    reg.register(P())
    reg.mark_scanned("api", commit="abc123", scanner_version="1")
    e = reg.get("api")
    assert (e.last_commit, e.scanner_version) == ("abc123", "1") and e.last_scan_at
    with pytest.raises(RegistryError):
        reg.mark_scanned("nope", commit=None, scanner_version="1")
