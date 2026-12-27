#!/usr/bin/env bash
# Build, push and deploy to the current kubectl context.
# Usage: k8s/deploy.sh <image repository>, e.g. k8s/deploy.sh ghcr.io/you/waiverbot
set -euo pipefail
cd "$(dirname "$0")/.."

# A new tag each time makes Kubernetes restart the pod, which also picks up .env changes.
image="${1:?usage: k8s/deploy.sh <image repository>}:$(date +%Y%m%d%H%M%S)"
echo "Deploying $image to $(kubectl config current-context)"

# shortcut: builds for the first node's CPU type, use a multi-arch build if nodes differ
arch=$(kubectl get nodes -o jsonpath='{.items[0].status.nodeInfo.architecture}')
docker build --platform "linux/$arch" -t "$image" .
docker push "$image"

kubectl create secret generic waiverbot --from-env-file=.env --dry-run=client -o yaml | kubectl apply -f -
sed "s|image: waiverbot .*|image: $image|" k8s/config.yaml | kubectl apply -f -
kubectl rollout status deployment/waiverbot --timeout=180s
