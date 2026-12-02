#!/usr/bin/env bash
# Inject or clear a fault on one color of envs/demo on AWS (criterion 4, #38): the harness stub answers with
# NT548_FAULT (ops/nt548/compose/app.yml), the ASG keeps the instance.
#
#   ops/nt548/fault_aws.sh <blue|green> <fault>   fault as NT548_FAULT: 500@0.3, 503@0.3, delay:800 (stub harness)
#   ops/nt548/fault_aws.sh <blue|green> off       back to what user-data started (real harness when it has a DB)
#
# web and edge share the network of harness (network_mode: service:harness), so rebuilding harness takes the color
# off the network for some seconds: the ELB check fails, and the ASG marks the instance Unhealthy (HealthCheck) and
# replaces it (ReplaceUnhealthy). 29/11 that replaced green twice; suspending only ReplaceUnhealthy is not enough,
# since the instance stays Unhealthy and is replaced once the process resumes. So, in this order:
#   1. one InService instance in the color's ASG, or exit 2 (a group mid-replacement is not the one to touch);
#   2. suspend HealthCheck + ReplaceUnhealthy; from here every way out resumes them;
#   3. SSM rebuilds harness web edge with the fault (stub) or without (user-data's harness);
#   4. wait for HEALTHY_STREAK healthy readings in a row of the target in the color's target group;
#   5. set-instance-health Healthy, then resume.
# A failed SSM run or a target that never gets healthy exits 1 after resuming: the ASG then replaces the instance with
# a clean one, which is the way back. A fault on the live color is allowed (AWS-22, #38) but warned about.
# Exit: 0 done; 1 SSM or health failed; 2 bad arguments, or not exactly one InService instance.
# Environment: TF_DIR (ops/nt548/terraform/envs/demo), TERRAFORM (terraform), AWS (aws), PYTHON (python3),
# AWS_REGION (us-east-1), HEALTH_TIMEOUT (300), HEALTH_POLL (10, also the SSM poll), HEALTHY_STREAK (4),
# SSM_TIMEOUT (300).
set -euo pipefail

TF_DIR=${TF_DIR:-ops/nt548/terraform/envs/demo}
TERRAFORM=${TERRAFORM:-terraform}
AWS=${AWS:-aws}
PYTHON=${PYTHON:-python3}
REGION=${AWS_REGION:-us-east-1}
HEALTH_TIMEOUT=${HEALTH_TIMEOUT:-300}
HEALTH_POLL=${HEALTH_POLL:-10}
SSM_TIMEOUT=${SSM_TIMEOUT:-300}
HEALTHY_STREAK=${HEALTHY_STREAK:-4}   # healthy readings in a row (x HEALTH_POLL: longer than the ELB's 3 x 10 s)

log() { echo "[fault-aws] $*" >&2; }
usage() { echo "usage: $0 <blue|green> <fault|off>   (fault: 500@0.3, 503@0.3, delay:800)" >&2; exit 2; }
aws_() { "$AWS" --region "$REGION" --output text "$@"; }

[ $# -eq 2 ] || usage
COLOR=$1 FAULT=$2
case $COLOR in blue|green) ;; *) usage ;; esac
[[ $FAULT =~ ^[A-Za-z0-9@:.]+$ ]] || usage   # goes into a shell line on the instance

# ASG TG LIVE from the outputs of envs/demo (the ASG name changes with each launch template version)
eval "$("$TERRAFORM" -chdir="$TF_DIR" output -json | "$PYTHON" -c '
import json, shlex, sys
o, c = json.load(sys.stdin), sys.argv[1]
v = lambda k, d="": str(o.get(k, {}).get("value", d))
print("ASG=" + shlex.quote(v("asg_name_" + c)), "TG=" + shlex.quote(v("target_group_arn_" + c)))
print("LIVE=" + ("blue" if int(float(v("weight_blue", "100"))) >= 50 else "green"))
' "$COLOR")"
[ -n "$ASG" ] && [ -n "$TG" ] || { log "envs/demo has no $COLOR ASG (down?)"; exit 2; }

read -r -a IDS <<< "$(aws_ autoscaling describe-auto-scaling-groups --auto-scaling-group-names "$ASG" \
  --query 'AutoScalingGroups[0].Instances[?LifecycleState==`InService`].InstanceId')"
if [ "${#IDS[@]}" -ne 1 ]; then
  log "$ASG has ${#IDS[@]} InService instances, need exactly 1 (being replaced or scaled out?)"
  exit 2
fi
ID=${IDS[0]}
[ "$COLOR" = "$LIVE" ] && log "warning: $COLOR is live: users get the fault"

resume() {
  aws_ autoscaling resume-processes --auto-scaling-group-name "$ASG" --scaling-processes HealthCheck ReplaceUnhealthy \
    && log "resumed HealthCheck ReplaceUnhealthy on $ASG" \
    || log "resume failed: run aws autoscaling resume-processes --auto-scaling-group-name $ASG by hand"
}
aws_ autoscaling suspend-processes --auto-scaling-group-name "$ASG" --scaling-processes HealthCheck ReplaceUnhealthy
trap resume EXIT
log "suspended HealthCheck ReplaceUnhealthy on $ASG ($ID)"

# On the instance: the exports of user-data, then the stub with the fault, or user-data's own harness choice.
if [ "$FAULT" = off ]; then
  MODE='[ -n "${DATABASE_URL:-}" ] && export HARNESS_CMD="python -m harness serve"; export NT548_FAULT='"''"
else
  MODE="unset DATABASE_URL HARNESS_CMD; export NT548_FAULT='$FAULT'"
fi
# One command per line on stdin, not argv: Git Bash rewrites an argv like UD=/var/... given to a Windows python into
# UD=C:/Program Files/Git/var/... (29/11). printf is a builtin, so the lines reach python as written.
PARAMS=$(printf '%s\n' \
  'set -euo pipefail' \
  'UD=/var/lib/cloud/instance/user-data.txt' \
  '[ -f "$UD" ] || { echo "no $UD on this instance" >&2; exit 1; }' \
  'eval "$(grep -E "^export " "$UD" | tr -d "\015")"' \
  "$MODE" \
  'F=(-f /opt/tripguardian-nt548/ops/nt548/compose/app.yml); [ -f /opt/nt548-awslogs.yml ] && F+=(-f /opt/nt548-awslogs.yml)' \
  'docker compose "${F[@]}" up -d --no-deps --force-recreate harness web edge' |
  "$PYTHON" -c 'import json, sys; print(json.dumps({"commands": sys.stdin.read().splitlines()}))')
CID=$(aws_ ssm send-command --instance-ids "$ID" --document-name AWS-RunShellScript --parameters "$PARAMS" \
  --query Command.CommandId)
start=$SECONDS
while :; do
  status=$(aws_ ssm get-command-invocation --command-id "$CID" --instance-id "$ID" --query Status 2>/dev/null) \
    || status=Pending   # the invocation shows up a moment after send-command
  case $status in
    Pending|InProgress|Delayed) ;;
    Success) break ;;
    *) log "SSM $CID on $ID: $status"
       aws_ ssm get-command-invocation --command-id "$CID" --instance-id "$ID" --query StandardErrorContent >&2 || true
       exit 1 ;;
  esac
  [ $((SECONDS - start)) -lt "$SSM_TIMEOUT" ] || { log "SSM $CID still $status after ${SSM_TIMEOUT}s"; exit 1; }
  sleep "$HEALTH_POLL"
done
log "rebuilt harness web edge on $ID (fault: $FAULT)"

# Right after the rebuild the ELB may still report the old "healthy": it flips only after 3 failed checks 10 s apart.
# Trusting that and resuming would let a late Unhealthy replace the instance, so wait for a streak of healthy readings.
start=$SECONDS streak=0
while [ "$streak" -lt "$HEALTHY_STREAK" ]; do
  if [ "$(aws_ elbv2 describe-target-health --target-group-arn "$TG" --targets "Id=$ID" \
          --query 'TargetHealthDescriptions[0].TargetHealth.State')" = healthy ]; then
    streak=$((streak + 1))
  else
    streak=0
  fi
  [ "$streak" -ge "$HEALTHY_STREAK" ] && break
  [ $((SECONDS - start)) -lt "$HEALTH_TIMEOUT" ] || { log "$ID not healthy after ${HEALTH_TIMEOUT}s"; exit 1; }
  sleep "$HEALTH_POLL"
done
aws_ autoscaling set-instance-health --instance-id "$ID" --health-status Healthy
echo "$COLOR ($ID): fault $FAULT, target healthy"
