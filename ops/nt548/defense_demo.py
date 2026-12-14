"""Rehearse NT548 locally using real release gates and synthetic incidents.

No AWS calls, model calls, issue posting, or changes to deployed releases.
"""
import argparse
import contextlib
import io
import json
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SAMPLES = HERE / "state" / "e2e" / "defense-1214"


def dataops(on_step=None):
    import data_release

    if not (SAMPLES / "releases.json").is_file():
        if SAMPLES.exists():
            raise SystemExit("Incomplete sample directory. Inspect it before preparing another run.")
        subprocess.run([sys.executable, str(HERE / "sample-data" / "make.py"),
                        "--out", str(SAMPLES), "--broken"], check=True)
    print("DATAOPS | synthetic releases, isolated local directory")
    results = []
    with tempfile.TemporaryDirectory(prefix="nt548-defense-") as tmp:
        live = Path(tmp)
        for label, alias, blocked in [
            ("BASELINE", "r-a", None), ("LOSS", "r-b-drop", "drop"),
            ("MISSING COORDINATES", "r-b-nocoords", "schema"),
            ("PUBLISH", "r-b", None), ("ROLLBACK", "r-a", None),
        ]:
            source = SAMPLES / alias
            previous = data_release.release_of(live) if (live / "releases/current").exists() else None
            print(f"\n{label}  {alias}", flush=True)
            log = io.StringIO()
            rejected = False
            try:
                with contextlib.redirect_stdout(log):
                    data_release.stage(live, [], source)
            except SystemExit as exc:
                if not blocked or "data_check refused" not in str(exc):
                    raise
                rejected = True
            lines = [line.strip() for line in log.getvalue().splitlines()]
            failures = [line for line in lines if line.startswith("fail ")]
            for line in failures or [line for line in lines if " drop " in line]:
                print("  " + line)
            current = data_release.release_of(live)
            if blocked:
                if not rejected or current != previous or not any(x.split()[1] == blocked for x in failures):
                    raise RuntimeError("Expected the gate to refuse the candidate and preserve the release")
            elif current.name != data_release.release_of(source).name:
                raise RuntimeError("Unexpected active release")
            status = "BLOCKED" if rejected else "OK"
            count = len(data_release.served(live))
            print(f"  {status} | current = {current.name} | {count} places")
            checks = []
            for line in lines:
                parts = line.split(maxsplit=2)
                if len(parts) >= 2 and parts[0] in {"pass", "fail", "skip"}:
                    checks.append(dict(status=parts[0], check=parts[1], detail=parts[2] if len(parts) == 3 else ""))
            results.append(dict(alias=alias, candidate=len(data_release.served(source)), active=count,
                                release=current.name, blocked=rejected, checks=checks))
            if on_step:
                on_step(results[-1])
    return results


def aiops(case):
    from aiops import incident

    alarm, series, logs, deploys, traces = incident.demo(case)
    print(f"AIOPS | synthetic {case} | {len(series.values)} one-minute samples", flush=True)
    report = incident.build(alarm, series, logs, deploys, traces)
    print(incident.write(report))
    print("No commands executed. No GitHub issue posted.")
    archive = SAMPLES / "blue-history.json"
    if archive.is_file():
        history = json.loads(archive.read_text(encoding="utf-8"))
        print("\nSEPARATE AWS RECORD | historical, unrelated to the synthetic incident")
        print(history["source"], history["alarm"], history["metric"], "as of", history["read_at"])
        for event in history["history"]:
            print(event["time"], event["state"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("section", choices=["dataops", "aiops"])
    parser.add_argument("--case", choices=["deploy_500", "llm_slow", "llm_errors", "traffic"], default="deploy_500")
    args = parser.parse_args()
    if args.section == "dataops":
        dataops()
    else:
        aiops(args.case)
