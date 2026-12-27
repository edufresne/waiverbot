#!/usr/bin/env bash
# Build, push and deploy to the current kubectl context.
# Usage: k8s/deploy.sh <image repository>, e.g. k8s/deploy.sh ghcr.io/you/waiverbot
# Outside a checkout (e.g. piped from curl) it first clones the repo into ./waiverbot, or updates it.
set -euo pipefail
: "${1:?usage: deploy.sh <image repository>}"

root="$(dirname "${BASH_SOURCE[0]:-}")/.."
if [ -f "$root/k8s/config.yaml" ]; then
  cd "$root"
else
  if [ -d waiverbot ]; then
    git -C waiverbot pull --ff-only
  else
    git clone https://github.com/edufresne/waiverbot.git
  fi
  cd waiverbot
fi

# A new tag each time makes Kubernetes restart the pod, which also picks up .env changes.
image="$1:$(date +%Y%m%d%H%M%S)"
echo "Deploying $image to $(kubectl config current-context)"

# shortcut: builds for the first node's CPU type, use a multi-arch build if nodes differ
arch=$(kubectl get nodes -o jsonpath='{.items[0].status.nodeInfo.architecture}')
docker build --platform "linux/$arch" -t "$image" .
docker push "$image"

# No .env: keep the login already in the cluster, or generate one on a first install.
if [ ! -f .env ] && [ -z "$(kubectl get secret waiverbot --ignore-not-found -o name)" ]; then
  password=$(openssl rand -hex 16)
  (umask 077 && printf 'ADMIN_PASSWORD=%s\nADMIN_USER=admin\n' "$password" > .env)
  echo "Generated a login, saved in $PWD/.env"
fi
if [ -f .env ]; then
  kubectl create secret generic waiverbot --from-env-file=.env --dry-run=client -o yaml | kubectl apply -f -
fi
sed "s|image: waiverbot .*|image: $image|" k8s/config.yaml | kubectl apply -f -
kubectl rollout status deployment/waiverbot --timeout=180s
