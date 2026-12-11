#!/usr/bin/env bash
# Bootstrap Stampede on an Oracle Cloud Always Free Ubuntu aarch64 VM.
set -euo pipefail

sudo apt-get update -y
sudo apt-get install -y ca-certificates curl git ufw

if ! command -v docker >/dev/null 2>&1; then
  curl -fsSL https://get.docker.com | sudo sh
  sudo usermod -aG docker "$USER"
fi

sudo ufw default deny incoming
sudo ufw default allow outgoing
sudo ufw allow 22/tcp
sudo ufw allow 80/tcp
sudo ufw allow 443/tcp
sudo ufw --force enable

if [ ! -d "$HOME/stampede" ]; then
  echo "Copy or clone the stampede repository into $HOME/stampede before starting compose."
  exit 0
fi

cd "$HOME/stampede"
docker compose -p stampede-live --profile core --profile observability up -d --build
