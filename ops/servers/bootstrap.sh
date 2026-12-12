#!/usr/bin/env bash
# Tervory server bootstrap (founder, 25 Nov 2026). One file, two uses:
#   - cloud-init user-data (a shell script is valid user-data), pasted when ordering the server;
#   - or by hand on a fresh Ubuntu 24.04 box: sudo bash user-data.sh
# Safe to run again at any time: every step checks before it changes anything.
#
# It sets up: security updates applied automatically, SSH by key only (no password, no root
# login), a firewall that lets in nothing but SSH from the founder's addresses, Docker Engine and
# the Compose plugin from Docker's repository at pinned versions, log size limits for journald
# and Docker, swap, time sync, the pull-based updater that applies signed releases, and
# tervory-metrics, which writes this server's numbers for Grafana Alloy (monitoring).
# Containers log to journald (labelled with their compose service), so Alloy reads one journal,
# read-only, and never needs the Docker socket or Docker's data folder.
# No application port is ever opened: the Cloudflare Tunnel (cloudflared, started by the first
# release) dials out to Cloudflare, so the firewall stays closed.
# On the GPU server (SERVER_ROLE=gpu, a Hetzner GEX box) it also installs the NVIDIA driver
# (Ubuntu's signed open kernel modules) and the NVIDIA Container Toolkit, both pinned and held;
# the GPU server runs only Tervor serving (docker-compose.gpu.yml), the others no GPU work.
#
# Settings, by name. Fill them below or pass them in the environment. None of these is a secret.
#   SERVER_ROLE                   a, b or gpu
#   ADMIN_SSH_KEYS                public keys allowed to log in as "tervory", separated by ";"
#   ADMIN_IPS                     the founder's addresses or ranges for SSH, separated by spaces
#   RELEASE_SIGNING_PUBLIC_KEY    the public half of the release key (ssh-ed25519 ...)
#   GHCR_PULL_USER                the GitHub user that owns the GHCR read token
#   SWAP_GB                       swap size (default 8)
#   UPDATER_START_MODE            automatic (default), or held on a fresh server a only
# Held mode prepares the same host platform, but never enables/starts the release timer.
# It refuses active/enabled updaters and existing releases; it never stops or disables one.
# The two secrets this server holds are added after the run, never in user-data:
#   sudo tervory-settings ghcr     paste GHCR_PULL_TOKEN (read:packages); it is never echoed
#   the age key                   made here, on the server; only its public half is printed
set -euo pipefail

# ----------------------------------------------------------------- fill in (or set in the environment)
SERVER_ROLE="${SERVER_ROLE:-}"
ADMIN_SSH_KEYS="${ADMIN_SSH_KEYS:-}"
ADMIN_IPS="${ADMIN_IPS:-}"
RELEASE_SIGNING_PUBLIC_KEY="${RELEASE_SIGNING_PUBLIC_KEY:-}"
GHCR_PULL_USER="${GHCR_PULL_USER:-}"
SWAP_GB="${SWAP_GB:-8}"
UPDATER_START_MODE="${UPDATER_START_MODE:-automatic}"
# ----------------------------------------------------------------- pinned versions
DOCKER_VERSION="5:29.9.3-1~ubuntu.24.04~noble"
COMPOSE_VERSION="5.7.1-1~ubuntu.24.04~noble"
AGE_VERSION="1.1.1-1ubuntu0.24.04.3"
# Docker's release signing key (docs.docker.com/engine/install/ubuntu).
DOCKER_KEY_FINGERPRINT="9DC858229FC7DD38854AE2D88D81803C0EBFCD88"
# GPU server only. Ubuntu noble-updates, restricted: the 580 server branch (Blackwell RTX PRO
# needs the open kernel modules). NVIDIA Container Toolkit from NVIDIA's signed repository.
NVIDIA_DRIVER_BRANCH="580-server"
NVIDIA_DRIVER_VERSION="580.126.09-0ubuntu0.24.04.2"
NVIDIA_TOOLKIT_VERSION="1.19.1-1"
# NVIDIA's container toolkit repository key (nvidia.github.io/libnvidia-container/gpgkey).
NVIDIA_SIGNER_FINGERPRINT="C95B321B61E88C1809C4F759DDCAE044F796ECB0"
RELEASE_REPO="${RELEASE_REPO:-ghcr.io/tervory-ai/tervory-tank/servers-release}"
# The updater, embedded by render_user_data.py (base64 of ops/servers/updater.py).
TERVORY_UPDATER_B64="${TERVORY_UPDATER_B64:-__UPDATER_PY_BASE64__}"
# The metrics writer, embedded the same way (base64 of ops/servers/monitoring/host_metrics.py).
TERVORY_METRICS_B64="${TERVORY_METRICS_B64:-__HOST_METRICS_PY_BASE64__}"

ETC=/etc/tervory
export DEBIAN_FRONTEND=noninteractive

say() { printf '[tervory-bootstrap] %s\n' "$*"; }
die() { printf '[tervory-bootstrap] ERROR: %s\n' "$*" >&2; exit 1; }

# write_if_changed PATH MODE: stdin becomes PATH when it differs; returns 0 when it changed.
write_if_changed() {
  local path="$1" mode="$2" tmp
  tmp="$(mktemp)"
  cat > "$tmp"
  if [ -f "$path" ] && cmp -s "$tmp" "$path"; then
    rm -f "$tmp"
    return 1
  fi
  install -D -m "$mode" "$tmp" "$path"
  rm -f "$tmp"
  return 0
}

check_settings() {
  [ "$(id -u)" -eq 0 ] || die "run as root (sudo bash $0)"
  local os_id os_version
  os_id="$(sed -n 's/^ID=//p' /etc/os-release | tr -d '"')"
  os_version="$(sed -n 's/^VERSION_ID=//p' /etc/os-release | tr -d '"')"
  if [ "$os_id" != ubuntu ] || [ "$os_version" != "24.04" ]; then die "this is for Ubuntu 24.04 only"; fi
  case "$SERVER_ROLE" in a|b|gpu) ;; *) die "SERVER_ROLE must be a, b or gpu" ;; esac
  [ -n "$ADMIN_SSH_KEYS" ] || die "ADMIN_SSH_KEYS is empty: without a key nobody could log in"
  [ -n "$ADMIN_IPS" ] || die "ADMIN_IPS is empty: SSH would be closed to everyone"
  case "$RELEASE_SIGNING_PUBLIC_KEY" in ssh-ed25519\ *) ;; *) die "RELEASE_SIGNING_PUBLIC_KEY must be an ssh-ed25519 public key" ;; esac
  [ -n "$GHCR_PULL_USER" ] || die "GHCR_PULL_USER is empty"
  case "$SWAP_GB" in ''|*[!0-9]*) die "SWAP_GB must be a whole number" ;; esac
  case "$TERVORY_UPDATER_B64" in __*) die "use the rendered user-data (render_user_data.py), which embeds the updater" ;; esac
  case "$TERVORY_METRICS_B64" in __*) die "use the rendered user-data (render_user_data.py), which embeds the metrics writer" ;; esac
  local ip ips
  read -r -a ips <<< "$ADMIN_IPS"
  for ip in "${ips[@]}"; do
    [[ "$ip" =~ ^[0-9a-fA-F:.]+(/[0-9]{1,3})?$ ]] || die "ADMIN_IPS has something that is not an address: $ip"
  done
}

check_updater_hold() {
  local marker="$ETC/updater-held" unit load active enabled installed=false
  case "$UPDATER_START_MODE" in
    automatic)
      if [ -e "$marker" ] || [ -L "$marker" ]; then
        die "updater is held; use the separately approved activation procedure"
      fi
      return 0 ;;
    held) [ "$SERVER_ROLE" = a ] || die "held bootstrap is for fresh server a only" ;;
    *) die "UPDATER_START_MODE must be automatic or held" ;;
  esac
  # Query before writing anything. Unknown/failed systemd observations fail closed.
  for unit in tervory-updater.timer tervory-updater.service; do
    load="$(systemctl show "$unit" --property=LoadState --value)" || die "cannot inspect $unit LoadState"
    active="$(systemctl show "$unit" --property=ActiveState --value)" || die "cannot inspect $unit ActiveState"
    enabled="$(systemctl show "$unit" --property=UnitFileState --value)" || die "cannot inspect $unit UnitFileState"
    case "$load" in loaded|not-found) ;; *) die "$unit has an unexpected LoadState; nothing changed" ;; esac
    [ "$load" != loaded ] || installed=true
    [ "$active" = inactive ] || die "$unit is not inactive; nothing changed"
    case "$enabled" in disabled|static|'') ;; *) die "$unit is enabled or has an unexpected UnitFileState; nothing changed" ;; esac
  done
  for unit in /var/lib/tervory/state.json /var/lib/tervory/releases /var/lib/tervory/rooms; do
    if [ -e "$unit" ] || [ -L "$unit" ]; then
      die "release state exists; held bootstrap is not a production stop operation"
    fi
  done
  if [ -e "$marker" ] || [ -L "$marker" ]; then
    if [ ! -f "$marker" ] || [ -L "$marker" ]; then
      die "invalid updater hold marker"
    fi
    [ "$(cat "$marker")" = server-a-bootstrap-hold-v1 ] || die "unrecognized updater hold marker"
    if [ -e "$ETC/server.env" ]; then
      grep -qx 'SERVER_ROLE=a' "$ETC/server.env" || die "held installation has a different server role"
    fi
  else
    # A first held run must not adopt an already installed updater, even an inactive one.
    [ "$installed" = false ] || die "existing updater unit; held bootstrap requires a fresh server"
    for unit in "$ETC/server.env" /usr/local/bin/tervory-updater \
      /etc/systemd/system/tervory-updater.service /etc/systemd/system/tervory-updater.timer; do
      if [ -e "$unit" ] || [ -L "$unit" ]; then
        die "existing updater installation; held bootstrap requires a fresh server"
      fi
    done
  fi
}

prepare_updater_hold() {
  [ "$UPDATER_START_MODE" = held ] || return 0
  install -d -m 0755 "$ETC"
  printf 'server-a-bootstrap-hold-v1\n' | write_if_changed "$ETC/updater-held" 0644 || true
  if [ ! -f "$ETC/updater-held" ] || [ -L "$ETC/updater-held" ] \
    || [ "$(cat "$ETC/updater-held")" != server-a-bootstrap-hold-v1 ]; then
    die "could not persist updater hold"
  fi
}

install_packages() {
  say "packages"
  apt-get update -q
  apt-get install -y -q --no-install-recommends ca-certificates curl gnupg unattended-upgrades ufw chrony \
    openssh-server python3 sudo "age=${AGE_VERSION}"
  apt-mark hold age >/dev/null
}

security_updates() {
  say "automatic security updates"
  write_if_changed "/etc/apt/apt.conf.d/20auto-upgrades" 0644 <<'EOF' || true
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
APT::Periodic::AutocleanInterval "7";
EOF
  # Reboots when an update needs one, at different hours on the two servers, so one always serves.
  local hour="03:30"
  [ "$SERVER_ROLE" = b ] && hour="05:30"
  [ "$SERVER_ROLE" = gpu ] && hour="04:30"
  write_if_changed "/etc/apt/apt.conf.d/52tervory-unattended" 0644 <<EOF || true
Unattended-Upgrade::Allowed-Origins {
        "\${distro_id}:\${distro_codename}-security";
        "\${distro_id}ESMApps:\${distro_codename}-apps-security";
        "\${distro_id}ESM:\${distro_codename}-infra-security";
};
// Docker is pinned and held; it moves only when this file's pinned versions change.
// The NVIDIA driver and toolkit are pinned and held the same way (GPU server).
Unattended-Upgrade::Package-Blacklist { "docker-ce"; "docker-ce-cli"; "docker-compose-plugin"; "containerd.io";
        "nvidia-"; "libnvidia-"; "linux-modules-nvidia-"; };
Unattended-Upgrade::Remove-Unused-Dependencies "true";
Unattended-Upgrade::Automatic-Reboot "true";
Unattended-Upgrade::Automatic-Reboot-Time "${hour}";
EOF
  systemctl enable --now unattended-upgrades >/dev/null
}

admin_user() {
  say "admin user and SSH keys"
  id tervory >/dev/null 2>&1 || useradd --create-home --shell /bin/bash tervory
  # No password exists ("*"), so sudo cannot ask for one; SSH keys are the only way in.
  usermod --password '*' tervory
  write_if_changed "/etc/sudoers.d/90-tervory" 0440 <<'EOF' || true
tervory ALL=(ALL) NOPASSWD:ALL
EOF
  visudo -cf "/etc/sudoers.d/90-tervory" >/dev/null
  install -d -m 0700 -o tervory -g tervory /home/tervory/.ssh
  local keys key key_list
  keys=""
  IFS=';' read -r -a key_list <<< "$ADMIN_SSH_KEYS"
  for key in "${key_list[@]}"; do
    key="$(printf '%s' "$key" | sed 's/^ *//; s/ *$//')"
    [ -z "$key" ] && continue
    case "$key" in ssh-ed25519\ *|ssh-rsa\ *|ecdsa-sha2-*|sk-ssh-ed25519@openssh.com\ *) ;; *) die "ADMIN_SSH_KEYS has an entry that is not a public key" ;; esac
    keys="${keys}${key}"$'\n'
  done
  [ -n "$keys" ] || die "ADMIN_SSH_KEYS has no usable key"
  printf '%s' "$keys" | write_if_changed /home/tervory/.ssh/authorized_keys 0600 || true
  chown tervory:tervory /home/tervory/.ssh/authorized_keys
}

ssh_keys_only() {
  say "SSH: keys only, no root login"
  if write_if_changed "/etc/ssh/sshd_config.d/00-tervory.conf" 0644 <<'EOF'
# Tervory: keys only, no root, one login.
PermitRootLogin no
PasswordAuthentication no
KbdInteractiveAuthentication no
PubkeyAuthentication yes
AuthenticationMethods publickey
PermitEmptyPasswords no
X11Forwarding no
AllowUsers tervory
EOF
  then
    sshd -t
    # Ubuntu 24.04 starts sshd from ssh.socket; a running sshd is reloaded, a new one reads this file.
    systemctl try-reload-or-restart ssh.service
  fi
}

firewall() {
  say "firewall: nothing in but SSH from ADMIN_IPS"
  local want stamp="$ETC/ufw.applied" ip ips
  read -r -a ips <<< "$ADMIN_IPS"
  want="$(printf '%s\n' "${ips[@]}" | sort -u)"
  if [ -f "$stamp" ] && [ "$(cat "$stamp")" = "$want" ] && ufw status | grep -q '^Status: active'; then
    return 0
  fi
  ufw --force reset >/dev/null
  ufw default deny incoming >/dev/null
  ufw default allow outgoing >/dev/null
  ufw default deny routed >/dev/null
  while read -r ip; do
    ufw allow proto tcp from "$ip" to any port 22 comment 'tervory admin ssh' >/dev/null
  done <<< "$want"
  ufw --force enable >/dev/null
  printf '%s\n' "$want" | write_if_changed "$stamp" 0644 || true
}

docker_engine() {
  say "Docker Engine ${DOCKER_VERSION} and Compose ${COMPOSE_VERSION}"
  install -d -m 0755 "/etc/apt/keyrings"
  local key="/etc/apt/keyrings/docker.asc" tmp found
  if [ ! -s "$key" ]; then
    tmp="$(mktemp)"
    curl -fsSL --proto '=https' --tlsv1.2 https://download.docker.com/linux/ubuntu/gpg -o "$tmp"
    found="$(gpg --batch --show-keys --with-colons "$tmp" | awk -F: '$1 == "fpr" {print $10; exit}')"
    [ "$found" = "$DOCKER_KEY_FINGERPRINT" ] || { rm -f "$tmp"; die "Docker's signing key has an unexpected fingerprint"; }
    install -m 0644 "$tmp" "$key"
    rm -f "$tmp"
  fi
  if write_if_changed "/etc/apt/sources.list.d/docker.list" 0644 <<EOF
deb [arch=amd64 signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu noble stable
EOF
  then
    apt-get update -q
  fi
  apt-mark unhold docker-ce docker-ce-cli docker-compose-plugin >/dev/null 2>&1 || true
  apt-get install -y -q --no-install-recommends --allow-downgrades \
    "docker-ce=${DOCKER_VERSION}" "docker-ce-cli=${DOCKER_VERSION}" containerd.io \
    "docker-compose-plugin=${COMPOSE_VERSION}"
  apt-mark hold docker-ce docker-ce-cli docker-compose-plugin >/dev/null
  # Container output goes to journald with the compose service and project as fields; Alloy
  # ships it from there. journald's limits (journald_limits) bound the disk it uses, and Docker
  # keeps its own small copy for `docker logs` (dual logging, on by default).
  if write_if_changed "/etc/docker/daemon.json" 0644 <<'EOF'
{
  "log-driver": "journald",
  "log-opts": {"tag": "{{.Name}}", "labels": "com.docker.compose.service,com.docker.compose.project"},
  "live-restore": true,
  "userland-proxy": false
}
EOF
  then
    systemctl restart docker
  fi
  systemctl enable --now docker >/dev/null
}

nvidia_gpu() {
  [ "$SERVER_ROLE" = gpu ] || return 0
  say "NVIDIA driver ${NVIDIA_DRIVER_BRANCH} ${NVIDIA_DRIVER_VERSION} and Container Toolkit ${NVIDIA_TOOLKIT_VERSION}"
  local key="/etc/apt/keyrings/nvidia-container-toolkit.asc" tmp found
  if [ ! -s "$key" ]; then
    tmp="$(mktemp)"
    curl -fsSL --proto '=https' --tlsv1.2 https://nvidia.github.io/libnvidia-container/gpgkey -o "$tmp"
    found="$(gpg --batch --show-keys --with-colons "$tmp" | awk -F: '$1 == "fpr" {print $10; exit}')"
    [ "$found" = "$NVIDIA_SIGNER_FINGERPRINT" ] || { rm -f "$tmp"; die "NVIDIA's signing key has an unexpected fingerprint"; }
    install -m 0644 "$tmp" "$key"
    rm -f "$tmp"
  fi
  if write_if_changed "/etc/apt/sources.list.d/nvidia-container-toolkit.list" 0644 <<EOF
deb [signed-by=${key}] https://nvidia.github.io/libnvidia-container/stable/deb/amd64 /
EOF
  then
    apt-get update -q
  fi
  local driver="nvidia-headless-${NVIDIA_DRIVER_BRANCH}-open" utils="nvidia-utils-${NVIDIA_DRIVER_BRANCH}"
  local held=("$driver" "$utils" nvidia-container-toolkit nvidia-container-toolkit-base libnvidia-container-tools libnvidia-container1)
  apt-mark unhold "${held[@]}" >/dev/null 2>&1 || true
  apt-get install -y -q --no-install-recommends --allow-downgrades \
    "${driver}=${NVIDIA_DRIVER_VERSION}" "${utils}=${NVIDIA_DRIVER_VERSION}" \
    "nvidia-container-toolkit=${NVIDIA_TOOLKIT_VERSION}" "nvidia-container-toolkit-base=${NVIDIA_TOOLKIT_VERSION}" \
    "libnvidia-container-tools=${NVIDIA_TOOLKIT_VERSION}" "libnvidia-container1=${NVIDIA_TOOLKIT_VERSION}"
  apt-mark hold "${held[@]}" >/dev/null
  # Docker hands a container the GPU through the toolkit's hook (compose: deploy.resources
  # devices, driver nvidia), so daemon.json stays as written above.
}

journald_limits() {
  say "journald size limits"
  if write_if_changed "/etc/systemd/journald.conf.d/90-tervory.conf" 0644 <<'EOF'
[Journal]
Storage=persistent
SystemMaxUse=2G
SystemKeepFree=10G
MaxRetentionSec=1month
# Every container logs through dockerd, which journald counts as one sender: the default
# burst (10000 lines in 30s) would drop lines from busy services.
RateLimitIntervalSec=30s
RateLimitBurst=200000
EOF
  then
    systemctl restart systemd-journald
  fi
}

swap() {
  say "swap ${SWAP_GB}G"
  local file="/swapfile"
  if [ "$SWAP_GB" -gt 0 ] && [ ! -f "$file" ]; then
    fallocate -l "${SWAP_GB}G" "$file"
    chmod 0600 "$file"
    mkswap "$file" >/dev/null
  fi
  if [ "$SWAP_GB" -gt 0 ]; then
    grep -q '^/swapfile ' "/etc/fstab" 2>/dev/null || echo '/swapfile none swap sw 0 0' >> "/etc/fstab"
    swapon --show=NAME --noheadings | grep -qx /swapfile || swapon /swapfile
  fi
  if write_if_changed "/etc/sysctl.d/90-tervory.conf" 0644 <<'EOF'
vm.swappiness = 10
EOF
  then
    sysctl --system >/dev/null
  fi
}

time_sync() {
  say "time sync (chrony, UTC)"
  timedatectl set-timezone UTC
  systemctl enable --now chrony >/dev/null
}

tervory_files() {
  say "release key, server identity, updater"
  install -d -m 0755 "$ETC"
  install -d -m 0700 "/var/lib/tervory"
  printf 'tervory-release namespaces="tervory-release" %s\n' "$RELEASE_SIGNING_PUBLIC_KEY" \
    | write_if_changed "$ETC/release-signers" 0644 || true
  printf 'SERVER_ROLE=%s\nRELEASE_REPO=%s\nGHCR_PULL_USER=%s\n' "$SERVER_ROLE" "$RELEASE_REPO" "$GHCR_PULL_USER" \
    | write_if_changed "$ETC/server.env" 0644 || true
  if [ ! -s "$ETC/age.key" ]; then
    (umask 077 && age-keygen -o "$ETC/age.key" 2>/dev/null)
  fi
  chmod 0600 "$ETC/age.key"
  printf '%s' "$TERVORY_UPDATER_B64" | base64 -d | write_if_changed "/usr/local/lib/tervory/updater.py" 0755 || true
  write_if_changed "/usr/local/bin/tervory-updater" 0755 <<'EOF' || true
#!/bin/sh
if [ -e /etc/tervory/updater-held ] || [ -L /etc/tervory/updater-held ]; then
  echo 'Tervory updater is held; separate activation approval is required.' >&2
  exit 78
fi
exec /usr/bin/python3 -I /usr/local/lib/tervory/updater.py "$@"
EOF
  write_if_changed "/usr/local/bin/tervory-settings" 0755 <<'EOF' || true
#!/bin/bash
# tervory-settings ghcr: store the GHCR read token (asked for, never echoed) as a Docker login.
set -euo pipefail
[ "$(id -u)" -eq 0 ] || { echo "run with sudo" >&2; exit 1; }
case "${1:-}" in
  ghcr)
    . /etc/tervory/server.env
    read -r -s -p "GHCR_PULL_TOKEN (read:packages): " token; echo
    [ -n "$token" ] || { echo "empty token" >&2; exit 1; }
    printf '%s' "$token" | docker login ghcr.io -u "$GHCR_PULL_USER" --password-stdin
    unset token ;;
  *) echo "usage: tervory-settings ghcr" >&2; exit 2 ;;
esac
EOF
  local changed=0
  write_if_changed "/etc/systemd/system/tervory-updater.service" 0644 <<'EOF' && changed=1
[Unit]
Description=Tervory updater: apply the signed release for this server
After=docker.service network-online.target
Wants=network-online.target
Requires=docker.service

[Service]
Type=oneshot
ExecStart=/usr/local/bin/tervory-updater check
TimeoutStartSec=3600
Nice=5
EOF
  write_if_changed "/etc/systemd/system/tervory-updater.timer" 0644 <<'EOF' && changed=1
[Unit]
Description=Check for a new Tervory release every minute

[Timer]
OnBootSec=1min
OnUnitInactiveSec=1min
RandomizedDelaySec=10s
Persistent=true

[Install]
WantedBy=timers.target
EOF
  [ "$changed" -eq 1 ] && systemctl daemon-reload
  if [ "$UPDATER_START_MODE" = automatic ]; then
    systemctl enable --now tervory-updater.timer >/dev/null
  else
    say "release updater installed and held; timer was not enabled or started"
  fi
}

metrics_writer() {
  say "metrics writer for monitoring (tervory-metrics)"
  install -d -m 0755 /var/lib/tervory-metrics
  printf '%s' "$TERVORY_METRICS_B64" | base64 -d | write_if_changed "/usr/local/lib/tervory/host_metrics.py" 0755 || true
  if write_if_changed "/etc/systemd/system/tervory-metrics.service" 0644 <<'EOF'
[Unit]
Description=Tervory metrics: this server's numbers for Grafana Alloy (monitoring)
After=docker.service
Wants=docker.service

[Service]
ExecStart=/usr/bin/python3 -I /usr/local/lib/tervory/host_metrics.py loop --out /var/lib/tervory-metrics --interval 15
Restart=always
RestartSec=5
Nice=5
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
ReadWritePaths=/var/lib/tervory-metrics
MemoryMax=128M
CPUQuota=20%

[Install]
WantedBy=multi-user.target
EOF
  then
    systemctl daemon-reload
  fi
  systemctl enable --now tervory-metrics.service >/dev/null
}

summary() {
  local recipient
  recipient="$(grep -o 'age1[0-9a-z]*' "$ETC/age.key" | head -n1)"
  if [ "$UPDATER_START_MODE" = held ]; then
    say "done. Server ${SERVER_ROLE} platform prepared; application release updater remains held."
  else
    say "done. Server ${SERVER_ROLE} is ready for its first release."
  fi
  if [ "$SERVER_ROLE" = gpu ] && ! nvidia-smi >/dev/null 2>&1; then
    say "The NVIDIA driver loads after one reboot: sudo reboot, then nvidia-smi shows the GPU."
  fi
  say "Add this as the GitHub variable SERVER_${SERVER_ROLE^^}_AGE_RECIPIENT (a public key):"
  printf '%s\n' "$recipient"
  if [ "$UPDATER_START_MODE" = held ]; then
    say "Keep the hold in place until the separately approved activation procedure."
    return 0
  fi
  if [ ! -s /root/.docker/config.json ] || ! grep -q ghcr.io /root/.docker/config.json; then
    say "Then run: sudo tervory-settings ghcr   (paste the GHCR read token when asked)"
  fi
}

main() {
  check_settings
  check_updater_hold
  prepare_updater_hold
  install_packages
  security_updates
  admin_user
  ssh_keys_only
  firewall
  docker_engine
  nvidia_gpu
  journald_limits
  swap
  time_sync
  tervory_files
  metrics_writer
  summary
}

main "$@"
