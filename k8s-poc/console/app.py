#!/usr/bin/env python3
"""Copilot K8s POC — Web Console for dispatching tasks and viewing results."""

import json
import os
import random
import re
import signal
import subprocess
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import yaml

from flask import Flask, render_template, request, redirect, url_for, jsonify, Response, stream_with_context
from kubernetes import client as k8s_client, config as k8s_config

app = Flask(__name__)

# ── K8s Python client setup ──────────────────────────────────────────────
try:
    k8s_config.load_incluster_config()
except k8s_config.ConfigException:
    k8s_config.load_kube_config()
k8s_v1 = k8s_client.CoreV1Api()

SCRIPT_DIR = Path(__file__).resolve().parent.parent  # k8s-poc/
JOB_TEMPLATE = SCRIPT_DIR / "job-template.yaml"
SSH_KEY = SCRIPT_DIR / "git-plus-ssh" / ".ssh-keys" / "id_ed25519"
LOCAL_REPO = Path(os.environ.get("LOCAL_REPO", Path.home() / "Documents" / "GitHub" / "phr"))
ACTIONS_LIST = SCRIPT_DIR / "Actions_list.txt"
GIT_REPO_URL = "git@git-server.default.svc.cluster.local:/home/git/repo.git"


def kubectl(*args: str) -> str:
    result = subprocess.run(
        ["kubectl", *args],
        capture_output=True, text=True, timeout=30,
    )
    return result.stdout.strip()


def kubectl_json(*args: str):
    out = kubectl(*args, "-o", "json")
    if not out:
        return None
    return json.loads(out)


def get_jobs():
    data = kubectl_json("get", "jobs", "-l", "app=copilot-poc")
    if not data:
        return []
    jobs = []
    for item in data.get("items", []):
        meta = item["metadata"]
        status = item.get("status", {})
        conditions = status.get("conditions", [])

        state = "Running"
        for c in conditions:
            if c.get("type") == "Complete" and c.get("status") == "True":
                state = "Complete"
            elif c.get("type") == "Failed" and c.get("status") == "True":
                state = "Failed"

        if state == "Running" and status.get("active", 0) == 0 and status.get("succeeded", 0) == 0:
            state = "Pending"

        jobs.append({
            "name": meta["name"],
            "task_id": meta.get("labels", {}).get("task-id", "?"),
            "state": state,
            "created": meta.get("creationTimestamp", ""),
            "succeeded": status.get("succeeded", 0),
            "failed": status.get("failed", 0),
        })
    jobs.sort(key=lambda j: j["name"])
    return jobs


def get_job_logs(job_name: str) -> str:
    return kubectl("logs", f"job/{job_name}", "--tail=200")


def get_branches():
    """List branches on the git server by exec'ing into the pod."""
    pods = kubectl_json("get", "pods", "-l", "app=git-server", "--field-selector=status.phase=Running")
    if not pods or not pods.get("items"):
        return []
    pod_name = pods["items"][0]["metadata"]["name"]
    out = kubectl(
        "exec", pod_name, "--",
        "su", "-s", "/bin/sh", "git", "-c",
        "git -C /home/git/repo.git for-each-ref "
        "'--format=%(refname:short) %(objectname:short) %(creatordate:iso) %(subject)' "
        "refs/heads/",
    )
    branches = []
    for line in out.splitlines():
        parts = line.split(" ", 3)
        if len(parts) >= 3:
            branches.append({
                "name": parts[0],
                "commit": parts[1],
                "date": parts[2] if len(parts) > 2 else "",
                "subject": parts[3] if len(parts) > 3 else "",
            })
    return branches


# ── Proquint ID generation ───────────────────────────────────────────────

_CONSONANTS = "bdfghjklmnprstvz"
_VOWELS = "aiou"


def _encode_word(val: int) -> str:
    """Encode a 16-bit value as a 5-char proquint word."""
    c1 = _CONSONANTS[(val >> 12) & 0xF]
    v1 = _VOWELS[(val >> 10) & 0x3]
    c2 = _CONSONANTS[(val >> 6) & 0xF]
    v2 = _VOWELS[(val >> 4) & 0x3]
    c3 = _CONSONANTS[val & 0xF]
    return f"{c1}{v1}{c2}{v2}{c3}"


def proquint() -> str:
    """Generate a random 2-word proquint (32 bits)."""
    bits = random.getrandbits(32)
    hi = (bits >> 16) & 0xFFFF
    lo = bits & 0xFFFF
    return f"{_encode_word(hi)}-{_encode_word(lo)}"


# ── Git server operations (exec into pod) ────────────────────────────────

def _git_server_pod() -> str | None:
    """Find the running git-server pod name."""
    pods = kubectl_json("get", "pods", "-l", "app=git-server",
                        "--field-selector=status.phase=Running")
    if not pods or not pods.get("items"):
        return None
    return pods["items"][0]["metadata"]["name"]


def _git_server_exec(*args: str) -> str:
    """Run a command inside the git-server pod as the git user. Raises on failure."""
    pod = _git_server_pod()
    if not pod:
        raise RuntimeError("No running git-server pod found")
    result = subprocess.run(
        ["kubectl", "exec", pod, "--", "su", "-s", "/bin/sh", "git", "-c",
         " ".join(args)],
        capture_output=True, text=True, timeout=30,
    )
    if result.returncode != 0:
        raise RuntimeError(f"Git server command failed (rc={result.returncode}): {result.stderr.strip()}")
    return result.stdout.strip()


def _git_server_base_ref() -> str:
    """Get the HEAD commit SHA on the git server."""
    return _git_server_exec(
        "git", "-C", "/home/git/repo.git", "rev-parse", "HEAD",
    )


def create_task_branch(job_id: str, job_spec: dict, instructions: list[dict]):
    """Create task/{id} branch on the git server with job spec + instruction files.

    This exec's into the git-server pod, creates a branch, commits the job
    directory with the spec and per-worker instruction files, all via git
    plumbing commands (no working tree needed in a bare repo).

    Args:
        job_id: The proquint job ID.
        job_spec: The job spec dict to write as {id}-job.json.
        instructions: List of dicts, one per worker, written as instructions-w{n}.json.
    """
    pod = _git_server_pod()
    if not pod:
        raise RuntimeError("No running git-server pod found")

    repo = "/home/git/repo.git"
    base_ref = _git_server_exec("git", "-C", repo, "rev-parse", "HEAD")

    # Hash each file by piping raw content via stdin — no shell escaping needed.
    files = {f"{job_id}-job.json": json.dumps(job_spec, indent=2)}
    for i, instr in enumerate(instructions, 1):
        files[f"instructions-w{i}.yaml"] = yaml.dump(instr, default_flow_style=False, allow_unicode=True)

    blob_shas = {}
    for filename, content in files.items():
        result = subprocess.run(
            ["kubectl", "exec", "-i", pod, "--",
             "su", "-s", "/bin/sh", "git", "-c",
             f"git -C {repo} hash-object -w --stdin"],
            input=content, capture_output=True, text=True, timeout=30,
        )
        if result.returncode != 0:
            raise RuntimeError(f"hash-object failed for {filename}: {result.stderr.strip()}")
        blob_shas[filename] = result.stdout.strip()

    # Build tree + commit using only the blob SHAs — no content in the script.
    inner_entries = " && ".join(
        f'printf "100644 blob %s\\t{fn}\\n" {sha}'
        for fn, sha in blob_shas.items()
    )

    script = (
        f"set -e\n"
        f"cd {repo}\n"
        f"INNER_TREE=$( ({inner_entries}) | git mktree )\n"
        f"EXISTING_CJ=$(git ls-tree {base_ref} .copilot-jobs 2>/dev/null | awk '{{print $3}}') || true\n"
        f'if [ -n "$EXISTING_CJ" ]; then\n'
        f'  CJ_TREE_HASH=$( (git ls-tree "$EXISTING_CJ" | grep -v "\\t{job_id}$";'
        f'  printf "040000 tree %s\\t{job_id}\\n" "$INNER_TREE") | git mktree )\n'
        f'else\n'
        f'  CJ_TREE_HASH=$(printf "040000 tree %s\\t{job_id}\\n" "$INNER_TREE" | git mktree)\n'
        f'fi\n'
        f'ROOT_TREE=$( (git ls-tree {base_ref} | grep -v "\\t.copilot-jobs$";'
        f' printf "040000 tree %s\\t.copilot-jobs\\n" "$CJ_TREE_HASH") | git mktree )\n'
        f'COMMIT=$(echo "{job_id}: initial job spec" | git commit-tree $ROOT_TREE -p {base_ref})\n'
        f'git update-ref refs/heads/task/{job_id} $COMMIT\n'
    )

    result = subprocess.run(
        ["kubectl", "exec", pod, "--", "su", "-s", "/bin/bash", "git", "-c", script],
        capture_output=True, text=True, timeout=30,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"create_task_branch failed for {job_id} (rc={result.returncode}):\n"
            f"stdout: {result.stdout.strip()}\n"
            f"stderr: {result.stderr.strip()}"
        )


def dispatch_task(job_id: str, worker_id: str):
    """Create a K8s Job from the template."""
    template = JOB_TEMPLATE.read_text()
    manifest = template.replace("__TASK_ID__", job_id).replace("__WORKER_ID__", worker_id)
    subprocess.run(
        ["kubectl", "apply", "-f", "-"],
        input=manifest, text=True, timeout=15,
    )


@app.route("/")
def index():
    jobs = get_jobs()
    branches = get_branches()
    return render_template("index.html", jobs=jobs, branches=branches)


@app.route("/dispatch", methods=["POST"])
def dispatch():
    prompt = request.form.get("prompt", "").strip()
    num_workers = int(request.form.get("num_tasks", "1"))

    # Clean up old jobs first if requested
    if request.form.get("cleanup"):
        kubectl("delete", "jobs", "-l", "app=copilot-poc", "--ignore-not-found")

    job_id = proquint()
    base_ref = _git_server_base_ref()

    job_spec = {
        "job_id": job_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "task_name": prompt[:80] if prompt else "ad-hoc task",
        "base_ref": base_ref,
        "worker_count": num_workers,
    }

    instructions = []
    for i in range(1, num_workers + 1):
        instructions.append({
            "job_id": job_id,
            "worker_id": f"w{i}",
            "prompt": prompt,
        })

    create_task_branch(job_id, job_spec, instructions)

    for i in range(1, num_workers + 1):
        dispatch_task(job_id, f"w{i}")

    return redirect(url_for("index"))


@app.route("/dispatch-template", methods=["POST"])
def dispatch_template():
    template = request.form.get("template", "").strip()
    work_list_raw = request.form.get("work_list", "").strip()
    placeholder = request.form.get("placeholder", "item").strip() or "item"

    items = [line.strip() for line in work_list_raw.splitlines() if line.strip()]
    if not items or not template:
        return redirect(url_for("index"))

    if request.form.get("cleanup"):
        kubectl("delete", "jobs", "-l", "app=copilot-poc", "--ignore-not-found")

    job_id = proquint()
    base_ref = _git_server_base_ref()

    job_spec = {
        "job_id": job_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "task_name": template[:80],
        "base_ref": base_ref,
        "worker_count": len(items),
    }

    instructions = []
    for i, item in enumerate(items, 1):
        prompt = template.replace(f"{{{placeholder}}}", item)
        instructions.append({
            "job_id": job_id,
            "worker_id": f"w{i}",
            "prompt": prompt,
        })

    create_task_branch(job_id, job_spec, instructions)

    for i in range(1, len(items) + 1):
        dispatch_task(job_id, f"w{i}")

    return redirect(url_for("index"))


@app.route("/api/preset/migration")
def preset_migration():
    """Return the migration template and work list for pre-filling the template tab."""
    # Read the prompt template from the migrate-task-builder TEMPLATE
    from importlib.util import spec_from_file_location, module_from_spec
    builder_path = SCRIPT_DIR / "migrate-task-builder.py"
    spec = spec_from_file_location("migrate_task_builder", builder_path)
    mod = module_from_spec(spec)
    spec.loader.exec_module(mod)
    # The raw TEMPLATE has {action_name} as placeholder and {{ / }} for literal braces.
    # Convert doubled braces to single (since we use str.replace, not str.format).
    template_text = mod.TEMPLATE.replace("{{", "{").replace("}}", "}")

    # Read work list
    work_list = ""
    if ACTIONS_LIST.exists():
        work_list = ACTIONS_LIST.read_text()

    return jsonify({
        "template": template_text.strip(),
        "placeholder": "action_name",
        "work_list": work_list.strip(),
    })


@app.route("/jobs/<job_name>/logs")
def job_logs(job_name: str):
    logs = get_job_logs(job_name)
    return render_template("logs.html", job_name=job_name, logs=logs)


@app.route("/jobs/<job_name>/delete", methods=["POST"])
def delete_job(job_name: str):
    kubectl("delete", "job", job_name, "--ignore-not-found")
    return redirect(url_for("index"))


@app.route("/jobs/delete-all", methods=["POST"])
def delete_all_jobs():
    kubectl("delete", "jobs", "-l", "app=copilot-poc", "--ignore-not-found")
    return redirect(url_for("index"))


@app.route("/api/jobs")
def api_jobs():
    return jsonify(get_jobs())


@app.route("/api/branches")
def api_branches():
    return jsonify(get_branches())


@app.route("/api/branches/delete", methods=["POST"])
def delete_branches_api():
    """Delete branches from the git server."""
    data = request.get_json()
    if not data:
        return jsonify({"ok": False, "error": "Invalid request"}), 400
    branches = data.get("branches", [])
    if not branches:
        return jsonify({"ok": False, "error": "No branches specified"}), 400

    pod = _git_server_pod()
    if not pod:
        return jsonify({"ok": False, "error": "No git server pod found"}), 500

    deleted = []
    errors = []
    for branch in branches:
        if not re.match(r'^[\w./-]+$', branch):
            errors.append(f"Invalid branch name: {branch}")
            continue
        if branch in ('main', 'master', 'develop'):
            errors.append(f"Cannot delete protected branch: {branch}")
            continue
        try:
            _git_server_exec(
                "git", "-C", "/home/git/repo.git", "branch", "-D", branch
            )
            deleted.append(branch)
        except RuntimeError as e:
            errors.append(f"{branch}: {e}")

    return jsonify({"ok": True, "deleted": deleted, "errors": errors})


# ── SSE log streaming ────────────────────────────────────────────────────

def _find_pod_for_job(job_name: str):
    """Find a pod belonging to the given job."""
    pods = k8s_v1.list_namespaced_pod(
        namespace="default",
        label_selector=f"job-name={job_name}",
    )
    if pods.items:
        return pods.items[0].metadata.name
    return None


@app.route("/api/jobs/<job_name>/logs/stream")
def stream_job_logs(job_name: str):
    """SSE endpoint that streams logs from a job's pod."""
    if not re.match(r'^[\w.-]+$', job_name):
        return "Invalid job name", 400

    pod_name = _find_pod_for_job(job_name)
    if not pod_name:
        return "Pod not found", 404

    def generate():
        try:
            stream = k8s_v1.read_namespaced_pod_log(
                name=pod_name,
                namespace="default",
                follow=True,
                tail_lines=200,
                _preload_content=False,
            )
            for line in stream:
                text = line.decode("utf-8", errors="replace").rstrip("\n")
                yield f"data: {text}\n\n"
        except Exception as e:
            yield f"data: [error: {e}]\n\n"
        finally:
            yield "event: done\ndata: stream-ended\n\n"

    return Response(
        stream_with_context(generate()),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


# ── Dedicated jobs page ──────────────────────────────────────────────────

@app.route("/jobs")
def jobs_page():
    jobs = get_jobs()
    return render_template("jobs.html", jobs=jobs)


# ── Git operations on local repo ──────────────────────────────────────────

GIT_SSH_CMD = f"ssh -i {SSH_KEY} -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -p 2222"
_port_forward_proc = None


def _ensure_port_forward():
    """Start kubectl port-forward if not already running."""
    global _port_forward_proc
    if _port_forward_proc and _port_forward_proc.poll() is None:
        return
    # Kill any stale port-forward on 2222
    subprocess.run("lsof -ti tcp:2222 | xargs kill 2>/dev/null || true",
                   shell=True, timeout=5)
    _port_forward_proc = subprocess.Popen(
        ["kubectl", "port-forward", "svc/git-server", "2222:22"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    time.sleep(2)  # wait for port-forward to establish


def _stop_port_forward():
    global _port_forward_proc
    if _port_forward_proc and _port_forward_proc.poll() is None:
        _port_forward_proc.terminate()
        _port_forward_proc.wait(timeout=5)
    _port_forward_proc = None


def git_local(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    """Run a git command in the local repo with SSH credentials."""
    env = {**os.environ, "GIT_SSH_COMMAND": GIT_SSH_CMD}
    return subprocess.run(
        ["git", *args],
        cwd=LOCAL_REPO, capture_output=True, text=True,
        timeout=60, env=env,
    )


def _ensure_remote():
    """Make sure k8s-git remote exists in the local repo."""
    r = git_local("remote", "get-url", "k8s-git")
    if r.returncode != 0:
        git_local("remote", "add", "k8s-git", "git@127.0.0.1:/home/git/repo.git")


def get_local_branches():
    """List k8s-git remote branches in the local repo."""
    r = git_local("branch", "-r", "--list", "k8s-git/*")
    if r.returncode != 0:
        return []
    branches = []
    for line in r.stdout.strip().splitlines():
        name = line.strip()
        if " -> " in name:
            continue
        branches.append(name)
    return branches


def _server_base_branch():
    """Detect the base branch name on k8s-git."""
    for candidate in ("k8s-git/develop", "k8s-git/main", "k8s-git/master"):
        r = git_local("rev-parse", "--verify", candidate)
        if r.returncode == 0:
            return candidate
    return "k8s-git/develop"


@app.route("/git/fetch", methods=["POST"])
def git_fetch():
    _ensure_port_forward()
    _ensure_remote()
    r = git_local("fetch", "k8s-git")
    if r.returncode != 0:
        return jsonify({"ok": False, "error": r.stderr}), 500
    branches = get_local_branches()
    return jsonify({"ok": True, "branches": branches})


@app.route("/git/diff/<path:branch>")
def git_diff(branch: str):
    """Show diff of a remote branch against main."""
    # Sanitize branch name
    if not re.match(r'^[\w./-]+$', branch):
        return "Invalid branch name", 400
    # Auto-fetch so the refs exist locally
    _ensure_port_forward()
    _ensure_remote()
    git_local("fetch", "k8s-git")
    base = _server_base_branch()
    r = git_local("log", "--oneline", "-20", f"k8s-git/{branch}")
    log_output = r.stdout if r.returncode == 0 else r.stderr
    r = git_local("diff", "--stat", f"{base}...k8s-git/{branch}")
    stat_output = r.stdout if r.returncode == 0 else r.stderr
    r = git_local("diff", f"{base}...k8s-git/{branch}")
    diff_output = r.stdout if r.returncode == 0 else r.stderr
    return render_template("diff.html", branch=branch,
                           log=log_output, stat=stat_output, diff=diff_output)


@app.route("/git/merge", methods=["POST"])
def git_merge():
    """Merge selected task branches into a new combined branch."""
    branches = request.form.getlist("branches")
    if not branches:
        return redirect(url_for("index"))

    # Sanitize
    for b in branches:
        if not re.match(r'^[\w./-]+$', b):
            return jsonify({"ok": False, "error": f"Invalid branch: {b}"}), 400

    target = request.form.get("target_branch", "").strip()
    if not target:
        target = f"copilot/merged-{uuid.uuid4().hex[:6]}"
    if not re.match(r'^[\w./-]+$', target):
        return jsonify({"ok": False, "error": "Invalid target branch name"}), 400

    # Find the base — use the server's main/master branch
    _ensure_port_forward()
    _ensure_remote()
    git_local("fetch", "k8s-git")
    base = _server_base_branch()

    steps = []

    # Create the merge branch from the base
    r = git_local("checkout", "-b", target, base)
    if r.returncode != 0:
        # Branch might already exist — try switching
        r = git_local("checkout", target)
        if r.returncode != 0:
            return render_template("merge_result.html", target=target,
                                   success=False, steps=[],
                                   error=f"Cannot checkout: {r.stderr}")
    steps.append(f"Created branch {target} from {base}")

    # Try octopus merge first
    remote_refs = [f"k8s-git/{b}" for b in branches]
    r = git_local("merge", "--no-edit", "-m",
                  f"Merge {len(branches)} task branches", *remote_refs)

    if r.returncode == 0:
        steps.append(f"Octopus merge of {len(branches)} branches succeeded")
        # Go back to previous branch
        git_local("checkout", "-")
        return render_template("merge_result.html", target=target,
                               success=True, steps=steps, error=None,
                               merge_output=r.stdout)
    else:
        # Octopus failed — abort and try sequential
        git_local("merge", "--abort")
        steps.append("Octopus merge failed, falling back to sequential")

        conflicts = []
        for ref in remote_refs:
            r = git_local("merge", "--no-edit", ref)
            if r.returncode == 0:
                steps.append(f"Merged {ref}")
            else:
                git_local("merge", "--abort")
                conflicts.append(ref)
                steps.append(f"CONFLICT: {ref} — skipped")

        git_local("checkout", "-")
        return render_template("merge_result.html", target=target,
                               success=len(conflicts) == 0,
                               steps=steps, conflicts=conflicts,
                               error=None, merge_output="")


if __name__ == "__main__":
    app.run(debug=True, port=5050)
