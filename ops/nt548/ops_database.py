"""Collect aggregate NT548 PostgreSQL statistics through a fixed read-only lab probe."""
import datetime as dt
import hashlib
import json
import math
import time
from pathlib import Path

import ops_dashboard as dash

ROOT = Path(__file__).resolve().parent / "state/e2e"
HISTORY = ROOT / "dashboard-db-history.json"
REGION = "us-east-1"
PROBE = """set -eu
cd /opt/tripguardian-nt548
docker exec -i tg-blue-harness-1 python - <<'PY'
import json, os, psycopg
with psycopg.connect(os.environ["DATABASE_URL"],connect_timeout=4,
                     options="-c default_transaction_read_only=on -c statement_timeout=5000") as conn:
 row=conn.execute('''SELECT
 round(pg_database_size(current_database())/1048576.0,2)::float AS size_mb,
 (select count(*) from pg_stat_user_tables) AS tables,
 (select count(*) from pg_stat_activity where datname=current_database() and pid<>pg_backend_pid()) AS connections,
 (select count(*) from pg_stat_activity where datname=current_database() and pid<>pg_backend_pid() and state='active') AS active,
 current_setting('max_connections')::int AS capacity,
 (select count(*) from pg_index where not indisvalid) AS invalid_indexes,
 (select count(*) from pg_constraint where contype='f' and not convalidated) AS unvalidated_fk,
 (select count(*) from pg_stat_activity where datname=current_database() and state='idle in transaction' and xact_start<now()-interval '5 minutes') AS idle_tx,
 (select count(*) from pg_stat_activity where datname=current_database() and wait_event_type='Lock') AS waiting,
 (select coalesce(sum(n_dead_tup),0)::bigint from pg_stat_user_tables) AS dead_rows,
 xact_commit AS commits, xact_rollback AS rollbacks, deadlocks, blks_read AS reads, blks_hit AS hits,
 extract(epoch from pg_postmaster_start_time())::bigint AS boot,
 extract(epoch from stats_reset)::bigint AS reset_at,
 extract(epoch from clock_timestamp())::bigint AS epoch
 FROM pg_stat_database WHERE datname=current_database()''')
 print(json.dumps(dict(zip([d.name for d in row.description],row.fetchone()))))
PY
"""

# The pre-existing lab checkout contains db_check, while the Python runtime is in the container.
CHECK = """if [ -f ops/nt548/db_check.py ]; then
docker exec -i -e PGOPTIONS="-c default_transaction_read_only=on -c statement_timeout=5000" tg-blue-harness-1 python -c '
import os,sys,json,types,pathlib
from psycopg import connect
from psycopg.rows import dict_row
b=types.ModuleType("lab_check")
b.__file__="/app/ops/nt548/db_check.py"
sys.modules[b.__name__]=b
exec(compile(sys.stdin.read(),b.__file__,"exec"),b.__dict__)
files=b.migration_files()
with connect(os.environ["DATABASE_URL"],autocommit=True,connect_timeout=4,row_factory=dict_row) as c:
 findings=b.check_orphans(c)+b.check_health(c,80,5,5000)
 if files:findings+=b.check_missing(c,files)
 release=pathlib.Path("/data/releases/current")
 findings+=b.check_journeys(c,[release.read_text().strip()] if release.exists() else None)
 amcheck=c.execute("SELECT EXISTS (SELECT FROM pg_extension WHERE extname=%s) AS ok",("amcheck",)).fetchone()["ok"]
 if amcheck:
  indexes=b.check_indexes(c)
  findings+=indexes
 stats=b.metrics(findings)
 if amcheck and indexes[0]["state"]!="unknown":
  stats["btree_errors"]=int(indexes[0]["value"])
  stats["btree_total"]=c.execute("SELECT count(*) AS n FROM pg_index i JOIN pg_class t ON t.oid=i.indexrelid "
   "JOIN pg_am a ON a.oid=t.relam WHERE a.amname=%s AND t.relnamespace=to_regnamespace(current_schema()) "
   "AND t.relpersistence<>%s AND i.indisvalid",("btree","t")).fetchone()["n"]
 for label,field in [("journeys pinned to a release no longer served","other_release"),
                     ("long transactions","long_tx"),("tables bloated by dead rows","bloated")]:
  for item in findings:
   if item["name"]==label and item["state"]!="unknown":stats[field]=int(item["value"])
 if not files:stats.pop("DbPendingMigrations",None)
 stats.update(unknown=sum(r["state"]=="unknown" for r in findings)+int(not amcheck)+int(not files),
              checks=len(findings),amcheck=int(amcheck))
 print(json.dumps(stats))
' <ops/nt548/db_check.py 2>/dev/null || true
fi
"""


def backup(session):
    account = session.client("sts", region_name=REGION).get_caller_identity()["Account"]
    s3 = session.client("s3", region_name=REGION)
    pages = s3.get_paginator("list_objects_v2").paginate(
        Bucket=dash.STACK + "-tfstate-" + account, Prefix="db-backup/")
    objects = {o["Key"]: o for p in pages for o in p.get("Contents", [])}
    dumps = [o for k, o in objects.items() if k.endswith(".dump") and o["Size"] > 0]
    latest = max(dumps, key=lambda o: o["LastModified"], default=None)
    return dict(dumps=len(dumps), checksum=int(latest["Key"] + ".sha256" in objects) if latest else None,
                backup_hours=round((time.time()-latest["LastModified"].timestamp())/3600, 2) if latest else None)


def publish_metrics(session, sample, sent):
    """Send only fresh measured counters, at most once per hour per metric."""
    epoch = sample["epoch"]
    if not 0 <= time.time() - epoch < 150:
        return sent
    values = {}
    if sample.get("checks") and sample.get("DbPendingMigrations") is not None:
        values["DbCheckFailures"] = sample.get("DbCheckFailures")
    if sample.get("dumps"):
        values["DbBackupAgeHours"] = sample.get("backup_hours")
    batch = [
        dict(MetricName=key, Value=value, Timestamp=dt.datetime.fromtimestamp(epoch, dt.timezone.utc),
             Dimensions=[dict(Name="Stack", Value=dash.STACK)])
        for key, value in values.items()
        if value is not None and math.isfinite(value) and value >= 0 and epoch - sent.get(key, 0) >= 3600
    ]
    if not batch:
        return sent
    session.client("cloudwatch", region_name=REGION).put_metric_data(Namespace="NT548/DB", MetricData=batch)
    return {**sent, **{item["MetricName"]: epoch for item in batch}}


def collect():
    session = dash.lab_session()
    ec2 = session.client("ec2", region_name=REGION)
    result = ec2.describe_instances(Filters=[{"Name": "tag:Name", "Values": [dash.STACK + "-blue"]},
                                             {"Name": "instance-state-name", "Values": ["running"]}])
    nodes = [node for r in result["Reservations"] for node in r["Instances"]]
    if not nodes:
        raise RuntimeError("Blue is unavailable")
    node = max(nodes, key=lambda n: n["LaunchTime"])["InstanceId"]
    ssm = session.client("ssm", region_name=REGION)
    job = ssm.send_command(InstanceIds=[node], DocumentName="AWS-RunShellScript", TimeoutSeconds=35,
                           Parameters={"commands": [PROBE + CHECK], "executionTimeout": ["30"]})["Command"]["CommandId"]
    for _ in range(23):
        time.sleep(1.4)
        try:
            out = ssm.get_command_invocation(CommandId=job, InstanceId=node)
        except ssm.exceptions.InvocationDoesNotExist:
            continue
        if out["Status"] == "Success":
            break
        if out["Status"] not in ("Pending", "InProgress", "Delayed"):
            raise RuntimeError("Probe unavailable")
    else:
        raise TimeoutError()
    lines = out["StandardOutputContent"].strip().splitlines()
    data = json.loads(lines[0])
    if len(lines) == 2:
        data.update(json.loads(lines[1]))
    try:
        data.update(backup(session))
    except Exception:
        pass
    if not all(x is None or isinstance(x, (float, int)) and math.isfinite(x) for x in data.values()):
        raise ValueError("Expected aggregate counters")
    identity = str((data.pop("boot"), data.pop("reset_at")))
    data["series"] = hashlib.sha256(identity.encode()).hexdigest()[:12]
    data["tested"] = dash.stamp(dt.datetime.fromtimestamp(data["epoch"], dash.TZ))
    return data


def append(history, data):
    data = dict(data)
    if history:
        prev = history[-1]
        delta = data["epoch"] - prev["epoch"]
        if delta <= 0:
            return history
        if data["series"] == prev["series"] and delta <= 150:
            for key in ("commits", "rollbacks", "deadlocks"):
                change = data[key] - prev[key]
                if change >= 0:
                    data[key + "_delta"] = change
            data["seconds"] = delta
    total = data["hits"] + data["reads"]
    data["cache_pct"] = round(data["hits"] * 100 / total, 2) if total else None
    return [*history[-359:], data]


if __name__ == "__main__":
    samples = append(json.loads(HISTORY.read_text()) if HISTORY.exists() else [], collect())
    HISTORY.parent.mkdir(parents=True, exist_ok=True)
    HISTORY.with_suffix(".tmp").write_text(json.dumps(samples), encoding="utf-8")
    HISTORY.with_suffix(".tmp").replace(HISTORY)
    print(samples[-1])
