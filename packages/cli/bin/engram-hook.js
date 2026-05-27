#!/usr/bin/env node
import { spawnSync } from "node:child_process";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, "../../..");
const result = spawnSync("uv", ["run", "mem-hook", ...process.argv.slice(2)], {
  cwd: root,
  stdio: "inherit"
});

process.exit(result.status ?? 1);
