#!/usr/bin/env bash
# Sets up the demo on a fresh Ubuntu 24.04 host (the EC2 instance). Safe to run again.
# Run as root after the bank stack is up (see README.md, step 3):  sudo ./setup.sh
set -euo pipefail
REPO=${REPO:-https://github.com/tapstate/osbench}
BRANCH=${BRANCH:-main}

apt-get update -q
apt-get install -yq python3-venv python3-pip git curl ca-certificates debian-keyring debian-archive-keyring apt-transport-https

# Docker, for the Python sandbox (and the bank stack)
if ! command -v docker >/dev/null; then
  curl -fsSL https://get.docker.com | sh
fi
# Node 22, to build the pages
if ! command -v node >/dev/null || [ "$(node -p 'process.versions.node.split(".")[0]')" -lt 18 ]; then
  curl -fsSL https://deb.nodesource.com/setup_22.x | bash -
  apt-get install -yq nodejs
fi
# Caddy, for HTTPS
if ! command -v caddy >/dev/null; then
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' > /etc/apt/sources.list.d/caddy-stable.list
  apt-get update -q && apt-get install -yq caddy
fi

id osbench >/dev/null 2>&1 || useradd --system --create-home --home-dir /var/lib/osbench --shell /usr/sbin/nologin osbench
# The service starts sandbox containers, so it needs the Docker socket. This is root-equivalent on
# the host; the agents' own code only ever runs inside those locked-down containers.
usermod -aG docker osbench

if [ ! -d /opt/osbench/.git ]; then
  git clone --branch "$BRANCH" "$REPO" /opt/osbench
else
  git -C /opt/osbench fetch origin "$BRANCH" && git -C /opt/osbench checkout -q FETCH_HEAD
fi
python3 -m venv /opt/osbench/venv
/opt/osbench/venv/bin/pip install -q -r /opt/osbench/server/requirements.txt
(cd /opt/osbench/web && npm ci --no-audit --no-fund && npm run build)
mkdir -p /opt/osbench/server/var/sandbox
chown -R osbench:osbench /opt/osbench/server/var

# The sandbox image (python-data:3.12) comes from agent-state-bench's stack/python-data.Dockerfile.
docker image inspect python-data:3.12 >/dev/null 2>&1 || echo "WARNING: build the python-data:3.12 image (README step 3)"

install -d -m 750 -o root -g osbench /etc/osbench
[ -f /etc/osbench/osbench.env ] || install -m 640 -o root -g osbench /opt/osbench/deploy/osbench.env.example /etc/osbench/osbench.env
install -m 644 /opt/osbench/deploy/osbench.service /etc/systemd/system/osbench.service
# Installed, not started: it writes to banksrc, so it is enabled by hand once banksrc-roles.sql has
# run and the baseline is saved (server/README.md, "The agents and the live data").
install -m 644 /opt/osbench/deploy/osbench-generator.service /etc/systemd/system/osbench-generator.service
install -m 644 /opt/osbench/deploy/Caddyfile /etc/caddy/Caddyfile
mkdir -p /var/log/caddy && chown caddy:caddy /var/log/caddy
systemctl daemon-reload
systemctl enable --now osbench
systemctl reload caddy || systemctl restart caddy
echo "done: edit /etc/osbench/osbench.env (read-only DB users), then: systemctl restart osbench"
echo "for live data: write /etc/osbench/generator.env, save the baseline, then: systemctl enable --now osbench-generator"
