#!/usr/bin/env bash
# Install the Lumio server runner on a fresh Ubuntu 24.04 VM (docs/SERVER_RUNNER.md).
#
#   sudo bash install.sh --domain runner.example.com
#
# Run from a copy of apps/runner. Safe to re-run (keeps the existing token).
# Needs: a DNS A record for the domain pointing at this VM, ports 80 and 443 open.
set -euo pipefail

DOMAIN=""
GVISOR=0
while [ $# -gt 0 ]; do
  case "$1" in
    --domain) DOMAIN="$2"; shift 2 ;;
    --gvisor) GVISOR=1; shift ;;
    *) echo "unknown option $1" >&2; exit 2 ;;
  esac
done
[ "$(id -u)" = 0 ] || { echo "run with sudo" >&2; exit 1; }
[ -n "$DOMAIN" ] || { echo "usage: sudo bash install.sh --domain runner.example.com [--gvisor]" >&2; exit 2; }
HERE="$(cd "$(dirname "$0")" && pwd)"

echo "== packages"
apt-get update -q
apt-get install -y -q docker.io python3 curl ufw unattended-upgrades iptables-persistent debian-keyring debian-archive-keyring apt-transport-https
systemctl enable --now docker
dpkg-reconfigure -f noninteractive unattended-upgrades || true

if [ "$GVISOR" = 1 ]; then
  echo "== gVisor"
  curl -fsSL https://gvisor.dev/archive.key | gpg --dearmor -o /usr/share/keyrings/gvisor-archive-keyring.gpg
  echo "deb [signed-by=/usr/share/keyrings/gvisor-archive-keyring.gpg] https://storage.googleapis.com/gvisor/releases release main" > /etc/apt/sources.list.d/gvisor.list
  apt-get update -q && apt-get install -y -q runsc
  runsc install && systemctl restart docker
fi

echo "== box network (boxes can't reach each other or the cloud metadata address)"
docker network inspect lumio-boxes >/dev/null 2>&1 || \
  docker network create --driver bridge -o com.docker.network.bridge.enable_icc=false lumio-boxes
iptables -C DOCKER-USER -d 169.254.169.254 -j DROP 2>/dev/null || iptables -I DOCKER-USER -d 169.254.169.254 -j DROP
netfilter-persistent save || true

echo "== box image"
docker build -t lumio-box:latest -f "$HERE/box.Dockerfile" "$HERE"

echo "== runner"
id lumio-runner >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin lumio-runner
usermod -aG docker lumio-runner
install -d -m 755 /opt/lumio-runner
install -m 644 "$HERE/runner.py" /opt/lumio-runner/runner.py
NEW_TOKEN=0
if [ ! -f /etc/lumio-runner.env ]; then
  NEW_TOKEN=1
  umask 077
  {
    echo "RUNNER_TOKEN=$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')"
    echo "RUNNER_BIND=127.0.0.1"
    echo "RUNNER_PORT=8790"
    echo "RUNNER_MAX_BOXES=6"
    echo "RUNNER_BOX_MEMORY=3g"
    echo "RUNNER_BOX_CPUS=2"
    echo "RUNNER_IDLE_MINUTES=20"
    [ "$GVISOR" = 1 ] && echo "RUNNER_RUNTIME=runsc"
  } > /etc/lumio-runner.env
  chown root:lumio-runner /etc/lumio-runner.env
  chmod 640 /etc/lumio-runner.env
fi
install -m 644 "$HERE/lumio-runner.service" /etc/systemd/system/lumio-runner.service
systemctl daemon-reload
systemctl enable --now lumio-runner
systemctl restart lumio-runner

echo "== HTTPS (Caddy)"
if ! command -v caddy >/dev/null; then
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' > /etc/apt/sources.list.d/caddy-stable.list
  apt-get update -q && apt-get install -y -q caddy
fi
cat > /etc/caddy/Caddyfile <<EOF
$DOMAIN {
  request_body {
    max_size 64MB
  }
  reverse_proxy 127.0.0.1:8790
}
EOF
systemctl reload caddy || systemctl restart caddy

echo "== firewall"
ufw allow OpenSSH >/dev/null
ufw allow 80/tcp >/dev/null
ufw allow 443/tcp >/dev/null
ufw --force enable >/dev/null

echo
echo "Done. Runner: https://$DOMAIN"
if [ "$NEW_TOKEN" = 1 ]; then
  echo "Set these on the Lumio API service (Render > Environment), then redeploy:"
  echo "  SERVER_RUNNER_URL=https://$DOMAIN"
  echo "  SERVER_RUNNER_TOKEN=<the RUNNER_TOKEN line in /etc/lumio-runner.env>"
  echo "Read it with: sudo grep RUNNER_TOKEN /etc/lumio-runner.env"
fi
