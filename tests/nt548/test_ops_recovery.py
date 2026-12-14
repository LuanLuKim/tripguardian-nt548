"""Regression coverage for the laptop dashboard surviving a Learner Lab reset."""
import json
from pathlib import Path

import pytest


@pytest.fixture
def app(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "ops/nt548"))
    import ops_live as server

    monkeypatch.setattr(server, "ROOT", tmp_path)
    monkeypatch.setattr(server, "CACHE", tmp_path / "snapshot.json")
    monkeypatch.setattr(server.database, "HISTORY", tmp_path / "history.json")
    monkeypatch.setattr(server, "JOBS", {})
    return server


def sample(t=100, series="first", commits=10):
    return dict(epoch=t, series=series, commits=commits, rollbacks=0, deadlocks=0, hits=12, reads=4)


def test_counter_deltas_skip_restart_and_missing_time(app):
    add = app.database.append
    history = add([], sample())
    assert add(history, sample(160, commits=18))[-1]["commits_delta"] == 8
    assert add(history, sample(160, commits=18))[-1]["cache_pct"] == 75
    for item in (sample(160, "second"), sample(160, commits=1), sample(900)):
        assert "commits_delta" not in add(history, item)[-1]
    assert add(history, sample()) == history


def test_lab_restart_and_offline_export(app, monkeypatch):
    old = {"alarms": {"one": "OK"}, "samples": {"metric": {"blue": [4]}}}
    app.save(app.CACHE, old)
    app.save(app.database.HISTORY, [sample()])
    app.save(app.ROOT / "dashboard-database.json", {"summary": "saved note"})
    app.save(app.ROOT / "dashboard-data-result.json", {"tested": "earlier", "rows": []})
    app.load_state(True)

    def unavailable():
        raise TimeoutError()

    monkeypatch.setattr(app.dash, "cloudwatch", unavailable)
    monkeypatch.setattr(app.database, "collect", unavailable)
    app.refresh()
    app.refresh_db()
    assert app.JOBS["dbMode"] == app.JOBS["mode"] == "offline"
    assert app.JOBS["aws"] == old
    assert app.JOBS["history"] == [sample()]
    app.JOBS.clear()
    app.load_state(False)
    assert app.JOBS["lastData"]["tested"] == "earlier"
    assert app.JOBS["saved"]["database"]["summary"] == "saved note"
    report = app.ROOT / "report.html"
    report.write_text('<script id="payload" type="application/json">{}</script>', encoding="utf-8")
    monkeypatch.setattr(app.dash, "OUT", report)
    page = app.page(offline=True).decode()
    assert app.TOKEN not in page and "saved note" in page
    monkeypatch.setattr(app.database, "collect", lambda: sample(160, "second", 1))
    monkeypatch.setattr(app.dash, "cloudwatch", lambda: dict(old, end="now"))
    app.refresh()
    app.refresh_db()
    assert app.JOBS["dbMode"] == app.JOBS["mode"] == "live"
    assert len(json.loads(app.database.HISTORY.read_text())) == 2
    assert app.JOBS["aws"]["end"] == "now"
    assert "commits_delta" not in app.JOBS["history"][-1]
