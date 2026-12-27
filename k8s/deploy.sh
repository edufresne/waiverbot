#!/usr/bin/env bash
# Build the image locally, load it into kind and deploy to the current kubectl context.
# Usage: k8s/deploy.sh
# Outside a checkout (e.g. piped from curl) it first clones the repo into ./waiverbot, or updates it.
set -euo pipefail

# Other clusters can't see a local image, and replacing a running pod there would take it down.
context=$(kubectl config current-context)
if [[ $context != kind-* ]]; then
  echo "Current kubectl context '$context' is not a kind cluster" >&2
  exit 1
fi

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
image="waiverbot:$(date +%Y%m%d%H%M%S)"
echo "Deploying $image to $context"

docker build -t "$image" .
kind load docker-image "$image" --name "${context#kind-}"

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
