#!/bin/sh
# Registers this runner with the forge using the shared secret (the release derives it), then
# runs jobs. Registration is the same every start, so a restart never makes a second runner.
set -eu
: "${FORGE_RUNNER_SECRET:?the release sets the runner secret}"
: "${FORGE_URL:=http://forgejo:3000}"
cd /data
if [ ! -s .runner ]; then
  forgejo-runner create-runner-file --instance "$FORGE_URL" --secret "$FORGE_RUNNER_SECRET" \
    --name "${FORGE_RUNNER_NAME:-server-a}"
fi
cat > config.yml <<CONF
log: {level: info}
runner:
  file: /data/.runner
  capacity: ${FORGE_RUNNER_CAPACITY:-2}
  timeout: 1h
  labels: ["ubuntu-latest:host", "ubuntu-24.04:host", "ubuntu-22.04:host", "server-a:host"]
cache:
  enabled: true
  dir: /data/cache
host:
  workdir_parent: /data/work
CONF
exec forgejo-runner daemon --config config.yml
