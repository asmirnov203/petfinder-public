#!/bin/bash
# One-time setup of a fresh Ubuntu 24.04 VPS for Pronađi ljubimca.
#
# Run as root, once, right after the server is created:
#   ssh root@SERVER 'bash -s' < deploy/setup-server.sh
# OVH (logs in as "ubuntu"):
#   ssh ubuntu@SERVER 'sudo bash -s' < deploy/setup-server.sh
# It can also be pasted as "cloud-init / user data" when creating the server.
# Safe to run again.
#
# What it does: creates user "petfinder" (SSH key only, docker + sudo),
# turns off password and root login over SSH, firewall (22, 80, 443),
# fail2ban, automatic security updates, Docker with log rotation,
# swap, Belgrade time zone, nightly backup cron.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive

APP_USER=petfinder
APP_DIR=/opt/petfinder
SWAP_GB=4

if [ "$(id -u)" -ne 0 ]; then echo "Run as root"; exit 1; fi
# Your SSH key: with sudo (OVH logs in as "ubuntu") take the sudo user's keys,
# otherwise root's (Hetzner, netcup). Cloud images may prefix root's key with
# a forced "Please login as ubuntu" command, so keep only the key part.
SRC=/root/.ssh/authorized_keys
if [ -n "${SUDO_USER:-}" ] && [ "$SUDO_USER" != root ]; then SRC=$(getent passwd "$SUDO_USER" | cut -d: -f6)/.ssh/authorized_keys; fi
KEYS=$(grep -Eo '(ssh-(ed25519|rsa)|ecdsa-sha2-nistp[0-9]+|sk-[a-z0-9@.-]+) [A-Za-z0-9+/=]+.*' "$SRC" 2>/dev/null || true)
if [ -z "$KEYS" ]; then
  echo "No SSH key found in $SRC. Add your key when creating the server; refusing to lock SSH down."
  exit 1
fi

echo "== packages"
apt-get update -q
apt-get -y -q upgrade
apt-get -y -q install ca-certificates curl gnupg ufw fail2ban unattended-upgrades \
  sqlite3 rsync htop ncdu cron openssl adduser util-linux age rclone

echo "== time zone"
timedatectl set-timezone Europe/Belgrade || true

echo "== user $APP_USER"
if ! id "$APP_USER" >/dev/null 2>&1; then
  adduser --disabled-password --gecos "" "$APP_USER"
fi
install -d -m 700 -o "$APP_USER" -g "$APP_USER" /home/$APP_USER/.ssh
printf '%s\n' "$KEYS" > /home/$APP_USER/.ssh/authorized_keys
chown "$APP_USER:$APP_USER" /home/$APP_USER/.ssh/authorized_keys
chmod 600 /home/$APP_USER/.ssh/authorized_keys
echo "$APP_USER ALL=(ALL) NOPASSWD:ALL" > /etc/sudoers.d/90-$APP_USER
chmod 440 /etc/sudoers.d/90-$APP_USER

echo "== SSH: keys only, no root"
cat > /etc/ssh/sshd_config.d/10-petfinder.conf <<'EOF'
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
EOF
sshd -t && systemctl reload ssh

echo "== firewall"
ufw allow OpenSSH
ufw allow 80/tcp
ufw allow 443/tcp
ufw allow 443/udp
ufw --force enable

echo "== fail2ban"
cat > /etc/fail2ban/jail.d/sshd.local <<'EOF'
[sshd]
enabled = true
maxretry = 5
bantime = 1h
EOF
systemctl enable --now fail2ban
systemctl restart fail2ban

echo "== automatic security updates (reboot at 04:30 if a kernel update needs it)"
cat > /etc/apt/apt.conf.d/20auto-upgrades <<'EOF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
EOF
cat > /etc/apt/apt.conf.d/52petfinder-upgrades <<'EOF'
Unattended-Upgrade::Automatic-Reboot "true";
Unattended-Upgrade::Automatic-Reboot-Time "04:30";
EOF

echo "== swap ${SWAP_GB}G"
if ! swapon --show | grep -q /swapfile; then
  fallocate -l ${SWAP_GB}G /swapfile
  chmod 600 /swapfile
  mkswap /swapfile
  swapon /swapfile
  grep -q '^/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi
sysctl -w vm.swappiness=10 >/dev/null
echo 'vm.swappiness=10' > /etc/sysctl.d/90-swappiness.conf

echo "== Docker"
if ! command -v docker >/dev/null 2>&1; then
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
  . /etc/os-release
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $VERSION_CODENAME stable" \
    > /etc/apt/sources.list.d/docker.list
  apt-get update -q
  apt-get -y -q install docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
fi
# Without this, container logs grow until the disk is full
cat > /etc/docker/daemon.json <<'EOF'
{
  "log-driver": "json-file",
  "log-opts": { "max-size": "20m", "max-file": "5" }
}
EOF
systemctl enable docker
systemctl restart docker
usermod -aG docker "$APP_USER"

echo "== app folder $APP_DIR"
install -d -o "$APP_USER" -g "$APP_USER" "$APP_DIR"

echo "== nightly backup (runs once the app is deployed)"
cat > /etc/cron.d/petfinder-backup <<EOF
15 3 * * * root [ -x $APP_DIR/backup.sh ] && $APP_DIR/backup.sh >> /var/log/petfinder-backup.log 2>&1
EOF

echo
echo "Done. From now on log in as: ssh $APP_USER@$(hostname -I | cut -d' ' -f1)"
echo "Root login over SSH is now off."
