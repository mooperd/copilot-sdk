# K8s POC — Hello World

Launches parallel Kubernetes Jobs that each create a Copilot SDK session and get a simple greeting back. Uses OrbStack's built-in K8s cluster.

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

### 1. Create the auth secret

```bash
kubectl create secret generic copilot-auth \
  --from-literal=github-token=$GITHUB_TOKEN
```

### 2. Run the deploy script

From the repo root:

```bash
./k8s-poc/deploy.sh 3
```

This will:
- Build the container image (`copilot-poc-agent`)
- Clean up any previous jobs
- Launch 3 K8s Jobs (tasks 1–3), each running `agent.mjs` with a unique `TASK_ID`

Change `3` to any number (default is 10).

### 3. Watch progress

```bash
kubectl get jobs -l app=copilot-poc -w
```

### 4. View logs for a specific task

```bash
kubectl logs job/copilot-hello-1
kubectl logs job/copilot-hello-2
kubectl logs job/copilot-hello-3
```

### 5. Wait and collect all results at once

```bash
WAIT=1 ./k8s-poc/deploy.sh 3
```

This runs the deploy and then waits for all jobs to complete, printing the last 3 lines of each job's logs.

## Cleanup

```bash
kubectl delete jobs -l app=copilot-poc
kubectl delete secret copilot-auth
```

## What each job does

1. Starts a `CopilotClient` session via the SDK
2. Sends a prompt: *"You are task N. Write exactly one sentence that says hello and includes the number N."*
3. Logs the response
4. Exits

Each job runs in its own container with 250m–500m CPU and 256–512Mi memory.
