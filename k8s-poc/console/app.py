#!/usr/bin/env python3
"""Copilot K8s POC — Web Console for dispatching tasks and viewing results."""

import json
import os
import re
import signal
import subprocess
import uuid
from pathlib import Path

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


def dispatch_task(task_id: str, prompt: str):
    """Create a K8s Job from the template."""
    template = JOB_TEMPLATE.read_text()
    manifest = template.replace("__TASK_ID__", task_id)
    # Escape prompt for YAML (replace newlines, escape quotes)
    safe_prompt = prompt.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    manifest = manifest.replace("__TASK_PROMPT__", safe_prompt)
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
    num_tasks = int(request.form.get("num_tasks", "1"))

    # Clean up old jobs first if requested
    if request.form.get("cleanup"):
        kubectl("delete", "jobs", "-l", "app=copilot-poc", "--ignore-not-found")

    for i in range(1, num_tasks + 1):
        task_id = f"{uuid.uuid4().hex[:6]}-{i}"
        dispatch_task(task_id, prompt)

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

    batch_prefix = uuid.uuid4().hex[:6]
    for i, item in enumerate(items, 1):
        # Sanitize item for use in K8s job name (lowercase alphanum + dash)
        safe_name = re.sub(r'[^a-z0-9]+', '-', item.lower()).strip('-')[:40]
        task_id = f"{batch_prefix}-{safe_name}"
        prompt = template.replace(f"{{{placeholder}}}", item)
        dispatch_task(task_id, prompt)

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
    import time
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
