"""Database fault drill (DataOps): break the app's Postgres on purpose, see db_check catch it, handle it, check again.

    python ops/nt548/db_rehearsal.py --admin-url postgresql://postgres:pw@127.0.0.1:5432/postgres [--pg PREFIX] [--md out.md]

Needs a superuser on a throwaway server (it creates and drops databases nt548_drill_*). Cases, in order:

  pending      code deployed before its migration            fail  -> db_check --fix applies it
  (backup)     db_backup backup of the healthy database
  orphans      a trip deleted with triggers off (as a careless restore does): its stops point nowhere
                                                               fail  -> restore from the backup
  table_gone   DROP TABLE notifications                       fail  -> restore from the backup
  bad_envelope a journey whose envelope is not a JSON object  fail  -> restore from the backup
  stale_pin    a journey pinned to a release no longer served warn  -> a person serves it again or lets it go
  idle_tx      a session left idle inside a transaction       warn  -> pg_terminate_backend
  drill        the backup restored into an empty database     db_check ok, same row counts as live

Exit 1 when a case does not end as expected. Table on stdout and in --md.
"""

from __future__ import annotations

import argparse
import shutil
import sys
import tempfile
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / "src"))
import db_backup
import db_check

from db import migrate

LIVE, SCRATCH = "nt548_drill_live", "nt548_drill_scratch"
SERVED = ["r-a", "r-b"]


def db_url(admin_url: str, name: str) -> str:
    return make_conninfo(admin_url, dbname=name)


def as_url(conninfo: str) -> str:
    """pg_dump / pg_restore get a URL; psycopg takes either."""
    d = conninfo_to_dict(conninfo)
    return f"postgresql://{d['user']}:{d.get('password', '')}@{d.get('host', '127.0.0.1')}:{d.get('port', 5432)}/{d['dbname']}"


def recreate(admin_url: str, name: str) -> None:
    with psycopg.connect(admin_url, autocommit=True) as conn:
        conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))


def seed(url: str) -> None:
    with psycopg.connect(url, autocommit=True) as conn:
        users = [conn.execute("INSERT INTO users (display_name) VALUES (%s) RETURNING id", (f"u{i}",)).fetchone()[0]
                 for i in range(3)]
        for i, user in enumerate(users[:2]):
            trip = conn.execute("INSERT INTO trips (journey_id, user_id, plan_hash) VALUES (%s, %s, 'h') RETURNING id",
                                (f"j{i}", user)).fetchone()[0]
            for seq in range(3):
                conn.execute("INSERT INTO trip_stops (trip_id, day, seq, place_id) VALUES (%s, 1, %s, %s)",
                             (trip, seq, f"p{seq}"))
        for i, (user, release) in enumerate(zip(users, ("r-a", "r-b", "r-a"))):
            envelope = {"corpus_binding": {"release_id": release, "region": "dalat"}}
            conn.execute("INSERT INTO journeys (id, user_id, stage, revision, envelope) VALUES (%s, %s, 'plan', 1, %s)",
                         (f"j{i}", user, psycopg.types.json.Jsonb(envelope)))


def state_of(findings: list[dict], name: str) -> str:
    return next((f["state"] for f in findings if f["name"] == name), "absent")


class Drill:
    def __init__(self, admin_url: str, pg_prefix: str, store: db_backup.Store):
        self.admin, self.pg, self.store = admin_url, pg_prefix, store
        self.live = as_url(db_url(admin_url, LIVE))
        self.rows: list[dict] = []

    def case(self, name: str, inject: str, finding: str, expect: str, handling: str, handle, releases=None, **opts) -> None:
        found = db_check.check(self.live, releases, **opts)
        seen = state_of(found, finding)
        handle()
        after = db_check.worst(db_check.check(self.live, releases))
        ok = seen == expect and after == "ok"
        self.rows.append({"case": name, "inject": inject, "finding": finding, "seen": seen, "expect": expect,
                          "handling": handling, "after": after, "ok": ok})

    def restore(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _, local = db_backup.fetch_newest(self.store, Path(tmp))
            db_backup.restore_into(local, self.live, self.pg)

    def sql(self, *statements: str) -> None:
        with psycopg.connect(self.live, autocommit=True) as conn:
            for s in statements:
                conn.execute(s)


def run(admin_url: str, pg_prefix: str = "", work: Path | None = None) -> list[dict]:
    work = work or Path(tempfile.mkdtemp(prefix="nt548-db-drill-"))
    store = db_backup.Store(str(work / "dumps"))
    d = Drill(admin_url, pg_prefix, store)
    recreate(admin_url, LIVE)

    # pending: the code knows 009, the database stopped at 008
    files = sorted(db_check.MIGRATIONS.glob("[0-9][0-9][0-9]_*.sql"))
    partial = work / "migrations-partial"
    partial.mkdir(exist_ok=True)
    for f in files[:-1]:
        shutil.copy(f, partial / f.name)
    migrate(d.live, partial)
    d.case("pending", f"code at {files[-1].stem}, database at {files[-2].stem}", "pending migrations", "fail",
           "db_check --fix (python -m db migrate)", lambda: db_check.fix(d.live, db_check.check(d.live)))
    seed(d.live)

    dump = db_backup.backup(d.live, store, keep=3, pg_prefix=pg_prefix)
    d.rows.append({"case": "backup", "inject": "-", "finding": "-", "seen": "-", "expect": "-",
                   "handling": f"db_backup backup: {dump['name']}, {dump['bytes']} bytes", "after": "-", "ok": True})

    d.sql("BEGIN; SET LOCAL session_replication_role = replica; DELETE FROM trips WHERE journey_id = 'j0'; COMMIT")
    d.case("orphans", "trip j0 deleted with triggers off", "rows breaking a foreign key", "fail",
           "db_backup restore (newest dump)", d.restore)

    d.sql("DROP TABLE notifications CASCADE")
    d.case("table_gone", "DROP TABLE notifications", "tables of applied migrations", "fail",
           "db_backup restore (newest dump)", d.restore)

    d.sql("UPDATE journeys SET envelope = '\"broken\"'::jsonb WHERE id = 'j1'")
    d.case("bad_envelope", "journey j1 envelope = a string", "journeys without an envelope object", "fail",
           "db_backup restore (newest dump)", d.restore)

    d.sql("UPDATE journeys SET envelope = jsonb_set(envelope, '{corpus_binding,release_id}', '\"r-old\"') WHERE id = 'j2'")
    d.case("stale_pin", "journey j2 pinned to r-old; served: r-a, r-b", "journeys pinned to a release no longer served",
           "warn", "a person: serve r-old again, or let the user start over (here: repin to r-a)",
           lambda: d.sql("UPDATE journeys SET envelope = jsonb_set(envelope, '{corpus_binding,release_id}', '\"r-a\"') "
                         "WHERE id = 'j2'"),
           releases=SERVED)

    idle = psycopg.connect(d.live)  # not autocommit: the SELECT opens a transaction that stays open
    idle.execute("SELECT 1")
    pid = idle.info.backend_pid

    def terminate() -> None:
        d.sql(f"SELECT pg_terminate_backend({int(pid)})")
    d.case("idle_tx", "a session idle inside a transaction", "sessions idle in a transaction", "warn",
           "pg_terminate_backend(pid)", terminate, long_tx_min=0)
    idle.close()

    recreate(admin_url, SCRATCH)
    scratch = as_url(db_url(admin_url, SCRATCH))
    r = db_backup.drill(store, scratch, d.live, pg_prefix)
    same = all(v["restored"] == v["live"] for v in r["rows"].values())
    d.rows.append({"case": "drill", "inject": "-", "finding": "db_check on the copy", "seen": r["db_check"],
                   "expect": "ok", "handling": f"restored in {r['restore_s']} s; rows equal live: {'yes' if same else 'NO'}",
                   "after": r["db_check"], "ok": r["ok"] and same})
    return d.rows


def table(rows: list[dict]) -> str:
    lines = ["| case | fault injected | db_check finding | seen | handling | after | result |",
             "|---|---|---|---|---|---|---|"]
    for r in rows:
        seen = r["seen"] if r["seen"] == r["expect"] else f"{r['seen']} (expected {r['expect']})"
        lines.append(f"| {r['case']} | {r['inject']} | {r['finding']} | {seen} | {r['handling']} | {r['after']} | "
                     f"{'pass' if r['ok'] else 'FAIL'} |")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--admin-url", required=True, help="superuser URL of a throwaway server (database postgres)")
    ap.add_argument("--pg", default="", help="prefix for pg_dump / pg_restore (see db_backup.py)")
    ap.add_argument("--work", type=Path, help="folder for the dumps (default: a new temp folder)")
    ap.add_argument("--md", type=Path)
    a = ap.parse_args(argv)
    rows = run(a.admin_url, a.pg, a.work)
    text = table(rows)
    print(text)
    if a.md:
        a.md.write_text(text + "\n", encoding="utf-8")
    return 0 if all(r["ok"] for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
