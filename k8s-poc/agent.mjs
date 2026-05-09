import { CopilotClient, approveAll } from "@github/copilot-sdk";
import { writeFileSync, readdirSync, statSync, mkdirSync } from "node:fs";
import { join, relative } from "node:path";
import { execSync } from "node:child_process";

const taskId = process.env.TASK_ID || "0";
const gitRepoUrl = process.env.GIT_REPO_URL || "git@git-server.default.svc.cluster.local:/home/git/repo.git";
const workspaceDir = "/workspace";
const branchName = `task/${taskId}`;

function run(cmd, opts = {}) {
  console.log(`[task-${taskId}] $ ${cmd}`);
  return execSync(cmd, { stdio: "inherit", ...opts });
}

function getFileTree(dir, maxDepth = 3, depth = 0) {
  if (depth >= maxDepth) return [];
  const entries = [];
  try {
    for (const entry of readdirSync(dir)) {
      if (entry === ".git" || entry === "node_modules") continue;
      const full = join(dir, entry);
      const rel = relative(workspaceDir, full);
      const stat = statSync(full);
      if (stat.isDirectory()) {
        entries.push(rel + "/");
        entries.push(...getFileTree(full, maxDepth, depth + 1));
      } else {
        entries.push(rel);
      }
    }
  } catch (e) {
    // ignore permission errors
  }
  return entries;
}

async function main() {
  console.log(`[task-${taskId}] Starting agent...`);

  // Repo is baked into the image at /workspace — add git server as push remote
  run(`git remote add pushremote ${gitRepoUrl}`, { cwd: workspaceDir });
  // Disable LFS hooks — git-lfs isn't installed in the container image and the
  // post-checkout hook would otherwise exit 1, causing execSync to throw.
  run(`git config --local core.hooksPath /dev/null`, { cwd: workspaceDir });
  run(`git checkout -b ${branchName}`, { cwd: workspaceDir });
  run(`git config user.email "copilot-worker@local"`, { cwd: workspaceDir });
  run(`git config user.name "Copilot Worker ${taskId}"`, { cwd: workspaceDir });

  // Build prompt with file tree context
  const fileTree = getFileTree(workspaceDir);
  const envPrompt = (process.env.TASK_PROMPT || "").trim();
  const taskPrompt = envPrompt && envPrompt !== "__TASK_PROMPT__"
    ? envPrompt
    : `You have access to a codebase. Here is the file tree (depth 3):\n\n${fileTree.join("\n")}\n\nPlease provide a concise summary of this codebase: what it does, the main technologies used, and how it is structured.`;

  const client = new CopilotClient({
    gitHubToken: process.env.GITHUB_TOKEN,
  });
  const session = await client.createSession({
    onPermissionRequest: approveAll,
    workingDirectory: workspaceDir,
  });

  console.log(`[task-${taskId}] Session created, sending prompt...`);

  const reply = await session.sendAndWait({ prompt: taskPrompt });
  const content = reply?.data?.content ?? "(no response)";

  console.log(`[task-${taskId}] Response: ${content}`);

  // Write output into the repo, commit, and push
  mkdirSync(join(workspaceDir, ".copilot-output"), { recursive: true });
  writeFileSync(join(workspaceDir, `.copilot-output/task-${taskId}.md`), content);

  run(`git add -A`, { cwd: workspaceDir });
  run(`git commit -m "task-${taskId}: copilot summary"`, { cwd: workspaceDir });
  run(`git push --force pushremote ${branchName}`, { cwd: workspaceDir });

  console.log(`[task-${taskId}] Pushed branch ${branchName}`);

  await client.stop();
  console.log(`[task-${taskId}] Done.`);
}

main().catch((err) => {
  console.error(`[task-${taskId}] Fatal error:`, err);
  process.exit(1);
});
