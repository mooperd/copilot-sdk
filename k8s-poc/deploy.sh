#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
IMAGE_NAME="copilot-poc-agent"
NUM_TASKS="${1:-10}"

echo "=== Copilot K8s POC ==="
echo "Tasks to launch: $NUM_TASKS"
echo ""

# ── Step 1: Build the container image ──
echo "▶ Building container image: $IMAGE_NAME"
BUILD_ARGS=""
if [ -n "${GIT_TOKEN:-}" ]; then
  BUILD_ARGS="--build-arg GIT_TOKEN=$GIT_TOKEN"
fi
docker build $BUILD_ARGS -t "$IMAGE_NAME:latest" "$SCRIPT_DIR"
echo ""

# ── Step 2: Check the secret exists ──
if ! kubectl get secret copilot-auth &>/dev/null; then
  echo "✗ Secret 'copilot-auth' not found."
  echo ""
  echo "  Create it with your GitHub token:"
  echo ""
  echo "    kubectl create secret generic copilot-auth \\"
  echo "      --from-literal=github-token=\$GITHUB_TOKEN"
  echo ""
  echo "  Or edit k8s-poc/secret.yaml and run:"
  echo "    kubectl apply -f k8s-poc/secret.yaml"
  echo ""
  exit 1
fi
echo "✓ Secret 'copilot-auth' exists"
echo ""

# ── Step 3: Clean up any previous runs ──
echo "▶ Cleaning up previous jobs..."
kubectl delete jobs -l app=copilot-poc --ignore-not-found
echo ""

# ── Step 4: Launch jobs ──
echo "▶ Launching $NUM_TASKS jobs..."
for i in $(seq 1 "$NUM_TASKS"); do
  TASK_ID="$i"
  sed "s/__TASK_ID__/$TASK_ID/g" "$SCRIPT_DIR/job-template.yaml" | kubectl apply -f -
done
echo ""

echo "✓ All $NUM_TASKS jobs submitted."
echo ""
echo "  Watch progress:"
echo "    kubectl get jobs -l app=copilot-poc -w"
echo ""
echo "  View logs for a specific task:"
echo "    kubectl logs job/copilot-hello-<N>"
echo ""
echo "  Wait for all to complete:"
echo "    kubectl wait --for=condition=complete --timeout=300s jobs -l app=copilot-poc"
echo ""

# ── Step 5: Optionally wait and collect results ──
if [[ "${WAIT:-}" == "1" ]]; then
  echo "▶ Waiting for all jobs to complete..."
  kubectl wait --for=condition=complete --timeout=300s jobs -l app=copilot-poc

  echo ""
  echo "=== Results ==="
  for i in $(seq 1 "$NUM_TASKS"); do
    echo "── Task $i ──"
    kubectl logs "job/copilot-hello-$i" 2>/dev/null | tail -3
    echo ""
  done
fi
