#!/usr/bin/env bash
set -euo pipefail

echo "=== Copilot K8s POC — Teardown ==="
echo ""

echo "▶ Deleting jobs..."
kubectl delete jobs -l app=copilot-poc --ignore-not-found

echo "▶ Deleting git server..."
kubectl delete deployment git-server --ignore-not-found
kubectl delete svc git-server --ignore-not-found

echo "▶ Deleting secrets..."
kubectl delete secret copilot-auth --ignore-not-found
kubectl delete secret git-ssh-key --ignore-not-found

echo "▶ Killing any port-forwards on 2222..."
lsof -ti tcp:2222 | xargs kill 2>/dev/null || true

echo ""
echo "=== Down. ==="
