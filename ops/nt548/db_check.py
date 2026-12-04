"""Database check (DataOps): is the app's Postgres whole, sound and healthy, and what to do when it is not.

    python ops/nt548/db_check.py [--url $DATABASE_URL] [--releases r-a,r-b] [--fix]
        [--md report.md] [--out report.json] [--cloudwatch NT548/DB --name-prefix nt548]

Every finding is ok, warn, fail or unknown. unknown = no evidence either way (amcheck not installable, no release
list given); it neither passes nor fails the run.

- missing: migrations of the repo not applied (pending); versions in the DB this code does not know (the DB is newer
  than the code); tables or extensions that the applied migrations create but the DB lacks.
- broken: rows that break a foreign key (checked on write, yet a restore with triggers off or a hand edit can still
  leave orphans), btree indexes that fail amcheck, journeys whose envelope is not a JSON object, journeys pinned to a
  data release that is no longer served (the app answers them 409 stale_data_version).
- health: connections in use, transactions open for long, sessions idle in a transaction, dead rows, size.

--fix applies pending migrations and nothing else (db.migrate: idempotent, under an advisory lock), then checks again.
Broken rows and indexes are for a person to decide (docs/nt548/05-dataops.md, runbook): every finding carries the
suggested action. --cloudwatch puts the counts as metrics, for the alarms of modules/monitoring.
Exit 0 when nothing fails (warnings allowed), 1 otherwise.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"

CREATE_TABLE = re.compile(r"\bCREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?([A-Za-z_][A-Za-z0-9_]*)", re.IGNORECASE)
DROP_TABLE = re.compile(r"\bDROP\s+TABLE\s+(?:IF\s+EXISTS\s+)?([A-Za-z_][A-Za-z0-9_]*)", re.IGNORECASE)
CREATE_EXT = re.compile(r"\bCREATE\s+EXTENSION\s+(?:IF\s+NOT\s+EXISTS\s+)?\"?([A-Za-z_][A-Za-z0-9_]*)", re.IGNORECASE)


def finding(kind: str, name: str, state: str, detail: str = "", action: str = "", value: float = 0) -> dict:
    return {"kind": kind, "name": name, "state": state, "detail": detail, "action": action, "value": value}


def migration_files(folder: Path = MIGRATIONS) -> dict[str, str]:
    return {p.stem: p.read_text(encoding="utf-8") for p in sorted(folder.glob("[0-9][0-9][0-9]_*.sql"))}


def expected_objects(files: dict[str, str], applied: set[str]) -> tuple[set[str], set[str]]:
    """Tables and extensions the applied migrations leave behind, in file order (a later DROP TABLE removes one)."""
    tables: set[str] = set()
    exts: set[str] = set()
    for version in sorted(applied & set(files)):
        text = re.sub(r"--[^\n]*", "", files[version])
        for stmt in text.split(";"):
            tables.update(t.lower() for t in CREATE_TABLE.findall(stmt))
            tables.difference_update(t.lower() for t in DROP_TABLE.findall(stmt))
            exts.update(e.lower() for e in CREATE_EXT.findall(stmt))
    return tables, exts


def one(conn, query, params=None):
    return conn.execute(query, params).fetchone()


# ---------- missing ----------

def check_missing(conn, files: dict[str, str]) -> list[dict]:
    out = []
    has_table = one(conn, "SELECT to_regclass('schema_migrations') IS NOT NULL AS ok")["ok"]
    applied = {r["version"] for r in conn.execute("SELECT version FROM schema_migrations")} if has_table else set()
    pending = sorted(set(files) - applied)
    unknown = sorted(applied - set(files))
    out.append(finding("missing", "pending migrations", "fail" if pending else "ok",
                       ", ".join(pending) or f"{len(applied)} applied, none pending",
                       "db_check --fix (python -m db migrate)" if pending else "", len(pending)))
    out.append(finding("missing", "migrations unknown to this code", "warn" if unknown else "ok",
                       ", ".join(unknown), "the DB is newer than this code: deploy the code that wrote them" if unknown else "",
                       len(unknown)))
    tables, exts = expected_objects(files, applied)
    lacking = sorted(t for t in tables if one(conn, "SELECT to_regclass(%s) IS NULL AS gone", (t,))["gone"])
    out.append(finding("missing", "tables of applied migrations", "fail" if lacking else "ok",
                       ", ".join(lacking) or f"{len(tables)} present",
                       "restore the table from the latest backup (db_backup.py restore), then db_check" if lacking else "",
                       len(lacking)))
    have = {r["extname"] for r in conn.execute("SELECT extname FROM pg_extension")}
    gone = sorted(exts - have)
    out.append(finding("missing", "extensions", "fail" if gone else "ok", ", ".join(gone) or ", ".join(sorted(exts)),
                       "CREATE EXTENSION as the superuser" if gone else "", len(gone)))
    return out


# ---------- broken ----------

FOREIGN_KEYS = """
SELECT con.conname, con.conrelid::regclass::text AS child, con.confrelid::regclass::text AS parent,
       array_agg(ca.attname ORDER BY k.i) AS child_cols, array_agg(pa.attname ORDER BY k.i) AS parent_cols
FROM pg_constraint con
JOIN LATERAL unnest(con.conkey, con.confkey) WITH ORDINALITY AS k(ck, pk, i) ON true
JOIN pg_attribute ca ON ca.attrelid = con.conrelid AND ca.attnum = k.ck
JOIN pg_attribute pa ON pa.attrelid = con.confrelid AND pa.attnum = k.pk
WHERE con.contype = 'f' AND con.connamespace = to_regnamespace(current_schema())
GROUP BY con.conname, con.conrelid, con.confrelid
ORDER BY 2, 1
"""


def orphan_query(fk: dict) -> sql.Composed:
    child, parent = sql.SQL(fk["child"]), sql.SQL(fk["parent"])  # regclass text: already quoted and qualified
    not_null = sql.SQL(" AND ").join(sql.SQL("c.{} IS NOT NULL").format(sql.Identifier(c)) for c in fk["child_cols"])
    match = sql.SQL(" AND ").join(sql.SQL("p.{} = c.{}").format(sql.Identifier(p), sql.Identifier(c))
                                  for c, p in zip(fk["child_cols"], fk["parent_cols"]))
    return sql.SQL("SELECT count(*) AS n FROM {} c WHERE {} AND NOT EXISTS (SELECT 1 FROM {} p WHERE {})").format(
        child, not_null, parent, match)


def check_orphans(conn) -> list[dict]:
    fks = conn.execute(FOREIGN_KEYS).fetchall()
    bad = []
    for fk in fks:
        n = one(conn, orphan_query(fk))["n"]
        if n:
            bad.append((fk, n))
    total = sum(n for _, n in bad)
    detail = "; ".join(f"{fk['child']}.{','.join(fk['child_cols'])} -> {fk['parent']}: {n}" for fk, n in bad)
    return [finding("broken", "rows breaking a foreign key", "fail" if bad else "ok",
                    detail or f"{len(fks)} foreign keys hold",
                    "find what deleted the parents (restore with triggers off, hand edit); restore the parents from "
                    "a backup, or delete the orphans after a person checks them" if bad else "", total)]


def check_indexes(conn) -> list[dict]:
    try:
        if not one(conn, "SELECT count(*) AS n FROM pg_extension WHERE extname = 'amcheck'")["n"]:
            conn.execute("CREATE EXTENSION IF NOT EXISTS amcheck")
    except psycopg.Error as exc:
        return [finding("broken", "btree indexes (amcheck)", "unknown", f"amcheck not available: {exc.diag.message_primary}")]
    idx = conn.execute(
        "SELECT c.oid, c.relname FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
        "JOIN pg_am am ON am.oid = c.relam WHERE am.amname = 'btree' AND c.relnamespace = to_regnamespace(current_schema()) "
        "AND c.relpersistence <> 't' AND i.indisvalid ORDER BY c.relname").fetchall()
    bad = []
    for row in idx:
        try:
            conn.execute("SELECT bt_index_check(%s::regclass, true)", (row["oid"],))
        except psycopg.Error as exc:
            bad.append(f"{row['relname']}: {exc.diag.message_primary}")
    return [finding("broken", "btree indexes (amcheck)", "fail" if bad else "ok", "; ".join(bad) or f"{len(idx)} indexes sound",
                    "REINDEX INDEX CONCURRENTLY <name>; if the table itself is damaged, restore from a backup" if bad else "",
                    len(bad))]


def check_journeys(conn, releases: list[str] | None) -> list[dict]:
    if one(conn, "SELECT to_regclass('journeys') IS NULL AS gone")["gone"]:
        return []
    out = []
    n = one(conn, "SELECT count(*) AS n FROM journeys WHERE jsonb_typeof(envelope) IS DISTINCT FROM 'object'")["n"]
    out.append(finding("broken", "journeys without an envelope object", "fail" if n else "ok", f"{n} rows",
                       "restore those journeys from a backup; the app cannot open them" if n else "", n))
    if releases is None:
        out.append(finding("broken", "journeys pinned to a release no longer served", "unknown", "no --releases given"))
        return out
    pins = conn.execute(
        "SELECT envelope->'corpus_binding'->>'release_id' AS release, count(*) AS n FROM journeys "
        "WHERE user_id IS NOT NULL AND updated_at >= now() - interval '7 days' "
        "AND envelope->'corpus_binding'->>'release_id' IS NOT NULL GROUP BY 1 ORDER BY 1").fetchall()
    stale = [(p["release"], p["n"]) for p in pins if p["release"] not in releases]
    total = sum(n for _, n in stale)
    out.append(finding("broken", "journeys pinned to a release no longer served", "warn" if stale else "ok",
                       "; ".join(f"{r}: {n}" for r, n in stale) or f"served: {', '.join(releases)}",
                       "serve that release again on the idle color (nt548-data-release), or accept that these users "
                       "start over (409 stale_data_version)" if stale else "", total))
    return out


# ---------- health ----------

def check_health(conn, max_conn_pct: float, long_tx_min: int, max_size_mb: float) -> list[dict]:
    out = []
    c = one(conn, "SELECT count(*) AS used, current_setting('max_connections')::int AS max FROM pg_stat_activity")
    pct = 100.0 * c["used"] / c["max"]
    out.append(finding("health", "connections in use", "warn" if pct > max_conn_pct else "ok",
                       f"{c['used']} / {c['max']} ({pct:.0f} %)",
                       "look for a leaking pool (pg_stat_activity by application_name)" if pct > max_conn_pct else "", pct))
    for name, state, action in (
        ("transactions open for long", "active", "pg_cancel_backend(pid) after checking what runs"),
        ("sessions idle in a transaction", "idle in transaction", "pg_terminate_backend(pid): the app forgot a COMMIT"),
    ):
        r = one(conn, "SELECT count(*) AS n, coalesce(max(extract(epoch FROM now() - xact_start)), 0) AS s "
                      "FROM pg_stat_activity WHERE state = %s AND xact_start < now() - make_interval(mins => %s) "
                      "AND pid <> pg_backend_pid()", (state, long_tx_min))
        out.append(finding("health", name, "warn" if r["n"] else "ok",
                           f"{r['n']} over {long_tx_min} min (longest {r['s']:.0f} s)" if r["n"] else f"none over {long_tx_min} min",
                           action if r["n"] else "", r["n"]))
    dead = conn.execute(
        "SELECT relname, n_dead_tup, n_live_tup FROM pg_stat_user_tables WHERE schemaname = current_schema() "
        "AND n_dead_tup > 10000 AND n_dead_tup > 0.2 * (n_live_tup + 1) ORDER BY n_dead_tup DESC").fetchall()
    out.append(finding("health", "tables bloated by dead rows", "warn" if dead else "ok",
                       "; ".join(f"{d['relname']}: {d['n_dead_tup']} dead / {d['n_live_tup']} live" for d in dead) or "none",
                       "VACUUM (ANALYZE) <table>; check that autovacuum runs" if dead else "", len(dead)))
    mb = one(conn, "SELECT pg_database_size(current_database()) / 1048576.0 AS mb")["mb"]
    out.append(finding("health", "database size", "warn" if mb > max_size_mb else "ok", f"{mb:.1f} MB",
                       "free disk on the ops machine, or move old events out" if mb > max_size_mb else "", float(mb)))
    return out


# ---------- run ----------

def check(url: str, releases: list[str] | None = None, files: dict[str, str] | None = None, max_conn_pct: float = 80,
          long_tx_min: int = 5, max_size_mb: float = 5000) -> list[dict]:
    files = migration_files() if files is None else files
    with psycopg.connect(url, autocommit=True, row_factory=dict_row) as conn:
        return (check_missing(conn, files) + check_orphans(conn) + check_indexes(conn) + check_journeys(conn, releases)
                + check_health(conn, max_conn_pct, long_tx_min, max_size_mb))


def worst(findings: list[dict]) -> str:
    """fail, else warn, else ok: an unknown alone does not fail nor warn the run."""
    states = {f["state"] for f in findings}
    return "fail" if "fail" in states else "warn" if "warn" in states else "ok"


def fix(url: str, findings: list[dict]) -> list[str]:
    """The one safe repair: apply pending migrations. Returns the versions applied."""
    if not any(f["name"] == "pending migrations" and f["state"] == "fail" for f in findings):
        return []
    sys.path.insert(0, str(ROOT / "src"))
    from db import migrate  # the app's own migrator: idempotent, advisory lock

    return migrate(url)


def report(findings: list[dict], fixed: list[str] | None = None) -> str:
    mark = {"ok": "ok", "warn": "WARN", "fail": "FAIL", "unknown": "unknown"}
    lines = ["| kind | check | state | detail | action |", "|---|---|---|---|---|"]
    for f in findings:
        lines.append(f"| {f['kind']} | {f['name']} | {mark[f['state']]} | {f['detail']} | {f['action']} |")
    if fixed:
        lines += ["", f"--fix applied: {', '.join(fixed)}"]
    lines += ["", f"overall: **{worst(findings)}**"]
    return "\n".join(lines)


def metrics(findings: list[dict]) -> dict[str, float]:
    by = {f["name"]: f for f in findings}
    get = lambda name: float(by[name]["value"]) if name in by else 0.0
    return {
        "DbCheckFailures": float(sum(f["state"] == "fail" for f in findings)),
        "DbCheckWarnings": float(sum(f["state"] == "warn" for f in findings)),
        "DbPendingMigrations": get("pending migrations"),
        "DbOrphanRows": get("rows breaking a foreign key"),
        "DbConnectionsPct": get("connections in use"),
        "DbSizeMB": get("database size"),
    }


def put_metrics(namespace: str, name_prefix: str, values: dict[str, float]) -> None:
    import boto3

    boto3.client("cloudwatch").put_metric_data(Namespace=namespace, MetricData=[
        {"MetricName": k, "Value": v, "Dimensions": [{"Name": "Stack", "Value": name_prefix}]} for k, v in values.items()])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default=os.environ.get("DATABASE_URL"), help="default: $DATABASE_URL")
    ap.add_argument("--releases", help="data releases served now, comma-separated (r-a,r-b)")
    ap.add_argument("--fix", action="store_true", help="apply pending migrations, then check again")
    ap.add_argument("--max-conn-pct", type=float, default=80)
    ap.add_argument("--long-tx-min", type=int, default=5)
    ap.add_argument("--max-size-mb", type=float, default=5000)
    ap.add_argument("--md", type=Path)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--cloudwatch", metavar="NAMESPACE", help="put the counts as CloudWatch metrics (NT548/DB)")
    ap.add_argument("--name-prefix", default="nt548", help="value of the Stack dimension")
    a = ap.parse_args(argv)
    if not a.url:
        ap.error("no --url and no DATABASE_URL")
    releases = [r.strip() for r in a.releases.split(",") if r.strip()] if a.releases is not None else None
    opts = {"max_conn_pct": a.max_conn_pct, "long_tx_min": a.long_tx_min, "max_size_mb": a.max_size_mb}
    findings = check(a.url, releases, **opts)
    fixed = fix(a.url, findings) if a.fix else []
    if fixed:
        findings = check(a.url, releases, **opts)
    text = report(findings, fixed)
    print(text)
    if a.md:
        a.md.write_text(text + "\n", encoding="utf-8")
    if a.out:
        a.out.write_text(json.dumps({"findings": findings, "fixed": fixed, "metrics": metrics(findings)}, indent=2),
                         encoding="utf-8")
    if a.cloudwatch:
        put_metrics(a.cloudwatch, a.name_prefix, metrics(findings))
    return 1 if worst(findings) == "fail" else 0


if __name__ == "__main__":
    sys.exit(main())
