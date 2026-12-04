"""ops/nt548/model_canary.py (#17): the gate, the 10 -> 50 -> 100 steps and the rollback, over the real gateway and fakes."""

import argparse
import contextlib
import importlib.util
import random
import sys
from pathlib import Path

import httpx
import pytest
import yaml

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]


def load(name: str, path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod  # dataclasses look their module up there
    spec.loader.exec_module(mod)
    return mod


fake = load("llm_fake", "ops/nt548/llm_fake/server.py")
gw = load("model_gateway", "scripts/model_gateway.py")
mc = load("model_canary", "ops/nt548/model_canary.py")

V1, V2 = "http://llm-v1:8000", "http://llm-v2:8000"
CFG = yaml.safe_load((ROOT / "ops/nt548/eval_gate.yaml").read_text(encoding="utf-8"))


class Dispatch(httpx.AsyncBaseTransport):
    """Each host to its in-process app; a host mapped to None refuses the connection (a version that is down)."""

    def __init__(self, apps: dict):
        self.apps = {h: httpx.ASGITransport(app=a) if a is not None else None for h, a in apps.items()}

    async def handle_async_request(self, request):
        target = self.apps[request.url.host]
        if target is None:
            raise httpx.ConnectError("connection refused", request=request)
        return await target.handle_async_request(request)


class Stack:
    """Fakes v1 and v2 behind gateways built per weight; `kill_v2` takes v2 down for the gateways built after it."""

    def __init__(self, v2: "fake.Settings"):
        self.apps = {"llm-v1": fake.create_app(fake.Settings(version="v1")), "llm-v2": fake.create_app(v2)}

    def kill_v2(self) -> None:
        self.apps["llm-v2"] = None

    @contextlib.contextmanager
    def gateway(self, w1: float, w2: float):
        app = gw.build_app(V1, [f"{V1}@{w1:g}", f"{V2}@{w2:g}"], "", transport=Dispatch(dict(self.apps)),
                           rng=random.Random(3), clock=lambda: 0.0)
        with TestClient(app) as client:
            yield client

    def direct_v2(self):
        return TestClient(self.apps["llm-v2"]) if self.apps["llm-v2"] is not None else None


def run(v2: "fake.Settings", n: int = 100, kill_after_gate: bool = False) -> dict:
    stack = Stack(v2)
    hook = stack.kill_v2 if kill_after_gate else None
    return mc.canary(stack.gateway, V1, V2, stack.direct_v2(), CFG, [10, 50, 100], n, hook)


def test_good_v2_goes_10_50_100_and_is_promoted():
    r = run(fake.Settings(version="v2"))
    assert r["gate"]["pass"] and r["outcome"] == "promote" and (r["w1"], r["w2"]) == (0, 100)
    assert [s["w2"] for s in r["steps"]] == [10, 50, 100] and all(s["pass"] for s in r["steps"])
    assert 0 < r["steps"][0]["v2_calls"] < r["steps"][1]["v2_calls"] < r["steps"][2]["v2_calls"] == 100
    assert r["steps"][2]["v1_calls"] == 0 and r["rollback_check"] is None


def test_v2_with_errors_is_blocked_at_the_gate_and_never_gets_traffic():
    r = run(fake.Settings(version="v2", error_rate=0.3, seed=1))
    assert not r["gate"]["pass"] and r["outcome"] == "blocked" and r["w2"] == 0 and r["steps"] == []


def test_v2_that_breaks_json_is_blocked_at_the_gate():
    r = run(fake.Settings(version="v2", bad_json_rate=1.0, seed=1))
    assert r["outcome"] == "blocked" and any("valid" in why for why in r["gate"]["why"])


def test_v2_down_mid_canary_rolls_back_and_callers_see_no_error():
    """v2 passes the gate, then dies: the gateway cools it down so callers get v1; the canary sees it and rolls back."""
    r = run(fake.Settings(version="v2"), kill_after_gate=True)
    first = r["steps"][0]
    assert r["outcome"] == "rollback" and len(r["steps"]) == 1 and (r["w1"], r["w2"]) == (100, 0)
    assert first["v2_not_200"] == first["v2_calls"] >= 1 and first["caller_errors"] == 0
    check = r["rollback_check"]
    assert check["pass"] and check["v2_calls"] == 0 and check["caller_errors"] == 0 and check["w2"] == 0


def test_v2_that_slips_past_the_gate_is_rolled_back_at_10():
    """Errors the gate's small sample may miss still show in the canary's own counts."""
    stack = Stack(fake.Settings(version="v2"))
    healthy = stack.direct_v2()
    stack.apps["llm-v2"] = fake.create_app(fake.Settings(version="v2", error_rate=0.5, seed=2))
    r = mc.canary(stack.gateway, V1, V2, healthy, CFG, [10, 50, 100], 200)
    assert r["outcome"] == "rollback" and r["steps"][0]["v2_not_200"] > 0 and not r["steps"][0]["pass"]
    assert any("v2 not-200" in why for why in r["steps"][0]["why"])


def test_metrics_parsing_and_p95_from_buckets():
    text = "\n".join([
        f'gateway_requests_total{{model="gemma26b-a4b",upstream="{V1}",status="200"}} 90',
        f'gateway_requests_total{{model="gemma26b-a4b",upstream="{V2}",status="200"}} 8',
        f'gateway_requests_total{{model="gemma26b-a4b",upstream="{V2}",status="error"}} 2',
        f'gateway_requests_total{{model="clef-flash",upstream="{V1}",status="200"}} 5',
        f'gateway_upstream_latency_seconds_bucket{{model="gemma26b-a4b",upstream="{V2}",le="0.05"}} 5',
        f'gateway_upstream_latency_seconds_bucket{{model="gemma26b-a4b",upstream="{V2}",le="0.1"}} 9',
        f'gateway_upstream_latency_seconds_bucket{{model="gemma26b-a4b",upstream="{V2}",le="0.25"}} 10',
        f'gateway_upstream_latency_seconds_bucket{{model="gemma26b-a4b",upstream="{V2}",le="+Inf"}} 10',
    ])
    per = mc.parse_metrics(text)
    assert per[V1]["status"] == {"200": 90} and per[V2]["status"] == {"200": 8, "error": 2}
    assert mc.p95_ms(per[V2]["buckets"]) == 250 and mc.p95_ms([]) is None


def test_report_and_steps_argument():
    r = run(fake.Settings(version="v2"), kill_after_gate=True)
    text = mc.report(r)
    assert "| 10 % | 90 / 10 |" in text and "| rollback check | 100 / 0 |" in text and "**rollback**" in text
    assert mc.parse_steps("10,50,100") == [10, 50, 100]
    for bad in ("50,10", "0,100", "10,120", ""):
        with pytest.raises(argparse.ArgumentTypeError):
            mc.parse_steps(bad)
