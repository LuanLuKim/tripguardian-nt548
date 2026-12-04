"""Model canary (#17): eval gate, then 10 -> 50 -> 100 % of the gateway's traffic to a new model version, or back to 0.

    python ops/nt548/model_canary.py --v1 http://127.0.0.1:8001 --v2 http://127.0.0.1:8002 [--steps 10,50,100]
        [--requests 200] [--after-gate "kill 1234"] [--md table.md] [--out run.json] [--env weights.env]

1. Eval gate (#16, ops/nt548/eval_gate.py) on v2, called directly. Red: v2 stays at weight 0, exit 1.
2. Each step w: scripts/model_gateway.py starts with v1@(100-w) and v2@w, as Compose does with LLM_WEIGHT_V1 /
   LLM_WEIGHT_V2; --requests calls go through it; per-upstream counts and latency come from its /metrics. A step fails
   when more than max_errors of v2's answers are not 200 (a refused connection counts), when v2's p95 is over
   max_p95_ms (both thresholds from eval_gate.yaml), when callers saw more than max_errors errors, or when v2 got
   no call at all although its weight is above 0.
3. A failed step rolls back: the gateway at v1@100 v2@0, checked with one more batch that must all go to v1 with no
   caller error. Every step green: v2 is at 100 (promote).

Exit 0 on promote, 1 when the gate blocks or a step rolls back. --env writes LLM_WEIGHT_V1 / LLM_WEIGHT_V2 for
ops/nt548/compose/app.yml. --after-gate runs a shell command once the gate passed (the drill that kills v2 mid-canary).
"""

from __future__ import annotations

import argparse
import contextlib
import json
import re
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx
import yaml

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
import eval_gate  # sibling script, not a package

MODEL = "gemma26b-a4b"
# A gateway for weights (v1, v2), as a context manager that yields a client on its base URL.
GatewayFactory = Callable[[float, float], contextlib.AbstractContextManager[httpx.Client]]

REQUESTS_RE = re.compile(r'^gateway_requests_total\{model="([^"]*)",upstream="([^"]*)",status="([^"]*)"\} (\S+)$')
BUCKET_RE = re.compile(r'^gateway_upstream_latency_seconds_bucket\{model="([^"]*)",upstream="([^"]*)",le="([^"]*)"\} (\S+)$')


def parse_metrics(text: str, model: str = MODEL) -> dict[str, dict]:
    """Per upstream URL: {"status": {status: n}, "buckets": [(le, cumulative n), ...]} from the gateway's /metrics."""
    out: dict[str, dict] = {}
    for line in text.splitlines():
        if m := REQUESTS_RE.match(line):
            if m[1] == model:
                row = out.setdefault(m[2], {"status": {}, "buckets": []})
                row["status"][m[3]] = row["status"].get(m[3], 0) + int(float(m[4]))
        elif (m := BUCKET_RE.match(line)) and m[1] == model:
            row = out.setdefault(m[2], {"status": {}, "buckets": []})
            row["buckets"].append((float("inf") if m[3] == "+Inf" else float(m[3]), int(float(m[4]))))
    return out


def p95_ms(buckets: list[tuple[float, int]]) -> float | None:
    """Upper bound of the histogram bucket that holds the 95th percentile, in ms; None without a sample."""
    if not buckets or buckets[-1][1] == 0:
        return None
    total = max(n for _, n in buckets)
    for le, n in sorted(buckets):
        if n >= 0.95 * total:
            return le * 1000
    return None


def drive(client: httpx.Client, cases: list[dict], n: int) -> tuple[int, int]:
    """n calls through the gateway, cycling through the eval cases. Returns (calls, caller errors)."""
    errors = 0
    for i in range(n):
        case = cases[i % len(cases)]
        body = {"model": MODEL, "messages": [{"role": "user", "content": case["text"]}], "max_tokens": 256}
        if case.get("json"):
            body["response_format"] = {"type": "json_object"}
        try:
            errors += client.post("/v1/chat/completions", json=body, timeout=15).status_code != 200
        except httpx.HTTPError:
            errors += 1
    return n, errors


def run_step(gateway: GatewayFactory, v1: str, v2: str, w2: float, cases: list[dict], n: int, thresholds: dict) -> dict:
    with gateway(100 - w2, w2) as client:
        calls, caller_errors = drive(client, cases, n)
        per = parse_metrics(client.get("/metrics").text)
    s1, s2 = per.get(v1, {"status": {}, "buckets": []}), per.get(v2, {"status": {}, "buckets": []})
    v2_calls = sum(s2["status"].values())
    v2_bad = v2_calls - s2["status"].get("200", 0)
    step = {"w1": 100 - w2, "w2": w2, "calls": calls, "caller_errors": caller_errors,
            "v1_calls": sum(s1["status"].values()), "v2_calls": v2_calls, "v2_not_200": v2_bad,
            "v2_p95_ms": p95_ms(s2["buckets"])}
    why = []
    if w2 > 0 and v2_calls == 0:
        why.append("v2 got no call")
    if v2_calls and v2_bad / v2_calls > thresholds["max_errors"]:
        why.append(f"v2 not-200 {v2_bad / v2_calls:.0%} > {thresholds['max_errors']:.0%}")
    if step["v2_p95_ms"] is not None and step["v2_p95_ms"] > thresholds["max_p95_ms"]:
        why.append(f"v2 p95 <= {step['v2_p95_ms']:g} ms > {thresholds['max_p95_ms']} ms")
    if caller_errors / calls > thresholds["max_errors"]:
        why.append(f"caller errors {caller_errors / calls:.0%} > {thresholds['max_errors']:.0%}")
    return {**step, "pass": not why, "why": why}


def canary(gateway: GatewayFactory, v1: str, v2: str, v2_direct: httpx.Client, cfg: dict, steps: list[float],
           n: int, after_gate: Callable[[], None] | None = None) -> dict:
    """The whole run: gate, steps, rollback check. Returns the record the report and the exit code are built from."""
    thresholds = cfg["thresholds"]
    gate = eval_gate.evaluate(v2_direct, cfg, MODEL)
    run: dict = {"gate": gate, "steps": [], "rollback_check": None}
    if not gate["pass"]:
        return {**run, "outcome": "blocked", "w1": 100, "w2": 0}
    if after_gate:
        after_gate()
    for w2 in steps:
        step = run_step(gateway, v1, v2, w2, cfg["cases"], n, thresholds)
        run["steps"].append(step)
        if not step["pass"]:
            check = run_step(gateway, v1, v2, 0, cfg["cases"], max(20, n // 2), thresholds)
            check["pass"] = check["v2_calls"] == 0 and check["caller_errors"] == 0
            run["rollback_check"] = check
            return {**run, "outcome": "rollback", "w1": 100, "w2": 0}
    return {**run, "outcome": "promote", "w1": 0, "w2": 100}


def report(run: dict) -> str:
    g = run["gate"]
    verdict = "pass" if g["pass"] else "FAIL: " + "; ".join(g["why"])
    lines = [(f"Eval gate on v2: {verdict} ({g['requests']} calls, valid {g['valid']:.0%}, "
              f"errors {g['errors']:.0%}, p95 {g['p95_ms']} ms)"), ""]
    rows = run["steps"] + ([run["rollback_check"]] if run["rollback_check"] else [])
    if rows:
        lines += ["| step | weight v1 / v2 | calls | to v1 | to v2 | v2 not 200 | v2 p95 ms | caller errors | verdict |",
                  "|---|---|---|---|---|---|---|---|---|"]
        for i, s in enumerate(rows):
            name = "rollback check" if run["rollback_check"] is s else f"{s['w2']:g} %"
            verdict = "pass" if s["pass"] else "FAIL" + (": " + "; ".join(s["why"]) if s["why"] else "")
            p95 = "-" if s["v2_p95_ms"] is None else f"<= {s['v2_p95_ms']:g}"
            lines.append(f"| {name} | {s['w1']:g} / {s['w2']:g} | {s['calls']} | {s['v1_calls']} | {s['v2_calls']} | "
                         f"{s['v2_not_200']} | {p95} | {s['caller_errors']} | {verdict} |")
        lines.append("")
    lines.append({"promote": "**promote**: v2 at 100 %.",
                  "rollback": "**rollback**: v2 back to 0 %, every call on v1.",
                  "blocked": "**blocked** by the eval gate: v2 stays at 0 %."}[run["outcome"]])
    return "\n".join(lines)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def process_gateway(v1: str, v2: str, cooldown: float) -> GatewayFactory:
    """The real scripts/model_gateway.py in a child process, one per step (a weight change = a restart, as in Compose)."""

    @contextlib.contextmanager
    def start(w1: float, w2: float) -> Iterator[httpx.Client]:
        port = free_port()
        cmd = [sys.executable, str(ROOT / "scripts/model_gateway.py"), "--host", "127.0.0.1", "--port", str(port),
               "--cooldown", str(cooldown), "--gemma-url", f"{v1}@{w1:g}", "--gemma-url", f"{v2}@{w2:g}",
               "--clef-url", v1]
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        client = httpx.Client(base_url=f"http://127.0.0.1:{port}")
        try:
            deadline = time.monotonic() + 30
            while True:
                try:
                    if client.get("/health", timeout=1).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                if proc.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError(f"gateway did not start: {' '.join(cmd)}")
                time.sleep(0.2)
            yield client
        finally:
            client.close()
            proc.terminate()
            proc.wait(timeout=10)

    return start


def parse_steps(text: str) -> list[float]:
    steps = [float(x) for x in text.split(",") if x.strip()]
    if not steps or any(not 0 < w <= 100 for w in steps) or steps != sorted(set(steps)):
        raise argparse.ArgumentTypeError(f"steps must rise within (0, 100], got {text!r}")
    return steps


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--v1", required=True, help="URL of the version in service")
    ap.add_argument("--v2", required=True, help="URL of the new version")
    ap.add_argument("--steps", type=parse_steps, default=[10.0, 50.0, 100.0], help="v2 weights in %%, rising")
    ap.add_argument("--requests", type=int, default=200, help="calls per step")
    ap.add_argument("--cooldown", type=float, default=10.0, help="gateway --cooldown in seconds")
    ap.add_argument("--config", type=Path, default=HERE / "eval_gate.yaml")
    ap.add_argument("--after-gate", help="shell command run once the gate passed")
    ap.add_argument("--md", type=Path, help="markdown report")
    ap.add_argument("--out", type=Path, help="JSON record")
    ap.add_argument("--env", type=Path, help="LLM_WEIGHT_V1 / LLM_WEIGHT_V2 lines")
    a = ap.parse_args(argv)
    cfg = yaml.safe_load(a.config.read_text(encoding="utf-8"))
    hook = (lambda: subprocess.run(a.after_gate, shell=True, check=True)) if a.after_gate else None
    with httpx.Client(base_url=a.v2.rstrip("/")) as direct:
        run = canary(process_gateway(a.v1, a.v2, a.cooldown), a.v1, a.v2, direct, cfg, a.steps, a.requests, hook)
    text = report(run)
    print(text)
    if a.md:
        a.md.write_text(text + "\n", encoding="utf-8")
    if a.out:
        a.out.write_text(json.dumps(run, indent=2), encoding="utf-8")
    if a.env:
        a.env.write_text(f"LLM_WEIGHT_V1={run['w1']}\nLLM_WEIGHT_V2={run['w2']}\n", encoding="utf-8")
    return 0 if run["outcome"] == "promote" else 1


if __name__ == "__main__":
    sys.exit(main())
