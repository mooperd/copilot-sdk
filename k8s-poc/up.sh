#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_PATH="${1:?Usage: up.sh /path/to/repo [branch] [num_tasks]}"
BASE_BRANCH="${2:-}"
NUM_TASKS="${3:-3}"
KEY_DIR="$SCRIPT_DIR/git-plus-ssh/.ssh-keys"

# Auto-detect base branch if not specified
if [ -z "$BASE_BRANCH" ]; then
  # Try develop, then main, then master
  for candidate in develop main master; do
    if git -C "$REPO_PATH" rev-parse --verify "refs/heads/$candidate" &>/dev/null; then
      BASE_BRANCH="$candidate"
      break
    fi
  done
  if [ -z "$BASE_BRANCH" ]; then
    echo "ERROR: Could not detect base branch (tried develop, main, master)."
    echo "Usage: up.sh /path/to/repo [branch] [num_tasks]"
    exit 1
  fi
fi

echo "=== Copilot K8s POC — Full Setup ==="
echo "Repo:   $REPO_PATH"
echo "Branch: $BASE_BRANCH"
echo "Tasks:  $NUM_TASKS"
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
GIT_LFS_SKIP_SMUDGE=1 git clone --depth 1 --branch "$BASE_BRANCH" "file://$REPO_PATH" "$SCRIPT_DIR/workspace"
LOCAL_BRANCH="$BASE_BRANCH"
LOCAL_COMMIT="$(cd "$SCRIPT_DIR/workspace" && git rev-parse HEAD)"
docker build -t copilot-poc-agent:latest "$SCRIPT_DIR"
# Keep workspace around for step 5 (git-server copy)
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

# ── 5. Copy shallow clone to git server via tar + kubectl cp ──
echo "▶ Copying repo to git server..."
kubectl wait --for=condition=ready pod -l app=git-server --timeout=60s

# Tar the shallow .git directory and pipe it into the pod's bare repo
tar -C "$SCRIPT_DIR/workspace/.git" -cf - . | kubectl exec -i deployment/git-server -- bash -c '
  rm -rf /home/git/repo.git/* &&
  tar -C /home/git/repo.git -xf - 2>/dev/null &&
  chown -R git:git /home/git/repo.git
'
kubectl exec deployment/git-server -- git config --global --add safe.directory /home/git/repo.git
kubectl exec deployment/git-server -- git -C /home/git/repo.git symbolic-ref HEAD "refs/heads/$LOCAL_BRANCH"
rm -rf "$SCRIPT_DIR/workspace"
echo "  ✓ Repo copied"

# Verify: confirm HEAD matches local
COMMIT=$(kubectl exec deployment/git-server -- git -C /home/git/repo.git rev-parse "refs/heads/$LOCAL_BRANCH" 2>/dev/null)
if [ "$COMMIT" = "$LOCAL_COMMIT" ]; then
  echo "  ✓ Verified: remote HEAD matches local ($COMMIT)"
else
  echo "  ✗ MISMATCH: local=$LOCAL_COMMIT remote=$COMMIT"
  exit 1
fi
echo ""

# ── 6. Clean up previous jobs and launch new ones ──
echo "▶ Cleaning up previous jobs..."
kubectl delete jobs -l app=copilot-poc --ignore-not-found
echo ""

echo "▶ Launching $NUM_TASKS jobs..."

# ── Proquint generator (bash) ──
CONSONANTS="bdfghjklmnprstvz"
VOWELS="aiou"

proquint_word() {
  local val=$1
  local c1=${CONSONANTS:$(( (val >> 12) & 0xF )):1}
  local v1=${VOWELS:$(( (val >> 10) & 0x3 )):1}
  local c2=${CONSONANTS:$(( (val >> 6) & 0xF )):1}
  local v2=${VOWELS:$(( (val >> 4) & 0x3 )):1}
  local c3=${CONSONANTS:$(( val & 0xF )):1}
  printf '%s' "${c1}${v1}${c2}${v2}${c3}"
}

gen_proquint() {
  local bits=$(( RANDOM * 65536 + RANDOM ))
  local hi=$(( (bits >> 16) & 0xFFFF ))
  local lo=$(( bits & 0xFFFF ))
  printf '%s-%s' "$(proquint_word $hi)" "$(proquint_word $lo)"
}

GIT_SERVER_POD=$(kubectl get pods -l app=git-server --field-selector=status.phase=Running -o jsonpath='{.items[0].metadata.name}')

for i in $(seq 1 "$NUM_TASKS"); do
  JOB_ID=$(gen_proquint)
  WORKER_ID="w1"
  BASE_REF=$(kubectl exec "$GIT_SERVER_POD" -- su -s /bin/sh git -c "git -C /home/git/repo.git rev-parse HEAD")
  CREATED_AT=$(date -u +"%Y-%m-%dT%H:%M:%SZ")

  echo "  Job $i: $JOB_ID"

  # Build job spec and instructions JSON
  JOB_SPEC=$(cat <<EOF
{
  "job_id": "${JOB_ID}",
  "created_at": "${CREATED_AT}",
  "task_name": "ad-hoc task",
  "base_ref": "${BASE_REF}",
  "worker_count": 1
}
EOF
  )
  INSTRUCTIONS=$(cat <<EOF
job_id: "${JOB_ID}"
worker_id: "${WORKER_ID}"
prompt: |
  You have access to a codebase. Please provide a concise summary of this
  codebase: what it does, the main technologies used, and how it is structured.
EOF
  )

  # Commit job spec + instructions to a new task branch on the git server
  JOB_DIR=".copilot-jobs/${JOB_ID}"
  kubectl exec -i "$GIT_SERVER_POD" -- su -s /bin/bash git -c "
    set -e
    cd /home/git/repo.git
    BASE_TREE=\$(git rev-parse ${BASE_REF}^{tree})

    BLOB_SPEC=\$(printf '%s' '$(echo "$JOB_SPEC" | sed "s/'/'\\\\''/g")' | git hash-object -w --stdin)
    BLOB_INSTR=\$(printf '%s' '$(echo "$INSTRUCTIONS" | sed "s/'/'\\\\''/g")' | git hash-object -w --stdin)

    INNER_TREE=\$(printf '100644 blob %s\t${JOB_ID}-job.json\n100644 blob %s\tinstructions-${WORKER_ID}.yaml\n' \"\$BLOB_SPEC\" \"\$BLOB_INSTR\" | git mktree)

    EXISTING_CJ=\$(git ls-tree ${BASE_REF} .copilot-jobs 2>/dev/null | awk '{print \$3}') || true
    if [ -n \"\$EXISTING_CJ\" ]; then
      CJ_TREE_HASH=\$( ( git ls-tree \"\$EXISTING_CJ\" | grep -v '\t${JOB_ID}\$'; printf '040000 tree %s\t${JOB_ID}\n' \"\$INNER_TREE\" ) | git mktree )
    else
      CJ_TREE_HASH=\$(printf '040000 tree %s\t${JOB_ID}\n' \"\$INNER_TREE\" | git mktree)
    fi

    ROOT_TREE=\$( ( git ls-tree ${BASE_REF} | grep -v '\t.copilot-jobs\$'; printf '040000 tree %s\t.copilot-jobs\n' \"\$CJ_TREE_HASH\" ) | git mktree )

    COMMIT=\$(printf '${JOB_ID}: initial job spec' | git commit-tree \$ROOT_TREE -p ${BASE_REF})
    git update-ref refs/heads/task/${JOB_ID} \$COMMIT
  "

  echo "  ✓ Created task branch task/${JOB_ID}"

  sed -e "s/__TASK_ID__/${JOB_ID}/g" -e "s/__WORKER_ID__/${WORKER_ID}/g" "$SCRIPT_DIR/job-template.yaml" | kubectl apply -f -
done
echo ""

echo "=== Up! ==="
echo ""
echo "  Watch progress:"
echo "    kubectl get jobs -l app=copilot-poc -w"
echo ""
echo "  View logs:"
echo "    kubectl logs job/copilot-<job-id>--w1"
echo ""
echo "  Tear everything down:"
echo "    ./k8s-poc/down.sh"
echo ""
