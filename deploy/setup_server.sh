#!/usr/bin/env bash
# One-time setup of a fresh Ubuntu 24.04 server (Oracle Cloud A1, ARM) for Reach.
# Run as the default "ubuntu" user:  bash setup_server.sh
# It creates the "reach" user, installs system packages and Python 3.11, and hardens SSH.
# It does NOT copy code or secrets and does NOT start the service (see scripts/deploy_server.sh).
set -euo pipefail

sudo apt-get update -y
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y \
  ffmpeg fonts-liberation fonts-dejavu-core sqlite3 rsync curl ca-certificates unattended-upgrades
sudo dpkg-reconfigure -f noninteractive unattended-upgrades

# Service user with the same SSH key as "ubuntu".
if ! id reach >/dev/null 2>&1; then
  sudo adduser --disabled-password --gecos "Reach engine" reach
fi
sudo mkdir -p /home/reach/.ssh /home/reach/reach/storage/logs /home/reach/reach/config
sudo cp ~/.ssh/authorized_keys /home/reach/.ssh/authorized_keys
sudo chown -R reach:reach /home/reach
sudo chmod 700 /home/reach/.ssh /home/reach/reach/config
sudo chmod 600 /home/reach/.ssh/authorized_keys

# The reach user may control only its own service (deploys restart it).
echo 'reach ALL=(root) NOPASSWD: /usr/bin/systemctl start reach, /usr/bin/systemctl stop reach, /usr/bin/systemctl restart reach, /usr/bin/systemctl status reach' \
  | sudo tee /etc/sudoers.d/reach >/dev/null
sudo chmod 440 /etc/sudoers.d/reach
sudo visudo -cf /etc/sudoers.d/reach

# Python 3.11 via uv (Ubuntu 24.04 ships 3.12; the project is tested on 3.11).
sudo -u reach bash -lc 'curl -LsSf https://astral.sh/uv/install.sh | sh'
sudo -u reach bash -lc '~/.local/bin/uv python install 3.11'

# SSH: keys only.
sudo sed -i 's/^#\?PasswordAuthentication.*/PasswordAuthentication no/' /etc/ssh/sshd_config
sudo sed -i 's/^#\?PermitRootLogin.*/PermitRootLogin no/' /etc/ssh/sshd_config
sudo systemctl reload ssh || sudo systemctl reload sshd

# Reach needs no inbound ports (Telegram uses polling); Oracle's security list already allows only 22.
echo "Server ready. Next, on the Mac: scripts/deploy_server.sh <server-ip>"
