#!/usr/bin/env python3
"""Copilot K8s POC — Web Console for dispatching tasks and viewing results."""

import json
import os
import subprocess
import uuid
from pathlib import Path

from flask import Flask, render_template, request, redirect, url_for, jsonify

app = Flask(__name__)

SCRIPT_DIR = Path(__file__).resolve().parent.parent  # k8s-poc/
JOB_TEMPLATE = SCRIPT_DIR / "job-template.yaml"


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


if __name__ == "__main__":
    app.run(debug=True, port=5050)
