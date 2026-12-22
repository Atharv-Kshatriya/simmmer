#!/usr/bin/env bash
# Sets up and starts the Simmmer stack on one Ubuntu 22.04/24.04 server (x86 or ARM;
# written for an Azure for Students VM). Safe to run again after a code update.
#
#   bash deploy/server-setup.sh <public-ip>
#
# deploy/push.sh copies the code to ~/simmmer and runs this for you.
set -euo pipefail
cd "$(dirname "$0")/.."

IP="${1:?usage: bash deploy/server-setup.sh <public-ip>}"
DASH="${IP//./-}"

# 1. Docker, from Ubuntu's own packages.
if ! command -v docker >/dev/null 2>&1; then
  sudo apt-get update -q
  sudo apt-get install -y -q docker.io docker-compose-v2
  sudo systemctl enable --now docker
fi

# 2. Swap, so a 1–2 GB VM survives the image build and Postgres + API + worker together.
if [ "$(swapon --noheadings | wc -l)" -eq 0 ]; then
  sudo fallocate -l 2G /swapfile
  sudo chmod 600 /swapfile
  sudo mkswap /swapfile >/dev/null
  sudo swapon /swapfile
  echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab >/dev/null
fi

# 3. Some images (Oracle's, for one) reject everything except SSH in iptables. Open 80
#    and 443 here; the cloud firewall (Azure: network security group) must allow them too.
for port in 80 443; do
  if ! sudo iptables -C INPUT -p tcp -m state --state NEW --dport "$port" -j ACCEPT 2>/dev/null; then
    sudo iptables -I INPUT 1 -p tcp -m state --state NEW --dport "$port" -j ACCEPT
  fi
done
if command -v netfilter-persistent >/dev/null 2>&1; then
  sudo netfilter-persistent save >/dev/null
fi

# 4. .env with fresh secrets, created once and never overwritten.
if [ ! -f .env ]; then
  umask 077
  cat > .env <<EOF
# Created by deploy/server-setup.sh on $(date -u +%Y-%m-%d). Keep a copy of the
# CONTACT_KEY somewhere safe: without it, stored phone numbers cannot be read.
POSTGRES_PASSWORD=$(openssl rand -hex 24)
SIMMMER_TZ=Asia/Kolkata
SIMMMER_ICON_MODEL=icon_global
SIMMMER_CORRECTOR=none
SIMMMER_ADMIN_TOKEN=$(openssl rand -base64 32 | tr '+/' '-_' | tr -d '=')
SIMMMER_ALERT_WEBHOOK_URL=
SIMMMER_CHANNEL=assisted
SIMMMER_CONTACT_KEY=$(openssl rand -base64 32 | tr '+/' '-_')
SIMMMER_BACKUP_KEEP_DAYS=14
API_DOMAIN=api-$DASH.sslip.io
SCOREBOARD_DOMAIN=heat-$DASH.sslip.io
EOF
  echo "Created .env with new secrets."
fi

# 5. Build and start, then create the tables (init-db only adds what is missing).
sudo docker compose up -d --build
sudo docker compose exec -T api simmmer init-db

API_DOMAIN="$(grep '^API_DOMAIN=' .env | cut -d= -f2)"
SCOREBOARD_DOMAIN="$(grep '^SCOREBOARD_DOMAIN=' .env | cut -d= -f2)"
echo
echo "API and review screen: https://$API_DOMAIN  (/healthz, /admin)"
echo "Public scoreboard:     https://$SCOREBOARD_DOMAIN"
echo "Admin token:           grep SIMMMER_ADMIN_TOKEN ~/simmmer/.env"
