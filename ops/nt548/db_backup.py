"""Backups of the app's Postgres (DataOps): dump, age, restore drill, restore.

    python ops/nt548/db_backup.py backup  --url URL --to DEST [--keep 7]
    python ops/nt548/db_backup.py age     --to DEST                        # hours since the newest dump
    python ops/nt548/db_backup.py drill   --to DEST --scratch-url URL [--live-url URL] [--md drill.md]
    python ops/nt548/db_backup.py restore --to DEST --url URL --confirm <database name>

DEST is a folder or s3://bucket/prefix (aws CLI, credentials of the machine: LabInstanceProfile on the ops machine).
A dump is pg_dump custom format, <db>-<UTC time>.dump, with a .sha256 beside it; backup keeps the newest --keep.

- drill proves a backup can be used: the newest dump, its sha256 checked, restored into an empty scratch database,
  then db_check on the result and a row count per table next to the live database. It reports the backup age
  (what a restore would lose, RPO) and the restore time (RTO). The live database is only read.
- restore puts the newest dump over a database (pg_restore --clean): rows written after the dump are lost. A person
  decides; --confirm must repeat the database name.

--pg runs pg_dump / pg_restore through a prefix, e.g. "docker run --rm -i --network host postgres:16" so the client
matches the server whatever is installed on the machine.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlparse

import psycopg
from psycopg import sql

sys.path.insert(0, str(Path(__file__).resolve().parent))
import db_check  # sibling script, not a package

STAMP = "%Y%m%dT%H%M%SZ"
UTC = dt.timezone.utc  # noqa: UP017  (the ops machine runs Python 3.9: no datetime.UTC)


# ---------- where dumps live ----------

class Store:
    """A folder or an s3:// prefix holding <name>.dump + <name>.dump.sha256."""

    def __init__(self, dest: str):
        self.dest = dest.rstrip("/")
        self.s3 = dest.startswith("s3://")
        if not self.s3:
            Path(self.dest).mkdir(parents=True, exist_ok=True)

    def _aws(self, *args: str) -> str:
        return subprocess.run(["aws", "s3", *args], check=True, capture_output=True, text=True).stdout

    def names(self) -> list[str]:
        """Dump names, oldest first (the UTC stamp in the name sorts by time)."""
        if self.s3:
            rows = self._aws("ls", self.dest + "/").splitlines()
            found = [r.split()[-1] for r in rows if r.strip() and not r.strip().startswith("PRE")]
        else:
            found = [p.name for p in Path(self.dest).iterdir()]
        return sorted(n for n in found if n.endswith(".dump"))

    def put(self, local: Path) -> None:
        for p in (local, local.with_name(local.name + ".sha256")):
            if self.s3:
                self._aws("cp", "--only-show-errors", str(p), f"{self.dest}/{p.name}")
            else:
                shutil.copyfile(p, Path(self.dest) / p.name)

    def get(self, name: str, into: Path) -> Path:
        for n in (name, name + ".sha256"):
            if self.s3:
                self._aws("cp", "--only-show-errors", f"{self.dest}/{n}", str(into / n))
            else:
                shutil.copyfile(Path(self.dest) / n, into / n)
        return into / name

    def remove(self, name: str) -> None:
        for n in (name, name + ".sha256"):
            if self.s3:
                self._aws("rm", "--only-show-errors", f"{self.dest}/{n}")
            else:
                (Path(self.dest) / n).unlink(missing_ok=True)


def stamp_of(name: str) -> dt.datetime:
    return dt.datetime.strptime(name.rsplit("-", 1)[1].removesuffix(".dump"), STAMP).replace(tzinfo=UTC)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def pg(prefix: str, tool: str, *args: str, stdin=None, stdout=None) -> None:
    subprocess.run([*shlex.split(prefix), tool, *args], stdin=stdin, stdout=stdout, check=True)


def libpq_url(url: str) -> str:
    """pg_dump / pg_restore take a libpq URL; drop SQLAlchemy-style driver suffixes if any."""
    return url.replace("postgresql+psycopg://", "postgresql://")


# ---------- commands ----------

def backup(url: str, store: Store, keep: int, pg_prefix: str = "", now: dt.datetime | None = None) -> dict:
    now = now or dt.datetime.now(UTC)
    db = urlparse(url).path.lstrip("/") or "db"
    name = f"{db}-{now.strftime(STAMP)}.dump"
    with tempfile.TemporaryDirectory() as tmp:
        local = Path(tmp) / name
        with local.open("wb") as out:
            pg(pg_prefix, "pg_dump", "--format=custom", "--no-owner", "--no-privileges", libpq_url(url), stdout=out)
        digest = sha256(local)
        local.with_name(name + ".sha256").write_text(f"{digest}  {name}\n", encoding="utf-8")
        size = local.stat().st_size
        store.put(local)
    names = store.names()
    pruned = names[:-keep] if keep > 0 else []
    for old in pruned:
        store.remove(old)
    return {"name": name, "bytes": size, "sha256": digest, "kept": len(names) - len(pruned), "pruned": pruned}


def age_hours(store: Store, now: dt.datetime | None = None) -> float | None:
    names = store.names()
    if not names:
        return None
    now = now or dt.datetime.now(UTC)
    return round((now - stamp_of(names[-1])).total_seconds() / 3600, 2)


def fetch_newest(store: Store, into: Path) -> tuple[str, Path]:
    names = store.names()
    if not names:
        raise SystemExit(f"no dump in {store.dest}")
    name = names[-1]
    local = store.get(name, into)
    want = local.with_name(name + ".sha256").read_text(encoding="utf-8").split()[0]
    got = sha256(local)
    if got != want:
        raise SystemExit(f"{name}: sha256 {got} does not match the recorded {want}; the dump is damaged, use an older one")
    return name, local


def restore_into(local: Path, url: str, pg_prefix: str = "") -> float:
    t0 = time.perf_counter()
    with local.open("rb") as f:
        pg(pg_prefix, "pg_restore", "--clean", "--if-exists", "--no-owner", "--no-privileges", "--exit-on-error",
           "--dbname", libpq_url(url), stdin=f)
    return round(time.perf_counter() - t0, 2)


def row_counts(url: str) -> dict[str, int]:
    with psycopg.connect(url, autocommit=True) as conn:
        tables = [r[0] for r in conn.execute(
            "SELECT relname FROM pg_class WHERE relkind = 'r' AND relnamespace = to_regnamespace(current_schema()) "
            "ORDER BY relname")]
        return {t: conn.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(t))).fetchone()[0] for t in tables}


def drill(store: Store, scratch_url: str, live_url: str | None = None, pg_prefix: str = "") -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        name, local = fetch_newest(store, Path(tmp))
        seconds = restore_into(local, scratch_url, pg_prefix)
    findings = db_check.check(scratch_url)
    restored = row_counts(scratch_url)
    live = row_counts(live_url) if live_url else {}
    return {"dump": name, "age_hours": age_hours(store), "restore_s": seconds, "db_check": db_check.worst(findings),
            "findings": findings, "rows": {t: {"restored": n, "live": live.get(t)} for t, n in restored.items()},
            "ok": db_check.worst(findings) != "fail"}


def drill_report(d: dict) -> str:
    head = (f"Restore drill of `{d['dump']}`: backup age {d['age_hours']} h (RPO), restore {d['restore_s']} s (RTO), "
            f"db_check on the copy: **{d['db_check']}**")
    lines = [head, "", "| table | rows restored | rows live |", "|---|---|---|"]
    lines += [f"| {t} | {r['restored']} | {'-' if r['live'] is None else r['live']} |" for t, r in d["rows"].items()
              if r["restored"] or r["live"]]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("backup", "age", "drill", "restore"):
        p = sub.add_parser(name)
        p.add_argument("--to", required=True, help="folder or s3://bucket/prefix of the dumps")
        p.add_argument("--pg", default="", help='prefix for pg_dump / pg_restore, e.g. "docker run --rm -i --network host postgres:16"')
        p.add_argument("--out", type=Path, help="JSON result")
        if name in ("backup", "restore"):
            p.add_argument("--url", required=True)
        if name == "backup":
            p.add_argument("--keep", type=int, default=7)
        if name == "drill":
            p.add_argument("--scratch-url", required=True, help="an EMPTY database the dump is restored into")
            p.add_argument("--live-url", help="the live database, read for row counts")
            p.add_argument("--md", type=Path)
        if name == "restore":
            p.add_argument("--confirm", required=True, help="the name of the database to overwrite, repeated")
    a = ap.parse_args(argv)
    store = Store(a.to)
    if a.cmd == "backup":
        result = backup(a.url, store, a.keep, a.pg)
    elif a.cmd == "age":
        result = {"age_hours": age_hours(store)}
    elif a.cmd == "drill":
        result = drill(store, a.scratch_url, a.live_url, a.pg)
        text = drill_report(result)
        print(text)
        if a.md:
            a.md.write_text(text + "\n", encoding="utf-8")
    else:
        db = urlparse(a.url).path.lstrip("/")
        if a.confirm != db:
            ap.error(f"--confirm {a.confirm!r} is not the database of --url ({db!r}); nothing restored")
        with tempfile.TemporaryDirectory() as tmp:
            name, local = fetch_newest(store, Path(tmp))
            result = {"dump": name, "restore_s": restore_into(local, a.url, a.pg)}
    print(json.dumps({k: v for k, v in result.items() if k != "findings"}, indent=2, default=str))
    if a.out:
        a.out.write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
    return 0 if result.get("ok", True) else 1


if __name__ == "__main__":
    sys.exit(main())
