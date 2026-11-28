#!/usr/bin/env bash
# VM bootstrap and hardening (SPEC-25 commit 4; architecture section 20 "Host").
#
#   sudo ADMIN_USER=<your login> bash deploy/scripts/bootstrap-vm.sh
#
# Idempotent: safe to run again after an upgrade. It takes a fresh Ubuntu 24.04 VM to a host that
# can run the Lanyard stack:
#   - security updates now, and unattended security upgrades from then on;
#   - Docker Engine and the Compose plugin from Docker's apt repository, with log rotation;
#   - SOPS and age (the encrypted configuration, deploy/env/);
#   - ufw: SSH (rate-limited), HTTP and HTTPS only;
#   - SSH by key only, no root login (only once ADMIN_USER has a working authorized_keys);
#   - fail2ban on SSH;
#   - a `deploy` user for releases (docker group, its key restricted to deploy/scripts/ssh-gate.sh);
#   - /opt/lanyard (releases, encrypted env, backups) and a swap file.
#
# It never removes the admin's sudo or keys. Read docs/runbooks/deploy.md before running it.
set -euo pipefail

ADMIN_USER=${ADMIN_USER:-${SUDO_USER:-}}
DEPLOY_USER=${DEPLOY_USER:-deploy}
LANYARD_HOME=${LANYARD_HOME:-/opt/lanyard}
SOPS_VERSION=${SOPS_VERSION:-3.13.3}
SWAP_SIZE_GB=${SWAP_SIZE_GB:-4}

log() { printf '\n==> %s\n' "$*"; }
die() { printf 'bootstrap: %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "run as root (sudo)"
[ -n "$ADMIN_USER" ] || die "set ADMIN_USER to the login that keeps sudo"
id "$ADMIN_USER" >/dev/null 2>&1 || die "no user $ADMIN_USER"
. /etc/os-release
[ "$ID" = ubuntu ] || die "Ubuntu only (found $ID)"

export DEBIAN_FRONTEND=noninteractive

log "Packages and security updates"
apt-get update -q
apt-get upgrade -y -q
apt-get install -y -q ca-certificates curl gnupg ufw fail2ban unattended-upgrades age rsync jq \
  apache2-utils

log "Unattended security upgrades"
cat > /etc/apt/apt.conf.d/20auto-upgrades <<'EOF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
APT::Periodic::AutocleanInterval "7";
EOF

log "Docker Engine and Compose"
if ! command -v docker >/dev/null 2>&1; then
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] \
https://download.docker.com/linux/ubuntu ${VERSION_CODENAME} stable" \
    > /etc/apt/sources.list.d/docker.list
  apt-get update -q
  apt-get install -y -q docker-ce docker-ce-cli containerd.io docker-buildx-plugin \
    docker-compose-plugin
fi
install -d -m 0755 /etc/docker
cat > /etc/docker/daemon.json <<'EOF'
{
  "log-driver": "json-file",
  "log-opts": { "max-size": "20m", "max-file": "5" },
  "live-restore": true,
  "no-new-privileges": true
}
EOF
systemctl enable docker >/dev/null
systemctl restart docker

log "SOPS ${SOPS_VERSION}"
if ! sops --version 2>/dev/null | grep -q "${SOPS_VERSION}"; then
  tmp=$(mktemp -d)
  base="https://github.com/getsops/sops/releases/download/v${SOPS_VERSION}"
  curl -fsSL -o "$tmp/sops" "$base/sops-v${SOPS_VERSION}.linux.amd64"
  curl -fsSL -o "$tmp/sums" "$base/sops-v${SOPS_VERSION}.checksums.txt"
  expected=$(awk -v f="sops-v${SOPS_VERSION}.linux.amd64" '$2 == f {print $1}' "$tmp/sums")
  actual=$(sha256sum "$tmp/sops" | awk '{print $1}')
  [ -n "$expected" ] && [ "$expected" = "$actual" ] || die "sops checksum mismatch"
  install -m 0755 "$tmp/sops" /usr/local/bin/sops
  rm -rf "$tmp"
fi

log "Kernel settings (Valkey and ClickHouse; IPv6 off unless LANYARD_IPV6=1)"
cat > /etc/sysctl.d/90-lanyard.conf <<'EOF'
vm.overcommit_memory = 1
vm.swappiness = 10
net.core.somaxconn = 1024
EOF
# A VM whose IPv6 route is broken makes downloads (image pulls, ACME, model providers) fail at
# random when a host answers on IPv6 first. The DNS has A records only, so nothing needs it.
if [ "${LANYARD_IPV6:-0}" != 1 ]; then
  cat > /etc/sysctl.d/91-lanyard-ipv6.conf <<'EOF'
net.ipv6.conf.all.disable_ipv6 = 1
net.ipv6.conf.default.disable_ipv6 = 1
net.ipv6.conf.lo.disable_ipv6 = 0
EOF
fi
sysctl --system >/dev/null

log "Swap (${SWAP_SIZE_GB} GB)"
if ! swapon --show | grep -q /swapfile; then
  fallocate -l "${SWAP_SIZE_GB}G" /swapfile
  chmod 600 /swapfile
  mkswap /swapfile >/dev/null
  swapon /swapfile
  grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

log "Deploy user and ${LANYARD_HOME}"
id "$DEPLOY_USER" >/dev/null 2>&1 || useradd --system --create-home --home-dir "/home/$DEPLOY_USER" \
  --shell /bin/bash "$DEPLOY_USER"
usermod -aG docker "$DEPLOY_USER"
usermod -aG docker "$ADMIN_USER"
install -d -m 0750 -o "$DEPLOY_USER" -g "$DEPLOY_USER" "$LANYARD_HOME" \
  "$LANYARD_HOME/releases" "$LANYARD_HOME/backups" "$LANYARD_HOME/run"
install -d -m 0700 -o "$DEPLOY_USER" -g "$DEPLOY_USER" "$LANYARD_HOME/age"
install -d -m 0700 -o "$DEPLOY_USER" -g "$DEPLOY_USER" "/home/$DEPLOY_USER/.ssh"
touch "/home/$DEPLOY_USER/.ssh/authorized_keys"
chown "$DEPLOY_USER:$DEPLOY_USER" "/home/$DEPLOY_USER/.ssh/authorized_keys"
chmod 600 "/home/$DEPLOY_USER/.ssh/authorized_keys"
# The admin may read the releases and logs; only root and deploy read the age key.
usermod -aG "$DEPLOY_USER" "$ADMIN_USER"

log "Firewall (ufw)"
ufw default deny incoming >/dev/null
ufw default allow outgoing >/dev/null
ufw limit 22/tcp comment 'SSH' >/dev/null
ufw allow 80/tcp comment 'HTTP (ACME and redirects)' >/dev/null
ufw allow 443/tcp comment 'HTTPS' >/dev/null
ufw allow 443/udp comment 'HTTP/3' >/dev/null
ufw --force enable >/dev/null
ufw status verbose | sed -n '1,20p'

log "fail2ban (sshd)"
cat > /etc/fail2ban/jail.d/lanyard.local <<'EOF'
[sshd]
enabled = true
backend = systemd
maxretry = 5
findtime = 10m
bantime = 1h
EOF
systemctl enable fail2ban >/dev/null
systemctl restart fail2ban

log "SSH: keys only"
admin_home=$(getent passwd "$ADMIN_USER" | cut -d: -f6)
if [ -s "$admin_home/.ssh/authorized_keys" ]; then
  cat > /etc/ssh/sshd_config.d/00-lanyard-hardening.conf <<'EOF'
# Lanyard hardening (deploy/scripts/bootstrap-vm.sh). Files in sshd_config.d are read in order
# and the first value wins, so this file sorts first.
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
PubkeyAuthentication yes
AuthenticationMethods publickey
MaxAuthTries 3
X11Forwarding no
AllowAgentForwarding no
AllowTcpForwarding local
EOF
  sshd -t
  systemctl reload ssh
  echo "password logins are now off; keys only"
else
  echo "WARNING: $ADMIN_USER has no authorized_keys; password logins left ON" >&2
fi

log "Done"
docker --version
docker compose version
sops --version 2>/dev/null | head -1
age --version
