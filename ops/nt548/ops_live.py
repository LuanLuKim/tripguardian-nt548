"""Loopback-only console. Optional hourly DB metrics to CloudWatch. All drills are local."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import secrets
import subprocess
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import canary_watch
import defense_demo
import ops_dashboard as dash
import ops_database as database

HERE = Path(__file__).resolve().parent
ROOT = HERE / "state/e2e"
CACHE = ROOT / "dashboard-last.json"
SENT = ROOT / "dashboard-metric-times.json"
TOKEN = secrets.token_urlsafe(24)
LOCK = threading.RLock()
JOBS = {}
ORIGIN = "http://127.0.0.1:8548"
CASES = ("deploy_500", "llm_slow", "llm_errors", "traffic", "database")
WAKE = threading.Event()


def now():
    return dash.stamp(dt.datetime.now(dash.TZ))


def read(path, fallback=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return fallback


def save(path, obj):
    tmp = path.with_suffix(".part")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, allow_nan=False), encoding="utf-8")
    os.replace(tmp, path)


def update(**fields):
    with LOCK:
        JOBS.update(fields)


def refresh():
    try:
        snapshot = dash.cloudwatch()
        if not snapshot["alarms"] or not any(
            v is not None for colors in snapshot["samples"].values() for values in colors.values() for v in values
        ):
            raise ValueError("Missing stack")
        save(CACHE, snapshot)
        update(aws=snapshot, mode="live")
    except Exception as exc:
        print("CloudWatch:", type(exc).__name__, flush=True)
        update(mode="offline")


def refresh_db():
    try:
        sample = database.collect()
        history = database.append(JOBS["history"], sample)
        save(database.HISTORY, history)
        update(history=history, dbMode="live")
    except Exception as exc:
        print("Database:", type(exc).__name__, flush=True)
        update(dbMode="offline")
        return
    if JOBS.get("publish") and JOBS["mode"] == "live":
        try:
            sent = read(SENT, {})
            times = database.publish_metrics(dash.lab_session(), sample, sent)
            if times != sent:
                save(SENT, times)
            update(publishError=False)
        except Exception as exc:
            print("CloudWatch upload:", type(exc).__name__, flush=True)
            update(publishError=True)


def poll():
    failures = 0
    while True:
        start = time.monotonic()
        WAKE.clear()
        update(checking=True)
        refresh()
        refresh_db()
        with LOCK:
            failures = failures + 1 if JOBS["mode"] == JOBS["dbMode"] == "offline" else 0
            update(checking=False)
        export()
        WAKE.wait(max(5, (180 if failures >= 3 else 60) - (time.monotonic() - start)))


def canary():
    import httpx

    cfg = canary_watch.load_config(HERE / "canary.yaml")
    old, new = canary_watch.Stats(), canary_watch.Stats()
    points = []
    # Isolated HTTP transport, no network traffic. Every fifth Green request fails.
    def handler(req):
        fail = req.url.path == "/green" and new.n % 5 == 0
        return httpx.Response(500 if fail else 200)

    def batch(client, weight):
        errors = 0
        for i in range(50):
            green = i % 100 < weight // 2
            response = client.get("/green" if green else "/blue")
            stats = new if green else old
            stats.n += 1
            stats.n5xx += int(response.status_code >= 500)
            errors += int(response.status_code >= 500)
        return errors

    with httpx.Client(transport=httpx.MockTransport(handler), base_url="http://simulation.invalid") as client:
        for _ in range(2):
            points.append(batch(client, 0))
            update(points=list(points), blue=old.n, green=0, weight=0, phase="baseline")
            time.sleep(.55)
        old = canary_watch.Stats()
        for _ in range(40):
            points.append(batch(client, 10))
            choice, reason = canary_watch.decide(old, new, cfg)
            update(points=list(points), blue=old.n, green=new.n, faults=new.n5xx,
                   phase=choice, weight=10, reason=reason)
            time.sleep(.65)
            if choice != "wait":
                break
        if choice != "rollback":
            raise ValueError("Expected rollback")
        for _ in range(4):
            points.append(batch(client, 0))
            update(points=list(points), phase="verify", weight=0, blue=old.n)
            time.sleep(.55)
        if any(points[-4:]):
            raise ValueError("Recovery check failed")
        update(phase="recovered")


def evidence(sample):
    groups = [
        ("DB sessions excluding probe, server limit", ("connections", "active", "capacity", "waiting", "idle_tx")),
        ("DB size MiB, tables, estimates and cumulative buffer hit percent",
         ("size_mb", "tables", "dead_rows", "cache_pct", "invalid_indexes", "unvalidated_fk")),
        ("Read-only checks. Other release counts journeys pinned outside the current Blue release, "
         "not proof of data loss. amcheck=0 means not checked.",
         ("DbCheckFailures", "DbCheckWarnings", "DbPendingMigrations", "DbOrphanRows", "other_release",
          "checks", "unknown", "amcheck")),
        ("Backup prefix. No dump means age unavailable. Checksum file presence is not restore verification",
         ("dumps", "backup_hours", "checksum")),
        ("Changes over measured interval, including monitoring activity",
         ("seconds", "commits_delta", "rollbacks_delta", "deadlocks_delta")),
    ]
    return {"E" + str(i): label + " " + json.dumps({k: sample.get(k) for k in keys})
            for i, (label, keys) in enumerate(groups, 1)}


def explain(case):
    from aiops import incident
    if case == "database":
        sample = JOBS["history"][-1]
        facts = evidence(sample)
        scope = ("PostgreSQL lab aggregate snapshot. Explain the most important risk and a concrete next check. "
                 "Never assume an alarm, root cause, restore, or data loss. Null means unknown. "
                 "No dump is different from a backup age of zero. Cite the relevant evidence.")
    else:
        report = incident.build(*incident.demo(case))
        facts = {e.id: e.text for e in report.evidence}
        scope = "Use only this synthetic exercise."
    prompt = incident.PROMPT + "\nWrite all summary and hypothesis text in Vietnamese. " + scope + \
        " No commands. Use at most 110 words total.\n" + "\n".join(f"{k}: {v}" for k,v in facts.items())
    result = subprocess.run(["node.exe", str(HERE / "ops_explain.cjs")], text=True, encoding="utf-8",
                            input=json.dumps({"prompt": prompt}), capture_output=True)
    if result.returncode:
        raise RuntimeError("Local provider unavailable")
    answer, why = incident.check_llm(result.stdout, set(facts))
    if not answer:
        raise ValueError(why)
    if case == "database":
        answer.update(tested=sample["tested"], facts=facts, generated=now())
    save(ROOT / ("dashboard-" + case + ".json"), answer)
    with LOCK:
        JOBS["saved"][case] = answer
        update(answer=answer)


def work(action):
    try:
        if action == "data":
            rows = []

            def collect(row):
                rows.append(row)
                update(rows=list(rows))
                time.sleep(.65)

            rows = defense_demo.dataops(collect)
            result = dict(rows=rows, tested=now())
            save(ROOT / "dashboard-data-result.json", result)
            update(lastData=result)
        elif action == "canary":
            canary()
        elif action in CASES:
            explain(action)
        else:
            raise ValueError()
        update(done=now())
        export()
    except (Exception, SystemExit) as err:
        update(error=type(err).__name__)
    finally:
        update(busy=False)


def page(offline=False):
    text = dash.OUT.read_text(encoding="utf-8")
    raw = re.search(r'<script id="payload" type="application/json">(.*?)</script>', text, re.S)[1]
    view = (HERE / "ops_dashboard.html").read_text(encoding="utf-8")
    js = (HERE / "ops_live.js").read_text(encoding="utf-8")
    init = 'const ticket="' + TOKEN + '";'
    if offline:
        with LOCK:
            data = {k: JOBS[k] for k in ("aws", "history", "saved", "lastData")}
            data.update(mode="offline", dbMode="offline", enabled=False, busy=False)
            init = 'const ticket="";window.cachedDemo=' + json.dumps(data, allow_nan=False).replace("<", r"\u003c") + ";"
    return view.replace("__NT548_DATA__", raw).replace("</html>", '<script>' + init +
        '\n' + js + '</script></html>').encode("utf-8")


def export():
    target = ROOT / "NT548_Offline.html"
    try:
        with LOCK:
            target.with_suffix(".part").write_bytes(page(offline=True))
            os.replace(target.with_suffix(".part"), target)
    except OSError as exc:
        print("Offline export:", type(exc).__name__, flush=True)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def respond(self, status, body=b"", content="application/json"):
        self.send_response(status)
        self.send_header("Content-Type", content + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def allowed(self):
        return "http://" + self.headers.get("Host", "") == ORIGIN

    def do_GET(self):
        if not self.allowed():
            return self.respond(403)
        if self.path == "/":
            return self.respond(200, page(), "text/html")
        if self.path == "/api/state" and self.headers.get("X-Demo") == TOKEN:
            with LOCK:
                raw = json.dumps(JOBS, allow_nan=False).encode()
            return self.respond(200, raw)
        return self.respond(404)

    def do_POST(self):
        if not self.allowed() or self.headers.get("Origin") != ORIGIN or self.headers.get("X-Demo") != TOKEN:
            return self.respond(403)
        if self.path == "/api/refresh":
            if not JOBS["enabled"] or JOBS.get("checking"):
                return self.respond(409)
            WAKE.set()
            return self.respond(202, b"{}")
        if self.path not in ["/api/" + k for k in ("canary", "data", *CASES)]:
            return self.respond(404)
        action = self.path[5:]
        with LOCK:
            if JOBS.get("busy") or (action=="database" and not JOBS["history"]):
                return self.respond(409)
            update(action=action, busy=True, started=now(), done=None, phase="starting", error=None, points=[],
                   rows=[], answer=None, weight=0, blue=0, green=0, faults=0, reason="")
            threading.Thread(target=work, args=(action,), daemon=True).start()
        self.respond(202, b"{}")


def load_state(enabled, publish=False):
    update(aws=read(CACHE, read(ROOT / "dashboard-cloudwatch.json")), db=read(ROOT / "dashboard-postgres.json"),
           enabled=enabled, publish=publish, history=read(database.HISTORY, []), checking=False,
           lastData=read(ROOT / "dashboard-data-result.json"),
           dbMode="connecting" if enabled else "offline",
           mode="connecting" if enabled else "offline", busy=False,
           saved={k: read(ROOT / ("dashboard-" + k + ".json")) for k in CASES})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--aws", action="store_true")
    parser.add_argument("--publish-db", action="store_true", help="Publish DB failures and dump age to the lab hourly")
    parser.add_argument("--open", action="store_true")
    parser.add_argument("--export", action="store_true")
    args = parser.parse_args()
    ROOT.mkdir(parents=True, exist_ok=True)
    if args.publish_db and (not args.aws or args.export):
        parser.error("--publish-db requires --aws without --export")
    load_state(args.aws, args.publish_db)
    if args.export:
        export()
        raise SystemExit()
    try:
        server = ThreadingHTTPServer(("127.0.0.1", 8548), Handler)
    except OSError:
        if not args.open:
            raise
        import http.client
        local = http.client.HTTPConnection("127.0.0.1", 8548, timeout=4)
        local.request("GET", "/")
        existing = local.getresponse()
        if existing.status != 200 or b"const ticket=" not in existing.read(1500000):
            raise RuntimeError("Port in use")
        local.close()
        webbrowser.open(ORIGIN + "/#database")
        raise SystemExit()
    export()
    if args.aws:
        threading.Thread(target=poll, daemon=True).start()
    print(ORIGIN, flush=True)
    if args.open:
        webbrowser.open(ORIGIN + "/#database")
    server.serve_forever()
