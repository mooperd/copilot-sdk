# K8s POC — Parallel Copilot Agents

Launches parallel Kubernetes Jobs that each clone a repo from an in-cluster Git server, run a Copilot SDK session to analyze the codebase, then commit and push results back on a per-task branch. Uses OrbStack's built-in K8s cluster.

## Architecture

```
Your machine                        K8s cluster (OrbStack)
┌──────────┐  setup.sh pushes repo  ┌──────────────────┐
│ Local     │ ────────────────────▶  │  git-ssh-server   │
│ Git repo  │  (SSH port-forward)   │  (bare repo)      │
└──────────┘                        └────────┬─────────┘
                                             │ clone / push (SSH)
                                    ┌────────┴─────────┐
                                    │  Job: task/1      │
                                    │  Job: task/2      │
                                    │  Job: task/N      │
                                    │  (agent.mjs)      │
                                    └──────────────────┘
```

Each agent pod:
1. Clones the repo from `git-server` via SSH
2. Creates a branch `task/{N}`
3. Starts a Copilot SDK session, sends a prompt with the file tree
4. Writes the response to `.copilot-output/task-{N}.md`
5. Commits and pushes the branch back to git-server

## Prerequisites

- [OrbStack](https://orbstack.dev/) installed and running (provides Docker + Kubernetes)
- A `GITHUB_TOKEN` with Copilot access
- `kubectl` (bundled with OrbStack)

Verify OrbStack's K8s is active:

```bash
kubectl config current-context   # should show "orbstack"
kubectl get nodes                # should list one node
```

## Quick Start

### 1. Set up the in-cluster Git server

Push a local repo to the Git SSH server running in the cluster:

```bash
./k8s-poc/git-plus-ssh/setup.sh /path/to/your/repo
```

This will:
- Generate an SSH keypair (in `git-plus-ssh/.ssh-keys/`, gitignored)
- Build and deploy the `git-ssh-server` container
- Create a K8s secret `git-ssh-key` with the private key
- Push the repo to the server

### 2. Create the auth secret

```bash
kubectl create secret generic copilot-auth \
  --from-literal=github-token=$GITHUB_TOKEN
```

### 3. Run the deploy script

From the repo root:

```bash
./k8s-poc/deploy.sh 3
```

This will:
- Build the agent container image (`copilot-poc-agent`)
- Clean up any previous jobs
- Launch 3 K8s Jobs (tasks 1–3), each running `agent.mjs`

Change `3` to any number (default is 10).

### 4. Watch progress

```bash
kubectl get jobs -l app=copilot-poc -w
```

### 5. View logs for a specific task

```bash
kubectl logs job/copilot-hello-1
kubectl logs job/copilot-hello-2
kubectl logs job/copilot-hello-3
```

### 6. Wait and collect all results at once

```bash
WAIT=1 ./k8s-poc/deploy.sh 3
```

### 7. Pull results from the Git server

Each agent pushes its results to a `task/*` branch on the in-cluster Git server. To pull those branches back into your local repo you need to:

1. **Port-forward** the git server's SSH port to your machine
2. **Authenticate** using the SSH key that `setup.sh` generated (in `git-plus-ssh/.ssh-keys/`)
3. **Fetch** the remote branches

#### One-off fetch

```bash
# Start the port-forward (runs in background)
kubectl port-forward svc/git-server 2222:22 &

# Fetch all task branches — note the SSH key and port override
GIT_SSH_COMMAND="ssh -i k8s-poc/git-plus-ssh/.ssh-keys/id_ed25519 \
  -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -p 2222" \
  git fetch k8s-git

# List the fetched branches
git branch -r | grep k8s-git/task

# View a specific task's changes
git log --oneline k8s-git/task/1
git diff main..k8s-git/task/1

# Merge or cherry-pick a task branch
git merge k8s-git/task/1

# Clean up the port-forward when done
kill %1
```

> **Why `GIT_SSH_COMMAND`?** The `k8s-git` remote (added by `setup.sh`) points at `git@127.0.0.1` on the default SSH port. We need to override the port to 2222 (our port-forward) and supply the generated identity file. Without it, SSH falls back to password auth and fails.

#### Persistent setup (optional)

To avoid passing `GIT_SSH_COMMAND` every time, add an SSH config entry and update the remote URL:

```bash
# Add to ~/.ssh/config
cat >> ~/.ssh/config << 'EOF'

Host k8s-git
  HostName 127.0.0.1
  Port 2222
  User git
  IdentityFile /path/to/k8s-poc/git-plus-ssh/.ssh-keys/id_ed25519
  StrictHostKeyChecking no
  UserKnownHostsFile /dev/null
EOF

# Update the remote to use the SSH alias
git remote set-url k8s-git "git@k8s-git:/home/git/repo.git"
```

Then fetching is just:

```bash
kubectl port-forward svc/git-server 2222:22 &
git fetch k8s-git
```

> **Note:** The port-forward must be running whenever you fetch or push. If you see `Connection refused`, start it again with `kubectl port-forward svc/git-server 2222:22 &`.

## Customizing the prompt

Set `TASK_PROMPT` in `job-template.yaml` or pass it as an env var to override the default codebase-summary prompt.

## Cleanup

```bash
kubectl delete jobs -l app=copilot-poc
kubectl delete deployment git-server
kubectl delete svc git-server
kubectl delete secret copilot-auth git-ssh-key
```

## File overview

| File | Purpose |
|------|---------|
| `agent.mjs` | Agent entry point — clones repo, runs Copilot session, commits & pushes |
| `Dockerfile` | Agent image (Node 22 + git + SSH client) |
| `deploy.sh` | Builds agent image, launches K8s Jobs |
| `job-template.yaml` | K8s Job spec template (one per task) |
| `git-plus-ssh/setup.sh` | Sets up the in-cluster Git SSH server and pushes a repo |
| `git-plus-ssh/Dockerfile` | Git SSH server image (Debian + sshd + git-lfs) |
| `git-plus-ssh/git-server.yaml` | K8s Deployment + Service for the git server |
