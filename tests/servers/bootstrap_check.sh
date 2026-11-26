#!/usr/bin/env bash
# Proof for ops/servers/bootstrap.sh: run the rendered user-data twice on a disposable Ubuntu 24.04
# (CI: a fresh ubuntu:24.04 container, see .github/workflows/servers.yml), with the commands that
# need the network or a booted system (apt-get, systemctl, ufw, sshd, curl, gpg, age-keygen, swap,
# clock) replaced by recorders. Then check what it wrote, that the second run changed nothing,
# and that it refuses to run with a setting missing.
#   bash tests/servers/bootstrap_check.sh /path/to/user-data.sh
set -euo pipefail

USER_DATA="$1"
STUBS="$(mktemp -d)"
LOG=/var/log/tervory-stub.log
: > "$LOG"
FINGERPRINT="9DC858229FC7DD38854AE2D88D81803C0EBFCD88"

stub() {
  local name="$1"
  { printf "#!/bin/bash\necho \"%s \$*\" >> %s\n" "$name" "$LOG"; cat; } > "$STUBS/$name"
  chmod +x "$STUBS/$name"
}
for name in apt-get apt-mark systemctl sshd visudo timedatectl sysctl mkswap; do stub "$name" < /dev/null; done
stub ufw <<'EOF'
if [ "$1" = enable ] || [ "$2" = enable ]; then touch /tmp/ufw-on; fi
if [ "$1" = status ]; then if [ -f /tmp/ufw-on ]; then echo "Status: active"; else echo "Status: inactive"; fi; fi
if [ "$1" = --force ] && [ "$2" = reset ]; then rm -f /tmp/ufw-on; fi
EOF
stub swapon <<'EOF'
if [ "$1" = --show=NAME ]; then if [ -f /tmp/swap-on ]; then echo /swapfile; fi; exit 0; fi
touch /tmp/swap-on
EOF
stub fallocate <<'EOF'
touch "${@: -1}"
EOF
stub curl <<'EOF'
out=""; while [ $# -gt 0 ]; do if [ "$1" = -o ]; then out="$2"; fi; shift; done
echo "fake key" > "$out"
EOF
stub gpg <<EOF
echo 'fpr:::::::::${FINGERPRINT}:'
EOF
stub age-keygen <<'EOF'
out=""; while [ $# -gt 0 ]; do if [ "$1" = -o ]; then out="$2"; fi; shift; done
printf "# created: test\n# public key: age1qqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqq\nFAKE-IDENTITY-FOR-THE-BOOTSTRAP-CHECK\n" > "$out"
EOF

run() { PATH="$STUBS:$PATH" bash "$USER_DATA"; }
fail() { echo "BOOTSTRAP CHECK FAILED: $*" >&2; exit 1; }
count() { grep -c -- "$1" "$LOG" || true; }

export SERVER_ROLE=a ADMIN_SSH_KEYS="ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIFakeKeyForTheBootstrapCheckOnlyxxxxxxxx founder" \
  ADMIN_IPS="203.0.113.7/32 198.51.100.0/28" RELEASE_SIGNING_PUBLIC_KEY="ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIReleaseKeyForTheCheckOnlyxxxxxxxxxxxxxxxx" \
  GHCR_PULL_USER=tervory-bot SWAP_GB=8

echo "== first run"
run > /tmp/first.txt
echo "== second run"
: > "$LOG.first" && cp "$LOG" "$LOG.first" && : > "$LOG"
run > /tmp/second.txt

grep -q 'PasswordAuthentication no' /etc/ssh/sshd_config.d/00-tervory.conf || fail "password login not off"
grep -q 'PermitRootLogin no' /etc/ssh/sshd_config.d/00-tervory.conf || fail "root login not off"
grep -q 'AllowUsers tervory' /etc/ssh/sshd_config.d/00-tervory.conf || fail "AllowUsers missing"
grep -q 'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIFakeKey' /home/tervory/.ssh/authorized_keys || fail "admin key not installed"
[ "$(stat -c %a /home/tervory/.ssh/authorized_keys)" = 600 ] || fail "authorized_keys mode"
grep -q 'default deny incoming' "$LOG.first" || fail "firewall default is not deny"
grep -q 'allow proto tcp from 203.0.113.7/32 to any port 22' "$LOG.first" || fail "SSH rule for first address"
grep -q 'allow proto tcp from 198.51.100.0/28 to any port 22' "$LOG.first" || fail "SSH rule for second address"
[ "$(grep '^ufw allow' "$LOG.first" | grep -vc 'port 22')" = 0 ] || fail "a firewall rule other than SSH"
grep -q 'docker-ce=5:29.9.3-1~ubuntu.24.04~noble' "$LOG.first" || fail "Docker not pinned"
grep -q 'docker-compose-plugin=5.7.1-1~ubuntu.24.04~noble' "$LOG.first" || fail "Compose not pinned"
grep -q 'apt-mark hold docker-ce docker-ce-cli docker-compose-plugin' "$LOG.first" || fail "Docker not held"
grep -q '"log-driver": "journald"' /etc/docker/daemon.json || fail "containers do not log to journald"
grep -q '"labels": "com.docker.compose.service,com.docker.compose.project"' /etc/docker/daemon.json || fail "container logs not labelled with their service"
grep -q 'SystemMaxUse=2G' /etc/systemd/journald.conf.d/90-tervory.conf || fail "journald limit (it now bounds container logs too)"
grep -q 'Storage=persistent' /etc/systemd/journald.conf.d/90-tervory.conf || fail "journal not on disk (Alloy reads /var/log/journal)"
grep -q 'RateLimitBurst=200000' /etc/systemd/journald.conf.d/90-tervory.conf || fail "journald would drop busy containers' lines"
grep -q 'Unattended-Upgrade::Automatic-Reboot-Time "03:30"' /etc/apt/apt.conf.d/52tervory-unattended || fail "update reboot time"
grep -q 'enable --now chrony' "$LOG.first" || fail "time sync"
grep -q 'enable --now tervory-updater.timer' "$LOG.first" || fail "updater timer"
[ "$(grep -c '^/swapfile ' /etc/fstab)" = 1 ] || fail "swap line not exactly once after two runs"
cmp -s /usr/local/lib/tervory/updater.py "$(dirname "$0")/../../ops/servers/updater.py" || fail "embedded updater differs"
cmp -s /usr/local/lib/tervory/host_metrics.py "$(dirname "$0")/../../ops/servers/monitoring/host_metrics.py" || fail "embedded metrics writer differs"
grep -q 'enable --now tervory-metrics.service' "$LOG.first" || fail "metrics writer not started"
grep -q '^ReadWritePaths=/var/lib/tervory-metrics$' /etc/systemd/system/tervory-metrics.service || fail "metrics writer can write outside its folder"
[ -d /var/lib/tervory-metrics ] || fail "metrics folder missing"
grep -q '^SERVER_ROLE=a$' /etc/tervory/server.env || fail "server.env"
grep -q 'namespaces="tervory-release" ssh-ed25519 ' /etc/tervory/release-signers || fail "release signer"
[ "$(stat -c %a /etc/tervory/age.key)" = 600 ] || fail "age key mode"
grep -q 'age1q' /tmp/first.txt || fail "public age key not printed"
grep -qi 'FAKE-IDENTITY' /tmp/first.txt && fail "the private age identity was printed"

# Idempotent: the second run reset nothing and reloaded nothing.
[ "$(count 'ufw --force reset')" = 0 ] || fail "second run reset the firewall"
[ "$(count 'try-reload-or-restart ssh.service')" = 0 ] || fail "second run reloaded SSH"
[ "$(count 'systemctl restart docker')" = 0 ] || fail "second run restarted Docker"
[ "$(count 'sshd -t')" = 0 ] || fail "second run rewrote the SSH config"

# Refuses to run without the settings that keep the founder able to log in.
if ADMIN_IPS="" PATH="$STUBS:$PATH" bash "$USER_DATA" > /tmp/refused.txt 2>&1; then fail "ran with ADMIN_IPS empty"; fi
grep -q 'ADMIN_IPS is empty' /tmp/refused.txt || fail "no reason given for the refusal"
if ADMIN_SSH_KEYS="not-a-key" PATH="$STUBS:$PATH" bash "$USER_DATA" > /tmp/refused.txt 2>&1; then fail "ran with a bad key"; fi

echo "bootstrap check: all assertions passed"
