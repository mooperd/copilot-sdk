#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_PATH="${1:?Usage: setup.sh /path/to/phr}"
KEY_DIR="$SCRIPT_DIR/.ssh-keys"

echo "=== Git+SSH Server Setup ==="
echo "Repo: $REPO_PATH"
echo ""

# ── Step 1: Generate SSH keypair ──
if [ -f "$KEY_DIR/id_ed25519" ]; then
  echo "✓ SSH keypair already exists at $KEY_DIR"
else
  echo "▶ Generating SSH keypair..."
  mkdir -p "$KEY_DIR"
  ssh-keygen -t ed25519 -f "$KEY_DIR/id_ed25519" -N "" -C "copilot-worker"
fi
PUB_KEY=$(cat "$KEY_DIR/id_ed25519.pub")
echo ""

# ── Step 2: Build git server image ──
echo "▶ Building git-ssh-server image..."
docker build \
  --build-arg "SSH_PUB_KEY=$PUB_KEY" \
  -t git-ssh-server:latest \
  "$SCRIPT_DIR"
echo ""

# ── Step 3: Create K8s secret with private key ──
echo "▶ Creating K8s secret 'git-ssh-key'..."
kubectl delete secret git-ssh-key --ignore-not-found
kubectl create secret generic git-ssh-key \
  --from-file=id_ed25519="$KEY_DIR/id_ed25519"
echo ""

# ── Step 4: Deploy git server ──
echo "▶ Deploying git server..."
kubectl apply -f "$SCRIPT_DIR/git-server.yaml"
echo ""

echo "▶ Waiting for git server pod to be ready..."
kubectl rollout status deployment/git-server --timeout=120s
echo ""

# ── Step 5: Push repo to git server ──
echo "▶ Pushing repo to git server..."

# Kill any leftover port-forward on 2222
lsof -ti tcp:2222 | xargs kill 2>/dev/null || true
sleep 1

# Port-forward SSH in background
kubectl port-forward svc/git-server 2222:22 &
PF_PID=$!
sleep 2

# Configure SSH to use our key and skip host checking
export GIT_SSH_COMMAND="ssh -i $KEY_DIR/id_ed25519 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -p 2222"

# Push from the local repo
cd "$REPO_PATH"
git remote remove k8s-git 2>/dev/null || true
git remote add k8s-git "git@127.0.0.1:/home/git/repo.git"
git config -f .lfsconfig lfs.url "ssh://git@127.0.0.1:2222/home/git/repo.git"
git -c lfs.locksverify=false push k8s-git "$(git branch --show-current):main" --force

# Clean up port-forward
kill $PF_PID 2>/dev/null || true
wait $PF_PID 2>/dev/null || true

echo ""
echo "=== Done ==="
echo ""
echo "Git server is running. Workers clone from:"
echo "  git@git-server.default.svc.cluster.local:/home/git/repo.git"
echo ""
echo "To push more changes later:"
echo "  kubectl port-forward svc/git-server 2222:22 &"
echo "  GIT_SSH_COMMAND=\"ssh -i $KEY_DIR/id_ed25519 -o StrictHostKeyChecking=no -p 2222\" \\"
echo "    git push k8s-git main"
echo ""
