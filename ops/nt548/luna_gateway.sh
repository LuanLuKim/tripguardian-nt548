#!/usr/bin/env bash
# SSM command on one NT548 app host. Change only the internal gateway.
set -euo pipefail
action=$1
color=$2
prefix=$3
bucket=$4
digest=$5
until_epoch=$6
sdk_sha=$7
bridge_sha=$8
[[ "$color" =~ ^(blue|green)$ && "$prefix" =~ ^nt548-e2e-luna-[a-z0-9]+$ ]]
[[ "$bucket" =~ ^nt548-e2e-tfstate-[0-9]{12}$ && "$digest" =~ ^[a-f0-9]{64}$ && "$until_epoch" =~ ^[0-9]{10}$ ]]
cd /opt/tripguardian-nt548/ops/nt548/compose
host=tg-$color-model-gateway-1
image=$(docker inspect "$host" --format '{{.Config.Image}}')
export COLOR=$color IMAGE_TAG=$(echo "$image" | cut -d: -f2)
[[ "$IMAGE_TAG" =~ ^[a-f0-9]{40}$ ]]
dir=/opt/$prefix
base=(docker compose -p "tg-$color" -f app.yml)
restore() {
  "${base[@]}" up -d --no-deps model-gateway
}
if [[ "$action" == restore ]]; then
  restore
  exit
fi
if [[ "$action" == prepare ]]; then
  mkdir -p "$dir/sdk"
  cd "$dir"
  for file in sdk.zip luna_bridge.py; do
    aws s3 cp "s3://$bucket/luna/$prefix/$file" "$file" --only-show-errors --region us-east-1
  done
  printf '%s  sdk.zip\n%s  luna_bridge.py\n' "$sdk_sha" "$bridge_sha" | sha256sum -c -
  python3 -m zipfile -e sdk.zip sdk
  cat >override.yml <<EOF
services:
  model-gateway:
    environment:
      PYTHONPATH: /srv/luna/sdk:/app:/app/src
      AWS_DEFAULT_REGION: us-east-1
    volumes:
      - $dir:/srv/luna:ro
    command: ["python", "-u", "/srv/luna/luna_bridge.py", "serve", "$prefix", "$color", "$digest", "$until_epoch"]
EOF
  docker run --rm -v "$dir:/srv/luna:ro" -e PYTHONPATH=/srv/luna/sdk:/app:/app/src:/srv/luna -e AWS_DEFAULT_REGION=us-east-1 "$image" python -c "from scripts.model_gateway import build_app;import luna_bridge as b; c,urls=b.queues('$prefix',('$color',));print('SQS ready',len(urls))"
  exit
fi
[[ "$action" == enable && -s "$dir/override.yml" ]]
trap restore ERR
"${base[@]}" -f "$dir/override.yml" up -d --no-deps model-gateway
for i in {1..16}; do
  if docker exec "tg-$color-harness-1" python -c "import urllib.request;assert urllib.request.urlopen('http://model-gateway:30000/health',timeout=3).status==200" 2>/dev/null; then
    docker exec "$host" python -c 'assert b"luna_bridge.py" in open("/proc/1/cmdline","rb").read()'
    echo "$color gateway ready"
    exit 0
  fi
  sleep 2
done
false
