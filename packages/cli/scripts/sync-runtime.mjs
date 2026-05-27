#!/usr/bin/env node
import { cpSync, existsSync, rmSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const packageRoot = resolve(here, "..");
const repoRoot = resolve(packageRoot, "../..");
const runtimeRoot = resolve(packageRoot, ".engram-runtime");
const mode = process.argv[2] || "prepare";

if (mode === "clean") {
  rmSync(runtimeRoot, { recursive: true, force: true });
  process.exit(0);
}

if (!existsSync(resolve(repoRoot, "pyproject.toml")) || !existsSync(resolve(repoRoot, "server"))) {
  throw new Error(`cannot find Engram runtime at ${repoRoot}`);
}

rmSync(runtimeRoot, { recursive: true, force: true });
cpSync(resolve(repoRoot, "pyproject.toml"), resolve(runtimeRoot, "pyproject.toml"));
cpSync(resolve(repoRoot, "README.md"), resolve(runtimeRoot, "README.md"));
cpSync(resolve(repoRoot, "server"), resolve(runtimeRoot, "server"), {
  recursive: true,
  filter: (source) => !source.includes("__pycache__") && !source.includes(".egg-info"),
});
