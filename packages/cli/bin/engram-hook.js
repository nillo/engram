#!/usr/bin/env node
import { spawnSync } from "node:child_process";
import { existsSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const candidates = [
  process.env.ENGRAM_REPO_ROOT,
  resolve(here, "../.engram-runtime"),
  resolve(here, "../../..")
].filter(Boolean);
const runtimeRoot = candidates.find((root) => existsSync(resolve(root, "pyproject.toml")));
const command = process.env.ENGRAM_HOOK_CMD || (runtimeRoot ? "uv" : "engram-hook");
const args = runtimeRoot ? ["run", "--project", runtimeRoot, "engram-hook", ...process.argv.slice(2)] : process.argv.slice(2);
let result = spawnSync(command, args, { cwd: process.cwd(), stdio: "inherit" });

if (result.error?.code === "ENOENT" && runtimeRoot && command === "uv") {
  const env = { ...process.env, PYTHONPATH: [resolve(runtimeRoot, "server"), process.env.PYTHONPATH].filter(Boolean).join(":") };
  result = spawnSync("python3", ["-m", "engram.hook_adapter", ...process.argv.slice(2)], { cwd: process.cwd(), stdio: "inherit", env });
}

if (result.error) {
  console.error(`engram-hook could not start ${command}: ${result.error.message}`);
  console.error("Install Python package scripts, install uv, or set ENGRAM_REPO_ROOT to a local Engram checkout.");
}

process.exit(result.status ?? 1);
