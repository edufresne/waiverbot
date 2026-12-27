#!/usr/bin/env bash
# Pull the published image and start waiverbot with Docker Compose. Rerun to update.
# Usage: ./deploy.sh
# Outside a checkout (e.g. piped from curl) it first downloads compose.yaml into ./waiverbot.
set -euo pipefail

root="$(dirname "${BASH_SOURCE[0]:-}")"
if [ -d "$root/src/waiverbot" ]; then
  cd "$root"
else
  mkdir -p waiverbot
  cd waiverbot
  curl -fsSL https://raw.githubusercontent.com/edufresne/waiverbot/main/compose.yaml -o compose.yaml
fi

if [ ! -f .env ]; then
  password=$(openssl rand -hex 16)
  (umask 077 && printf 'ADMIN_PASSWORD=%s\nADMIN_USER=admin\n' "$password" > .env)
  echo "Generated a login, saved in $PWD/.env"
fi

docker compose up -d --pull always --wait --wait-timeout 180
echo "Running at http://localhost:8080"
