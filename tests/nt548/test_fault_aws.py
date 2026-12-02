"""ops/nt548/fault_aws.sh against a fake terraform (fixed outputs) and a fake aws that records every call: the ASG is
held (HealthCheck, ReplaceUnhealthy suspended) while SSM rebuilds the color, the instance is marked healthy, and the
processes are resumed on every way out (29/11: rebuilding harness alone made the ELB check fail and the ASG replaced
the instance twice)."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "ops/nt548/fault_aws.sh"
BASH = shutil.which("bash")
if not BASH or (os.name == "nt" and "system32" in BASH.lower()):  # WSL's bash.exe cannot see these paths
    pytest.skip("needs a POSIX bash", allow_module_level=True)

FAKE_TF = r'''
import json
print(json.dumps({k: {"value": v} for k, v in {
    "asg_name_blue": "nt548-blue-v2", "asg_name_green": "nt548-green-v2",
    "target_group_arn_blue": "arn:tg/blue", "target_group_arn_green": "arn:tg/green", "weight_blue": 0}.items()}))
'''

# records argv without the global options; answers the --query the script asks
FAKE_AWS = r'''
import json, os, sys
from pathlib import Path
state = Path(sys.argv[1]); args = sys.argv[2:]
while args and args[0] in ("--region", "--output"):
    args = args[2:]
s = json.loads(state.read_text())
s["aws"].append(args)
state.write_text(json.dumps(s))
sub = args[:2]
if sub == ["autoscaling", "describe-auto-scaling-groups"]:
    print("\t".join(f"i-{n}" for n in range(int(os.environ.get("FAKE_INSTANCES", "1")))))
elif sub == ["ssm", "send-command"]:
    print("cmd-1")
elif sub == ["ssm", "get-command-invocation"]:
    print(os.environ.get("FAKE_SSM_STATUS", "Success") if "Status" in " ".join(args) else "out")
elif sub == ["elbv2", "describe-target-health"]:
    # FAKE_HEALTH_SEQ: one state per call, the last one repeats
    seq = os.environ.get("FAKE_HEALTH_SEQ", "unhealthy" if os.environ.get("FAKE_UNHEALTHY") else "healthy").split(",")
    n = sum(1 for c in s["aws"] if c[:2] == sub) - 1
    print(seq[min(n, len(seq) - 1)])
'''


@pytest.fixture
def env(tmp_path):
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"aws": []}))
    py = Path(sys.executable).as_posix()
    for name, src in (("terraform", FAKE_TF), ("aws", FAKE_AWS)):
        (tmp_path / f"{name}.py").write_text(src)
        wrapper = tmp_path / name
        wrapper.write_text(f'#!/usr/bin/env bash\nexec "{py}" "{(tmp_path / name).as_posix()}.py" '
                           f'"{state.as_posix()}" "$@"\n')
        wrapper.chmod(0o755)
    return {"state": state, "env": {**os.environ, "TERRAFORM": (tmp_path / "terraform").as_posix(),
                                    "AWS": (tmp_path / "aws").as_posix(), "PYTHON": py,
                                    "HEALTH_TIMEOUT": "1", "HEALTH_POLL": "0", "HEALTHY_STREAK": "1",
                                    "SSM_TIMEOUT": "1"}}


def run(env, *args, **extra):
    p = subprocess.run([BASH, SCRIPT.as_posix(), *args], capture_output=True, text=True,
                       env={**env["env"], **extra}, cwd=ROOT)
    return p, json.loads(env["state"].read_text())


def calls(s):
    return [c[:2] for c in s["aws"]]


def ssm_command(s):
    return " ".join(next(c for c in s["aws"] if c[:2] == ["ssm", "send-command"]))


def ssm_commands(s):
    send = next(c for c in s["aws"] if c[:2] == ["ssm", "send-command"])
    return json.loads(send[send.index("--parameters") + 1])["commands"]


def test_fault_runs_suspend_ssm_sethealth_resume_in_order(env):
    p, s = run(env, "blue", "500@0.3")
    assert p.returncode == 0, p.stderr
    order = [c for c in calls(s) if c[1] in ("suspend-processes", "send-command", "set-instance-health",
                                             "resume-processes")]
    assert order == [["autoscaling", "suspend-processes"], ["ssm", "send-command"],
                     ["autoscaling", "set-instance-health"], ["autoscaling", "resume-processes"]]
    suspend = next(c for c in s["aws"] if c[:2] == ["autoscaling", "suspend-processes"])
    assert "HealthCheck" in suspend and "ReplaceUnhealthy" in suspend and "nt548-blue-v2" in suspend
    health = next(c for c in s["aws"] if c[:2] == ["autoscaling", "set-instance-health"])
    assert "i-0" in health and "Healthy" in health


def test_fault_script_uses_the_stub_with_the_fault(env):
    p, s = run(env, "blue", "500@0.3")
    assert p.returncode == 0, p.stderr
    cmd = ssm_command(s)
    assert "NT548_FAULT='500@0.3'" in cmd and "unset DATABASE_URL HARNESS_CMD" in cmd
    assert "--force-recreate harness web edge" in cmd


def test_remote_paths_reach_ssm_unchanged(env):
    # 29/11: Git Bash rewrote the argv "UD=/var/..." given to python.exe into "UD=C:/Program Files/Git/var/...",
    # and the script on the instance died on line 2; the commands must reach SSM as written
    p, s = run(env, "blue", "500@0.3")
    assert p.returncode == 0, p.stderr
    commands = ssm_commands(s)
    assert "UD=/var/lib/cloud/instance/user-data.txt" in commands
    assert all("Program Files" not in c for c in commands)


def test_remote_script_stops_without_user_data(env):
    p, s = run(env, "blue", "500@0.3")
    assert p.returncode == 0, p.stderr
    commands = ssm_commands(s)
    check = next(i for i, c in enumerate(commands) if c.startswith('[ -f "$UD" ] ||'))
    assert check < next(i for i, c in enumerate(commands) if "$UD" in c and c.startswith("eval"))


def test_off_restores_the_real_harness(env):
    p, s = run(env, "blue", "off")
    assert p.returncode == 0, p.stderr
    cmd = ssm_command(s)
    assert "unset DATABASE_URL" not in cmd and "NT548_FAULT=''" in cmd


def test_resumes_even_when_ssm_fails(env):
    p, s = run(env, "blue", "500@0.3", FAKE_SSM_STATUS="Failed")
    assert p.returncode == 1
    assert calls(s)[-1] == ["autoscaling", "resume-processes"]
    assert ["autoscaling", "set-instance-health"] not in calls(s)


def test_resumes_when_target_never_healthy(env):
    p, s = run(env, "blue", "500@0.3", FAKE_UNHEALTHY="1", HEALTH_TIMEOUT="0")
    assert p.returncode == 1
    assert calls(s)[-1] == ["autoscaling", "resume-processes"]


def test_needs_a_streak_of_healthy_readings(env):
    # right after the rebuild the ELB may still report the old "healthy" (it needs 3 failed checks to flip):
    # one healthy reading is not enough, only HEALTHY_STREAK in a row are
    p, s = run(env, "blue", "500@0.3", FAKE_HEALTH_SEQ="healthy,unhealthy,healthy", HEALTHY_STREAK="3",
               HEALTH_TIMEOUT="30")
    assert p.returncode == 0, p.stderr
    before_set = calls(s)[:calls(s).index(["autoscaling", "set-instance-health"])]
    assert before_set.count(["elbv2", "describe-target-health"]) == 5  # healthy, unhealthy, then 3 healthy


@pytest.mark.parametrize("n", ["0", "2"])
def test_refuses_when_not_exactly_one_instance(env, n):
    p, s = run(env, "blue", "500@0.3", FAKE_INSTANCES=n)
    assert p.returncode == 2
    assert ["autoscaling", "suspend-processes"] not in calls(s)


def test_warns_when_color_is_live(env):
    p, s = run(env, "green", "500@0.3")  # weight_blue = 0: green takes the traffic
    assert p.returncode == 0, p.stderr
    assert "green is live" in p.stderr


@pytest.mark.parametrize("args", [[], ["red", "500"], ["blue"]])
def test_bad_arguments_exit_2_without_aws_calls(env, args):
    p, s = run(env, *args)
    assert p.returncode == 2
    assert s["aws"] == []
