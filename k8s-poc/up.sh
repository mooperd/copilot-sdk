#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_PATH="${1:?Usage: up.sh /path/to/repo [num_tasks]}"
NUM_TASKS="${2:-3}"
KEY_DIR="$SCRIPT_DIR/git-plus-ssh/.ssh-keys"

echo "=== Copilot K8s POC — Full Setup ==="
echo "Repo:  $REPO_PATH"
echo "Tasks: $NUM_TASKS"
echo ""

# ── 1. SSH keypair ──
if [ -f "$KEY_DIR/id_ed25519" ]; then
  echo "✓ SSH keypair exists"
else
  echo "▶ Generating SSH keypair..."
  mkdir -p "$KEY_DIR"
  ssh-keygen -t ed25519 -f "$KEY_DIR/id_ed25519" -N "" -C "copilot-worker"
fi
PUB_KEY=$(cat "$KEY_DIR/id_ed25519.pub")
echo ""

# ── 2. Build images ──
echo "▶ Building git-ssh-server image..."
docker build \
  --build-arg "SSH_PUB_KEY=$PUB_KEY" \
  -t git-ssh-server:latest \
  "$SCRIPT_DIR/git-plus-ssh"
echo ""

echo "▶ Building agent image..."
echo "  Copying repo into build context..."
rm -rf "$SCRIPT_DIR/workspace"
GIT_LFS_SKIP_SMUDGE=1 git clone --depth 1 "file://$REPO_PATH" "$SCRIPT_DIR/workspace"
docker build -t copilot-poc-agent:latest "$SCRIPT_DIR"
rm -rf "$SCRIPT_DIR/workspace"
echo ""

# ── 3. K8s secrets ──
echo "▶ Creating K8s secret 'git-ssh-key'..."
kubectl delete secret git-ssh-key --ignore-not-found
kubectl create secret generic git-ssh-key \
  --from-file=id_ed25519="$KEY_DIR/id_ed25519"

echo "▶ Creating K8s secret 'copilot-auth' (via gh auth token)..."
kubectl delete secret copilot-auth --ignore-not-found
kubectl create secret generic copilot-auth \
  --from-literal=github-token="$(gh auth token)"
echo "✓ Secrets ready"
echo ""

# ── 4. Deploy git server (force restart to pick up new image) ──
echo "▶ Deploying git server..."
kubectl apply -f "$SCRIPT_DIR/git-plus-ssh/git-server.yaml"
kubectl rollout restart deployment/git-server
kubectl rollout status deployment/git-server --timeout=120s
echo ""

# ── 5. Push repo to git server ──
echo "▶ Pushing repo to git server..."
lsof -ti tcp:2222 | xargs kill 2>/dev/null || true
sleep 1

kubectl port-forward svc/git-server 2222:22 &
PF_PID=$!
sleep 2

export GIT_SSH_COMMAND="ssh -i $KEY_DIR/id_ed25519 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -p 2222"
export GIT_LFS_SKIP_PUSH=1

cd "$REPO_PATH"
LOCAL_BRANCH="$(git branch --show-current)"
git remote remove k8s-git 2>/dev/null || true
git remote add k8s-git "git@127.0.0.1:/home/git/repo.git"
git push k8s-git "$LOCAL_BRANCH:$LOCAL_BRANCH" --force

kill $PF_PID 2>/dev/null || true
wait $PF_PID 2>/dev/null || true
echo ""

# ── 6. Clean up previous jobs and launch new ones ──
echo "▶ Cleaning up previous jobs..."
kubectl delete jobs -l app=copilot-poc --ignore-not-found
echo ""

echo "▶ Launching $NUM_TASKS jobs..."
for i in $(seq 1 "$NUM_TASKS"); do
  sed -e "s/__TASK_ID__/$i/g" -e "s/__TASK_PROMPT__//g" "$SCRIPT_DIR/job-template.yaml" | kubectl apply -f -
done
echo ""

echo "=== Up! ==="
echo ""
echo "  Watch progress:"
echo "    kubectl get jobs -l app=copilot-poc -w"
echo ""
echo "  View logs:"
echo "    kubectl logs job/copilot-hello-1"
echo ""
echo "  Tear everything down:"
echo "    ./k8s-poc/down.sh"
echo ""
