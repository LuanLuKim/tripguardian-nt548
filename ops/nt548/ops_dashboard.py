"""Run local NT548 rehearsals and build a portable report, optionally reading CloudWatch."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path

import defense_demo

HERE = Path(__file__).resolve().parent
OUT = HERE.parents[1] / "docs/reports/NT548_Dashboard.html"
TZ = dt.timezone(dt.timedelta(hours=7))
STACK = "nt548-e2e"


def stamp(t):
    return t.astimezone(TZ).strftime("%d/%m/%Y %H:%M:%S")


def lab_session():
    sdk = HERE / "state/e2e/luna-sdk"
    if sdk.is_dir() and str(sdk) not in sys.path:
        sys.path.insert(0, str(sdk))
    import boto3

    session = boto3.Session()
    profiles = session.available_profiles
    if not os.environ.get("AWS_PROFILE") and len(profiles) == 1 and "default" not in profiles:
        session = boto3.Session(profile_name=profiles[0])
    return session


def cloudwatch():
    cw = lab_session().client("cloudwatch", region_name="us-east-1")
    widgets = json.loads(cw.get_dashboard(DashboardName=STACK)["DashboardBody"])["widgets"]
    alarms = cw.describe_alarms(AlarmNamePrefix=STACK + "-")["MetricAlarms"]
    end = dt.datetime.now(TZ).replace(second=0, microsecond=0)
    start = end - dt.timedelta(hours=3)
    queries = []
    labels = {}
    for widget in widgets:
        if widget["type"] != "metric":
            continue
        props = widget["properties"]
        for row in props["metrics"]:
            namespace, metric, *rest = row
            tag = rest.pop()["label"]
            if metric not in {"RequestCount", "TargetResponseTime", "HealthyHostCount", "HTTPCode_Target_5XX_Count",
                              "DbBackupAgeHours", "DbCheckFailures", "CPUUtilization"}:
                continue
            if tag not in {"blue", "green", "DbCheckFailures", "DbBackupAgeHours"}:
                continue
            key = "m" + str(len(queries))
            labels[key] = (metric, tag)
            dimensions = [dict(Name=k, Value=v) for k, v in zip(rest[::2], rest[1::2])]
            query = dict(Namespace=namespace, MetricName=metric, Dimensions=dimensions)
            # Keep the sample minute rather than the beginning of an hourly alarm bucket.
            period = 60 if namespace == "NT548/DB" else props["period"]
            queries.append(dict(Id=key, MetricStat=dict(Metric=query, Period=period, Stat=props["stat"])))
    samples = {}
    for page in cw.get_paginator("get_metric_data").paginate(MetricDataQueries=queries, StartTime=start, EndTime=end):
        for item in page["MetricDataResults"]:
            if item["StatusCode"] not in ("Complete", "PartialData"):
                raise RuntimeError("Unable to read AWS metric")
            metric, tag = labels[item["Id"]]
            values = samples.setdefault(metric, {}).setdefault(tag, [None] * 180)
            for when, value in zip(item["Timestamps"], item["Values"]):
                i = int((when - start).total_seconds() // 60)
                if 0 <= i < 180:
                    values[i] = round(value, 5)
    history = cw.describe_alarm_history(AlarmName=STACK + "-blue-unhealthy", HistoryItemType="StateUpdate",
                                        StartDate=start, EndDate=end)["AlarmHistoryItems"]
    return dict(start=stamp(start), end=stamp(end), samples=samples, widgets=len(widgets),
                alarms={a["AlarmName"]: a["StateValue"] for a in alarms},
                history=[dict(time=stamp(e["Timestamp"]), state=e["HistorySummary"]) for e in reversed(history)])


def scenarios():
    from aiops import incident

    cases = {}
    for case in ("deploy_500", "llm_slow", "llm_errors", "traffic"):
        alarm, series, logs, deploys, traces = incident.demo(case)
        report = incident.build(alarm, series, logs, deploys, traces)
        flags = incident.detect.detect(series, train=len(series.values) // 2)
        hits = {k: next((i for i, flag in enumerate(v) if flag), None) for k, v in flags.items()}
        index = int((report.started.timestamp() - series.t0) / series.step_s)
        if hits["combined"] != index:
            raise ValueError("Detector and report disagree")
        stats = report.of("metric")[0].facts
        hypotheses, commands = incident.rules(report)
        cases[case] = dict(values=series.values.round(5).tolist(), hits=hits, at=index,
                           before=stats["before"], after=stats["since"], logs=logs,
                           evidence=[dict(id=e.id, kind=e.kind, text=e.text) for e in report.evidence],
                           hypotheses=hypotheses, suggestions=[c["why"] for c in commands])
    return cases


def build(aws):
    data = defense_demo.dataops()
    cases = scenarios()
    payload = dict(tested=stamp(dt.datetime.now(TZ)), data=data, cases=cases, aws=aws)
    raw = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")).replace("<", r"\u003c")
    view = (HERE / "ops_dashboard.html").read_text(encoding="utf-8")
    if view.count("__NT548_DATA__") != 1:
        raise ValueError("Missing template slot")
    return view.replace("__NT548_DATA__", raw).encode("utf-8")


def save(content, target=OUT):
    tmp = target.with_suffix(".html.tmp")
    tmp.write_bytes(content)
    os.replace(tmp, target)
    print("Report ready:", target.name, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--aws", action="store_true", help="Read the NT548 lab dashboard using the local AWS profile")
    args = parser.parse_args()
    cache = HERE / "state/e2e/dashboard-cloudwatch.json"
    if args.aws:
        snapshot = cloudwatch()
        cache.parent.mkdir(exist_ok=True, parents=True)
        cache.write_text(json.dumps(snapshot), encoding="utf-8")
        save(build(snapshot), cache.with_name("NT548_CloudWatch.html"))
    else:
        save(build(None))
