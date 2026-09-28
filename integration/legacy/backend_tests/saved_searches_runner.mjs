import { spawn } from "node:child_process";
import fs from "node:fs/promises";
import { createWriteStream } from "node:fs";
import { setTimeout as sleep } from "node:timers/promises";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("../..", import.meta.url));
const evidenceDir = process.env.T09_SAVED_SEARCH_EVIDENCE || `/private/tmp/map-t09-saved-search-${Date.now()}`;
const processes = [];
const start = (command, args, env = {}, cwd = root) => {
  const child = spawn(command, args, { cwd, env: { ...process.env, ...env }, stdio: ["ignore", "pipe", "pipe"] });
  const log = `${evidenceDir}/${processes.length + 1}-${command.replaceAll("/", "_")}.log`;
  child.stdout.pipe(createWriteStream(log, { flags: "a" })); child.stderr.pipe(createWriteStream(log, { flags: "a" }));
  processes.push(child); return child;
};
const stop = async child => { if (child?.exitCode === null) child.kill("SIGTERM"); await sleep(250); };
try {
  await fs.mkdir(evidenceDir, { recursive: true });
  const harness = start(".venv-test/bin/python", ["integration/legacy/backend_tests/platform_category_mapping_local_harness.py"], {
    PYTHONPATH: "backend:.", PLATFORM_MAPPING_API_PORT: "8897", PLATFORM_MAPPING_FRONTEND_PORT: "5897",
  });
  start("npm", ["run", "dev", "--", "--host", "127.0.0.1", "--port", "5898", "--strictPort"], { VITE_API_TARGET: "http://127.0.0.1:8897" }, `${root}/MAPstore/webfront/apps/shopfront`);
  for (const url of ["http://127.0.0.1:8897/healthz", "http://127.0.0.1:5898/store/"]) {
    for (let attempt = 0; attempt < 60; attempt += 1) {
      try { if ((await fetch(url)).ok) break; } catch {}
      if (attempt === 59) throw new Error(`service did not become ready: ${url}`);
      await sleep(500);
    }
  }
  const child = spawn("node", ["integration/legacy/backend_tests/saved_searches_playwright.mjs"], { cwd: root, env: { ...process.env, T09_SAVED_SEARCH_BASE: "http://127.0.0.1:5898", T09_SAVED_SEARCH_API: "http://127.0.0.1:8897", T09_SAVED_SEARCH_EVIDENCE: evidenceDir, T09_SAVED_SEARCH_SIGNAL: `${evidenceDir}/outage` }, stdio: "inherit" });
  const childExit = new Promise(resolve => child.on("exit", code => resolve(code ?? 1)));
  for (let attempt = 0; attempt < 300; attempt += 1) {
    try { await fs.access(`${evidenceDir}/outage.ready`); break; } catch {}
    if (child.exitCode !== null) throw new Error(`Playwright exited with ${child.exitCode} before outage checkpoint`);
    if (attempt === 299) throw new Error("Playwright did not reach outage checkpoint");
    await sleep(100);
  }
  await stop(harness);
  await fs.writeFile(`${evidenceDir}/outage.release`, "release\n");
  const code = await childExit;
  if (code !== 0) throw new Error(`Playwright exited with ${code}`);
} finally {
  for (const child of processes.reverse()) await stop(child);
}
