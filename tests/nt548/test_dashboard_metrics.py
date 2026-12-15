"""The dashboard only publishes fresh lab measurements, never synthetic values."""
import shlex
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops/nt548"))
import ops_database as db


def test_read_only_check_reaches_python_as_one_argument():
    command = db.CHECK.split("docker exec", 1)[1].split("<ops/nt548/db_check.py", 1)[0]
    args = shlex.split(command)
    assert "default_transaction_read_only=on" in args[args.index("-e") + 1]
    script, = args[args.index("-c") + 1:]
    compile(script, "db_probe", "exec")
    assert "extname=%s" in script and '("amcheck",)' in script


@pytest.fixture
def sample(monkeypatch):
    monkeypatch.setattr(db.time, "time", lambda: 10005)
    return dict(epoch=10000, checks=13, DbCheckFailures=0, DbPendingMigrations=0, dumps=1, backup_hours=0.75)


def test_cloudwatch_measurements(sample):
    session = Mock()
    sent = db.publish_metrics(session, sample, {})
    assert sent == {"DbCheckFailures": 10000, "DbBackupAgeHours": 10000}
    session.client.assert_called_once_with("cloudwatch", region_name="us-east-1")
    put = session.client.return_value.put_metric_data
    assert put.call_args.kwargs["Namespace"] == "NT548/DB"
    rows = put.call_args.kwargs["MetricData"]
    assert {m["MetricName"]: m["Value"] for m in rows} == {"DbCheckFailures": 0, "DbBackupAgeHours": 0.75}
    assert all(m["Dimensions"] == [{"Name": "Stack", "Value": "nt548-e2e"}] for m in rows)
    assert all(m["Timestamp"].timestamp() == 10000 for m in rows)
    assert db.publish_metrics(session, sample, sent) == sent
    put.assert_called_once()


@pytest.mark.parametrize("change", [dict(epoch=9800), dict(epoch=11000), dict(checks=0, dumps=0),
                                    dict(DbPendingMigrations=None, backup_hours=None),
                                    dict(DbCheckFailures=None, backup_hours=float("nan"))])
def test_no_invented_measurements(sample, change):
    session = Mock()
    assert db.publish_metrics(session, {**sample, **change}, {}) == {}
    session.client.assert_not_called()


def test_new_backup_while_checks_are_not_due(sample):
    session = Mock()
    first = db.publish_metrics(session, {**sample, "dumps": 0}, {"DbCheckFailures": 6400})
    assert first == {"DbCheckFailures": 10000}
    db.publish_metrics(session, sample, first)
    batch = session.client.return_value.put_metric_data.call_args.kwargs["MetricData"]
    assert [m["MetricName"] for m in batch] == ["DbBackupAgeHours"]


def test_failed_upload_is_not_recorded(sample):
    session = Mock()
    session.client.return_value.put_metric_data.side_effect = RuntimeError("offline")
    sent = {}
    with pytest.raises(RuntimeError):
        db.publish_metrics(session, sample, sent)
    assert not sent
