import { CopilotClient, approveAll } from "@github/copilot-sdk";
import { readFileSync, writeFileSync, existsSync, mkdirSync } from "node:fs";
import { join } from "node:path";
import { execSync } from "node:child_process";
import yaml from "js-yaml";

const taskId = process.env.TASK_ID || "0";
const workerId = process.env.WORKER_ID || "w1";
const gitRepoUrl = process.env.GIT_REPO_URL || "git@git-server.default.svc.cluster.local:/home/git/repo.git";
const workspaceDir = "/workspace";
const taskBranch = `task/${taskId}`;
const workerBranch = `task/${taskId}--${workerId}`;
const jobDir = join(workspaceDir, ".copilot-jobs", taskId);
const outputPath = join(jobDir, `${taskId}--${workerId}-output.md`);

function log(msg) {
  console.log(`[${taskId}--${workerId}] ${msg}`);
}

function run(cmd, opts = {}) {
  log(`$ ${cmd}`);
  return execSync(cmd, { stdio: "inherit", ...opts });
}

function runCapture(cmd, opts = {}) {
  return execSync(cmd, { encoding: "utf-8", ...opts }).trim();
}

async function main() {
  log("Starting agent...");

  // ── Git setup ──────────────────────────────────────────────────────
  run(`git config --local core.hooksPath /dev/null`, { cwd: workspaceDir });
  run(`git config user.email "copilot-worker@local"`, { cwd: workspaceDir });
  run(`git config user.name "Copilot Worker ${taskId}--${workerId}"`, { cwd: workspaceDir });

  // ── Pre-flight: verify git server is reachable ─────────────────────
  try {
    runCapture(`git remote add pushremote ${gitRepoUrl}`, { cwd: workspaceDir });
  } catch {
    runCapture(`git remote set-url pushremote ${gitRepoUrl}`, { cwd: workspaceDir });
  }
  try {
    runCapture("git ls-remote --exit-code pushremote", { cwd: workspaceDir });
    log("✓ Git server reachable");
  } catch {
    log("PREFLIGHT FAIL: cannot reach git server");
    process.exit(1);
  }

  // ── Fetch task branch and create worker branch ─────────────────────
  // The orchestrator has already created task/{id} with the job spec
  // and instruction files committed. We branch off it.
  log(`Fetching ${taskBranch}...`);
  run(`git fetch pushremote ${taskBranch}`, { cwd: workspaceDir });
  run(`git checkout -b ${workerBranch} pushremote/${taskBranch}`, { cwd: workspaceDir });
  log(`✓ On branch ${workerBranch}`);

  // ── Read instructions from disk ────────────────────────────────────
  const instructionsPath = join(jobDir, `instructions-${workerId}.yaml`);
  if (!existsSync(instructionsPath)) {
    log(`FATAL: Instructions file not found: ${instructionsPath}`);
    process.exit(1);
  }
  const instructions = yaml.load(readFileSync(instructionsPath, "utf-8"));
  const taskPrompt = instructions.prompt;
  log(`✓ Read instructions (${taskPrompt.length} chars)`);

  // ── Run AI session ─────────────────────────────────────────────────
  let content = "(no response)";
  try {
    const client = new CopilotClient({
      gitHubToken: process.env.GITHUB_TOKEN,
    });
    const session = await client.createSession({
      onPermissionRequest: approveAll,
      workingDirectory: workspaceDir,
      gitHubToken: process.env.GITHUB_TOKEN,
    });

    log("Session created, sending prompt...");
    const reply = await session.sendAndWait({ prompt: taskPrompt }, 600_000);
    content = reply?.data?.content ?? "(no response)";
    log(`Response received (${content.length} chars)`);

    await client.stop();
  } catch (err) {
    log(`AI session error: ${err.message}`);
    content = `AI session failed: ${err.message}`;
  }

  // ── Fail-safe output: write captured response to the correct path ──
  // The AI may have written files or made code changes during its session.
  // Regardless, we ensure the output file exists at the canonical path.
  mkdirSync(jobDir, { recursive: true });
  writeFileSync(outputPath, content);
  log(`✓ Output written to ${outputPath}`);

  // ── Commit and push ────────────────────────────────────────────────
  run(`git add -A`, { cwd: workspaceDir });
  run(`git commit -m "${taskId}--${workerId}: copilot output"`, { cwd: workspaceDir });
  run(`git push --force pushremote ${workerBranch}`, { cwd: workspaceDir });
  log(`✓ Pushed branch ${workerBranch}`);

  log("Done.");
}

main().catch((err) => {
  log(`Fatal error: ${err}`);
  process.exit(1);
});
