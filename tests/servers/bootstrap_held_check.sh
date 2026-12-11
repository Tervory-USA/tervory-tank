#!/usr/bin/env bash
# Disposable-root test only: this script writes /etc, /home and /var inside the test container.
# Commands with host/network effects are replaced using the existing Ubuntu 24.04 harness.
# Usage: bash tests/servers/bootstrap_held_check.sh NORMAL_RENDER HELD_RENDER
set -euo pipefail
NORMAL="$1"
HELD="$2"
USER_DATA="$NORMAL"
# Reuse the exact recorder definitions, including the fake age identity; execute no bootstrap yet.
source <(sed '/^run() {/,$d' "$(dirname "$0")/bootstrap_check.sh")
export SERVER_ROLE=a ADMIN_SSH_KEYS='ssh-ed25519 SYNTHETIC-ADMIN-KEY' \
  ADMIN_IPS='192.0.2.10/32' RELEASE_SIGNING_PUBLIC_KEY='ssh-ed25519 SYNTHETIC-SIGNER' \
  GHCR_PULL_USER=synthetic-owner SWAP_GB=0
export TEST_LOAD=not-found TEST_ACTIVE=inactive TEST_ENABLED='' TEST_QUERY_FAIL=false TEST_UNIT=all
stub systemctl <<'EOF'
if [ "$1" = show ]; then
  [ "$TEST_QUERY_FAIL" != true ] || exit 1
  target=false
  if [ "$TEST_UNIT" = all ] || [ "$TEST_UNIT" = "$2" ]; then target=true; fi
  case "$3" in
    --property=LoadState) if $target; then echo "$TEST_LOAD"; else echo loaded; fi ;;
    --property=ActiveState) if $target; then echo "$TEST_ACTIVE"; else echo inactive; fi ;;
    --property=UnitFileState) if $target; then echo "$TEST_ENABLED"; else echo disabled; fi ;;
    *) exit 90 ;;
  esac
fi
EOF
fail() { echo "HELD BOOTSTRAP CHECK FAILED: $*" >&2; exit 1; }
run() { PATH="$STUBS:$PATH" bash "$1"; }
refusals=0
refuse() {
  local pattern="$1" script="${2:-$HELD}"
  : > "$LOG"
  if run "$script" >/tmp/refused.txt 2>&1; then fail "expected refusal: $pattern"; fi
  grep -q "$pattern" /tmp/refused.txt || fail "wrong refusal: $pattern"
  # Preflight must return before the first platform mutation or timer stop/disable.
  if grep -Ev '^systemctl show ' "$LOG" | grep -q .; then fail "mutation before refusal"; fi
  refusals=$((refusals + 1))
}

# Unknown values and both active/enabled units fail before platform work.
for unit in tervory-updater.timer tervory-updater.service; do
  TEST_UNIT="$unit"
  for state in active activating deactivating reloading failed; do
    TEST_ACTIVE="$state"; refuse 'not inactive'
  done
  TEST_ACTIVE=inactive
  for state in enabled enabled-runtime linked masked unknown; do
    TEST_ENABLED="$state"; refuse 'unexpected UnitFileState'
  done
  TEST_ENABLED=''
done
TEST_UNIT=all
TEST_QUERY_FAIL=true; refuse 'cannot inspect'; TEST_QUERY_FAIL=false
TEST_LOAD=error; refuse 'unexpected LoadState'; TEST_LOAD=not-found
SERVER_ROLE=b; UPDATER_START_MODE=held; export UPDATER_START_MODE
refuse 'fresh server a only' "$NORMAL"; SERVER_ROLE=a
UPDATER_START_MODE=typo; export UPDATER_START_MODE; refuse 'must be automatic or held' "$NORMAL"
unset UPDATER_START_MODE

# A previously installed inactive updater is not a fresh server.
TEST_LOAD=loaded; refuse 'existing updater unit'; TEST_LOAD=not-found
mkdir -p /etc/tervory
printf 'SERVER_ROLE=a\n' >/etc/tervory/server.env
refuse 'existing updater installation'
rm /etc/tervory/server.env
mkdir -p /var/lib/tervory/releases
refuse 'release state exists'
rmdir /var/lib/tervory/releases

# First held run installs platform/identity/updater but does not start or enable it.
: > "$LOG"
run "$HELD" >/tmp/held-first.txt
grep -qx server-a-bootstrap-hold-v1 /etc/tervory/updater-held || fail 'hold marker'
grep -q 'SERVER_A_AGE_RECIPIENT' /tmp/held-first.txt || fail 'public output name'
grep -q 'age1q' /tmp/held-first.txt || fail 'public output'
grep -q 'FAKE-IDENTITY' /tmp/held-first.txt && fail 'private identity printed'
grep -q 'application release updater remains held' /tmp/held-first.txt || fail 'held summary'
grep -q 'ready for its first release' /tmp/held-first.txt && fail 'misleading readiness'
grep -q 'enable --now tervory-metrics.service' "$LOG" || fail 'metrics missing'
grep -q 'enable --now docker' "$LOG" || fail 'Docker missing'
if grep -E 'systemctl (enable|start|restart|stop|disable|mask).*tervory-updater' "$LOG"; then fail 'touched updater activation'; fi
cp "$LOG" /tmp/held-first.log
cp /etc/tervory/age.key /tmp/held-fake-identity

# The installed entry point refuses before Python, Docker or networking can run.
set +e
/usr/local/bin/tervory-updater check >/tmp/wrapper.txt 2>&1
code=$?
set -e
[ "$code" = 78 ] || fail 'wrapper did not refuse'

# Repeated held run leaves identity, firewall and unit contents stable.
TEST_LOAD=loaded TEST_ENABLED=disabled
: > "$LOG"
run "$HELD" >/tmp/held-repeat.txt
cmp -s /etc/tervory/age.key /tmp/held-fake-identity || fail 'identity replaced'
if grep -E 'age-keygen|ufw --force reset|try-reload-or-restart ssh.service|systemctl restart docker|systemctl daemon-reload' "$LOG"; then fail 'repeat rewrote stable setup'; fi
if grep -E 'systemctl (enable|start|restart|stop|disable|mask).*tervory-updater' "$LOG"; then fail 'repeat touched updater activation'; fi

# A default-mode rerun cannot silently release the hold.
refuse 'separately approved activation procedure' "$NORMAL"
TEST_ACTIVE=active; refuse 'not inactive'; TEST_ACTIVE=inactive
TEST_ENABLED=enabled; refuse 'unexpected UnitFileState'; TEST_ENABLED=disabled
printf '{}\n' >/var/lib/tervory/state.json
refuse 'release state exists'
rm /var/lib/tervory/state.json
printf 'SERVER_ROLE=b\n' >/etc/tervory/server.env
refuse 'different server role'
printf 'SERVER_ROLE=a\n' >/etc/tervory/server.env
printf 'unknown\n' >/etc/tervory/updater-held
refuse 'unrecognized updater hold marker'
rm /etc/tervory/updater-held
ln -s /tmp/nonexistent /etc/tervory/updater-held
refuse 'invalid updater hold marker'
refuse 'separately approved activation procedure' "$NORMAL"
rm /etc/tervory/updater-held
printf 'server-a-bootstrap-hold-v1\n' >/etc/tervory/updater-held

echo "held bootstrap: $refusals guard/refusal cases plus first run, repeat and installed-wrapper hold passed"
