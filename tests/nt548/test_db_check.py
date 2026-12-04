"""ops/nt548/db_check.py, db_backup.py, db_rehearsal.py: database checks, backups and the fault drill.

The pure parts run everywhere; the drill needs a throwaway Postgres superuser in NT548_PG_ADMIN_URL (workflow nt548-db)
and pg_dump / pg_restore, directly or through NT548_PG_PREFIX ("docker run --rm -i --network host postgres:16")."""

import datetime as dt
import importlib.util
import os
import sys
from pathlib import Path

import pytest

pytest.importorskip("psycopg")

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "ops/nt548"))
sys.path.insert(0, str(ROOT / "src"))


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / f"ops/nt548/{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


check = load("db_check")
backup = load("db_backup")


def test_expected_objects_follow_the_applied_migrations_in_order():
    files = {
        "001_a": "CREATE EXTENSION IF NOT EXISTS citext;\nCREATE TABLE users (id int);\nCREATE TABLE IF NOT EXISTS old (x int);",
        "002_b": "-- CREATE TABLE commented (x int);\nDROP TABLE IF EXISTS old;\nCREATE TABLE trips (id int);",
        "003_c": "CREATE TABLE later (id int);",
    }
    tables, exts = check.expected_objects(files, {"001_a", "002_b"})
    assert tables == {"users", "trips"} and exts == {"citext"}
    assert check.expected_objects(files, {"001_a"})[0] == {"users", "old"}


def test_expected_objects_of_the_repo_migrations():
    tables, exts = check.expected_objects(check.migration_files(), set(check.migration_files()))
    assert {"users", "journeys", "trips", "trip_stops", "notifications"} <= tables and "citext" in exts


def test_orphan_query_joins_every_column_of_the_key():
    from psycopg import sql
    q = check.orphan_query({"child": "trip_stops", "parent": "trips", "child_cols": ["trip_id"], "parent_cols": ["id"]})
    assert isinstance(q, sql.Composed)
    two = check.orphan_query({"child": "a", "parent": "b", "child_cols": ["x", "y"], "parent_cols": ["p", "q"]})
    parts = repr(two)
    assert "'x'" in parts and "'q'" in parts and "NOT EXISTS" in parts


def test_worst_report_and_metrics():
    f = [check.finding("missing", "pending migrations", "fail", "009", "db_check --fix", 1),
         check.finding("broken", "journeys pinned to a release no longer served", "unknown", "no --releases given"),
         check.finding("health", "connections in use", "warn", "90 / 100", "look", 90.0),
         check.finding("health", "database size", "ok", "8 MB", "", 8.0)]
    assert check.worst(f) == "fail" and check.worst(f[1:]) == "warn" and check.worst(f[1:2]) == "ok"
    text = check.report(f, ["009_x"])
    assert "| missing | pending migrations | FAIL | 009 | db_check --fix |" in text and "--fix applied: 009_x" in text
    m = check.metrics(f)
    assert m["DbCheckFailures"] == 1 and m["DbCheckWarnings"] == 1 and m["DbPendingMigrations"] == 1
    assert m["DbConnectionsPct"] == 90 and m["DbSizeMB"] == 8 and m["DbOrphanRows"] == 0


def test_store_keeps_the_newest_and_reports_age(tmp_path, monkeypatch):
    store = backup.Store(str(tmp_path / "dumps"))
    t0 = dt.datetime(2026, 12, 4, 1, 0, tzinfo=backup.UTC)

    def fake_pg(prefix, tool, *args, stdin=None, stdout=None):
        stdout.write(b"PGDMP fake dump " + args[-1].encode())
    monkeypatch.setattr(backup, "pg", fake_pg)
    for h in range(4):
        r = backup.backup("postgresql://u:p@h:5432/tg", store, keep=3, now=t0 + dt.timedelta(hours=h))
    assert r["name"] == "tg-20261204T040000Z.dump" and r["kept"] == 3 and r["pruned"] == ["tg-20261204T010000Z.dump"]
    assert store.names() == [f"tg-20261204T0{h}0000Z.dump" for h in (2, 3, 4)]
    assert backup.age_hours(store, now=t0 + dt.timedelta(hours=6, minutes=30)) == 3.5
    assert backup.age_hours(backup.Store(str(tmp_path / "empty"))) is None


def test_a_damaged_dump_is_refused(tmp_path, monkeypatch):
    store = backup.Store(str(tmp_path / "dumps"))
    monkeypatch.setattr(backup, "pg", lambda *a, stdout=None, **k: stdout.write(b"PGDMP"))
    name = backup.backup("postgresql://u:p@h/tg", store, keep=2)["name"]
    (tmp_path / "dumps" / name).write_bytes(b"PGDMP but changed")
    with pytest.raises(SystemExit, match="sha256"):
        backup.fetch_newest(store, tmp_path)


def test_restore_wants_the_database_name_repeated(tmp_path):
    with pytest.raises(SystemExit):
        backup.main(["restore", "--to", str(tmp_path), "--url", "postgresql://u:p@h/tg", "--confirm", "other"])


@pytest.mark.skipif(not os.environ.get("NT548_PG_ADMIN_URL"), reason="NT548_PG_ADMIN_URL not set")
def test_fault_drill_catches_and_handles_every_case(tmp_path):
    drill = load("db_rehearsal")
    rows = drill.run(os.environ["NT548_PG_ADMIN_URL"], os.environ.get("NT548_PG_PREFIX", ""), tmp_path)
    assert [r["case"] for r in rows] == ["pending", "backup", "orphans", "table_gone", "bad_envelope", "stale_pin",
                                         "idle_tx", "drill"]
    assert all(r["ok"] for r in rows), drill.table(rows)
