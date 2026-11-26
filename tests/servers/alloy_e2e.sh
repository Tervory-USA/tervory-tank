#!/usr/bin/env bash
# End-to-end proof for monitoring (ops/servers/monitoring), CI only (.github/workflows/monitoring.yml):
# the pinned Grafana Alloy image runs the production config, unchanged, against a real Loki and a
# real Prometheus standing in for Grafana Cloud, on a runner whose Docker logs to journald the way
# bootstrap.sh sets up the servers. Then:
#   - alloy fmt leaves config.alloy unchanged, and alloy validate accepts it;
#   - a container labelled as compose service "tank" prints the lines of scrub_cases.py and some
#     access-log lines; what reaches Loki has no secret and no Authorization value, keeps the rest,
#     and carries the service, server and commit labels;
#   - tervory-metrics' file reaches Prometheus with the server label; the health probe series too;
#   - every LogQL and PromQL query of the dashboards and alert rules runs on them without error;
#   - the production health check command passes inside the running Alloy container.
#   bash tests/servers/alloy_e2e.sh
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
WORK="$(mktemp -d)"
VERSION="$(tr -d '[:space:]' < "$ROOT/ops/servers/monitoring/alloy-version")"
ALLOY="docker.io/grafana/alloy:${VERSION}"
LOKI="docker.io/grafana/loki:3.5.0"
PROMETHEUS="docker.io/prom/prometheus:v3.5.0"
SHA="0123456789abcdef0123456789abcdef01234567"

cleanup() {
  docker logs tervory-e2e-alloy > "$WORK/alloy.log" 2>&1 || true
  tail -n 60 "$WORK/alloy.log" || true
  docker rm -f tervory-e2e-alloy tervory-e2e-tank tervory-e2e-loki tervory-e2e-prometheus > /dev/null 2>&1 || true
  docker volume rm tervory-e2e-alloy-data > /dev/null 2>&1 || true
}
trap cleanup EXIT
fail() { echo "ALLOY E2E FAILED: $*" >&2; exit 1; }

for image in "$ALLOY" "$LOKI" "$PROMETHEUS"; do
  docker pull --quiet "$image" > /dev/null
  echo "$image -> $(docker image inspect --format '{{index .RepoDigests 0}}' "$image")"
done

echo "== alloy fmt and validate"
docker run --rm -v "$ROOT/ops/servers/monitoring:/cfg:ro" "$ALLOY" fmt /cfg/config.alloy > "$WORK/formatted.alloy"
diff -u "$ROOT/ops/servers/monitoring/config.alloy" "$WORK/formatted.alloy" || fail "config.alloy is not as alloy fmt writes it"
docker run --rm -v "$ROOT/ops/servers/monitoring:/cfg:ro" \
  -e SERVER_ROLE=a -e RELEASE_SHA="$SHA" \
  -e GRAFANA_CLOUD_PROM_URL=http://127.0.0.1:9090/api/v1/write -e GRAFANA_CLOUD_PROM_USER=1 \
  -e GRAFANA_CLOUD_LOKI_URL=http://127.0.0.1:3100/loki/api/v1/push -e GRAFANA_CLOUD_LOKI_USER=1 \
  -e GRAFANA_CLOUD_ALLOY_TOKEN=test-token \
  "$ALLOY" validate /cfg/config.alloy || fail "alloy validate rejected config.alloy"

echo "== stand-ins for Grafana Cloud"
docker run -d --name tervory-e2e-loki -p 127.0.0.1:3100:3100 "$LOKI" -config.file=/etc/loki/local-config.yaml > /dev/null
docker run -d --name tervory-e2e-prometheus -p 127.0.0.1:9090:9090 "$PROMETHEUS" \
  --config.file=/etc/prometheus/prometheus.yml --storage.tsdb.path=/prometheus --web.enable-remote-write-receiver > /dev/null
for _ in $(seq 1 60); do
  if curl -fsS http://127.0.0.1:3100/ready > /dev/null 2>&1 && curl -fsS http://127.0.0.1:9090/-/ready > /dev/null 2>&1; then break; fi
  sleep 2
done
curl -fsS http://127.0.0.1:3100/ready > /dev/null || fail "Loki did not start"

echo "== a container that logs like tank, through journald as on the servers"
python3 - "$ROOT/tests/servers" > "$WORK/lines.txt" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
from scrub_cases import CASES
for case in CASES:
    print(case["line"])
for n in range(40):
    status = 500 if n % 4 == 0 else 200
    print(f'INFO:     172.18.0.5:4{n:04d} - "POST /v1/chat/completions HTTP/1.1" {status} OK')
PY
docker run -d --name tervory-e2e-tank \
  --label com.docker.compose.project=tervory --label com.docker.compose.service=tank \
  --log-driver journald --log-opt tag='{{.Name}}' --log-opt labels=com.docker.compose.service,com.docker.compose.project \
  --health-cmd true --health-interval 2s --health-start-period 1s \
  -v "$WORK/lines.txt:/lines.txt:ro" --entrypoint /bin/bash "$ALLOY" -c 'cat /lines.txt; sleep 600' > /dev/null

echo "== tervory-metrics writes its file (as root, like the systemd service)"
mkdir -p "$WORK/metrics"
for _ in $(seq 1 15); do
  [ "$(docker inspect --format '{{.State.Health.Status}}' tervory-e2e-tank)" = healthy ] && break
  sleep 1
done
sudo python3 -I "$ROOT/ops/servers/monitoring/host_metrics.py" once --out "$WORK/metrics"
grep -q 'tervory_container_healthy{service="tank"} 1' "$WORK/metrics/tervory.prom" || fail "the writer did not see tank healthy"

echo "== Alloy with the production config and the production hardening"
JOURNAL=/var/log/journal
[ -d "$JOURNAL" ] && [ -n "$(ls -A "$JOURNAL" 2>/dev/null)" ] || JOURNAL=/run/log/journal
docker volume create tervory-e2e-alloy-data > /dev/null
docker run -d --name tervory-e2e-alloy --network host --hostname tervory-alloy --user 0:0 \
  --read-only --tmpfs /tmp:size=16m,mode=1777 --cap-drop ALL --security-opt no-new-privileges:true \
  --memory 512m --cpus 0.5 \
  -e SERVER_ROLE=a -e RELEASE_SHA="$SHA" \
  -e GRAFANA_CLOUD_PROM_URL=http://127.0.0.1:9090/api/v1/write -e GRAFANA_CLOUD_PROM_USER=1 \
  -e GRAFANA_CLOUD_LOKI_URL=http://127.0.0.1:3100/loki/api/v1/push -e GRAFANA_CLOUD_LOKI_USER=1 \
  -e GRAFANA_CLOUD_ALLOY_TOKEN=test-token \
  -v "$ROOT/ops/servers/monitoring/config.alloy:/etc/alloy/config.alloy:ro" \
  -v "$JOURNAL:/var/log/journal:ro" \
  -v "$WORK/metrics:/host/tervory-metrics:ro" \
  -v tervory-e2e-alloy-data:/alloy-data \
  "$ALLOY" run --server.http.listen-addr=127.0.0.1:12345 --storage.path=/alloy-data \
  --disable-reporting /etc/alloy/config.alloy > /dev/null

echo "== the production health check passes inside it"
python3 "$ROOT/ops/servers/release.py" names --out "$WORK/names.env"
docker compose --env-file "$WORK/names.env" --file "$ROOT/ops/servers/docker-compose.production.yml" config --format json \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["services"]["alloy"]["healthcheck"]["test"][3])' > "$WORK/health.sh"
healthy=""
for _ in $(seq 1 30); do
  [ "$(docker inspect --format '{{.State.Running}}' tervory-e2e-alloy)" = true ] || fail "Alloy exited (its log is printed below)"
  if docker exec tervory-e2e-alloy /bin/bash -c "$(cat "$WORK/health.sh")"; then healthy=yes; break; fi
  sleep 2
done
[ -n "$healthy" ] || fail "the compose health check never passed"

echo "== what arrived"
python3 "$ROOT/tests/servers/alloy_e2e_check.py" --sha "$SHA" --cases "$ROOT/tests/servers/scrub_cases.py" \
  --monitoring "$ROOT/ops/servers/monitoring"
echo "alloy e2e: all assertions passed"
