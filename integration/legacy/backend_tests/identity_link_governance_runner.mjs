import { spawn } from "node:child_process";
import fs from "node:fs/promises";
import { createWriteStream } from "node:fs";
import { setTimeout as sleep } from "node:timers/promises";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("../..", import.meta.url));
const evidenceDir = process.env.T11_EVIDENCE_DIR || `/private/tmp/map-t11-identity-links-${Date.now()}`;
await fs.mkdir(evidenceDir, { recursive: true });
const processes = [];
const start = (command, args, env = {}, cwd = root) => {
  const child = spawn(command, args, { cwd, env: { ...process.env, ...env }, stdio: ["ignore", "pipe", "pipe"] });
  const log = `${evidenceDir}/${processes.length + 1}-${command.replaceAll("/", "_")}.log`;
  child._output = [];
  child.stdout.on("data", chunk => child._output.push(String(chunk)));
  child.stderr.on("data", chunk => child._output.push(String(chunk)));
  child.stdout.pipe(createWriteStream(log, { flags: "a" }));
  child.stderr.pipe(createWriteStream(log, { flags: "a" }));
  processes.push(child);
  return child;
};
const stop = async () => { for (const child of processes.reverse()) child.kill("SIGTERM"); await sleep(250); };
process.on("exit", () => { for (const child of processes) child.kill("SIGTERM"); });

try {
  const harness = start(".venv-test/bin/python", ["integration/legacy/backend_tests/catalog_admin_offer_local_harness.py"], {
    PYTHONPATH: "backend:.", PLATFORM_MAPPING_API_PORT: "8898", PLATFORM_MAPPING_FRONTEND_PORT: "5898",
  });
  start("npm", ["run", "dev", "--", "--host", "127.0.0.1", "--port", "5898", "--strictPort"], { VITE_API_TARGET: "http://127.0.0.1:8898" }, `${root}/MAPstore/webfront/apps/shopfront`);
  start("npm", ["run", "dev", "--", "--host", "127.0.0.1", "--port", "5899", "--strictPort"], { VITE_API_TARGET: "http://127.0.0.1:8898" }, `${root}/MAPstore/webfront/apps/erp`);
  for (const url of ["http://127.0.0.1:8898/healthz", "http://127.0.0.1:5898/store/", "http://127.0.0.1:5899/erp/"]) {
    for (let attempt = 0; attempt < 60; attempt += 1) {
      try { if ((await fetch(url)).ok) break; } catch {}
      if (attempt === 59) throw new Error(`service did not become ready: ${url}`);
      await sleep(500);
    }
  }
  let readyLine = null;
  for (let attempt = 0; attempt < 300 && !readyLine; attempt += 1) {
    readyLine = harness._output.join("").split("\n").find(line => line.includes("READY PLATFORM=") && line.includes("SQLITE="));
    if (!readyLine) await sleep(100);
  }
  const sqliteRoot = readyLine?.match(/SQLITE=(\S+)/)?.[1];
  if (!sqliteRoot) throw new Error(`isolated harness did not expose its SQLite root: ${harness._output.join("")}`);
  const seed = spawn(".venv-test/bin/python", ["integration/legacy/backend_tests/catalog_admin_offer_seed.py"], {
    cwd: root, env: { ...process.env, PYTHONPATH: "backend:.", T11_SQLITE_ROOT: sqliteRoot,
      T11_PLATFORM_ADMIN_EMAIL: "mapping-admin@example.com", T11_MERCHANT_EMAIL: "mapping-a@example.com" },
    stdio: "inherit",
  });
  const seedCode = await new Promise(resolve => seed.on("exit", resolve));
  if (seedCode !== 0) throw new Error(`T11 Offer seed exited with ${seedCode}`);
  const child = spawn("node", ["integration/legacy/backend_tests/identity_link_governance_playwright.mjs"], { cwd: root, env: { ...process.env, T11_API_BASE: "http://127.0.0.1:8898", T11_ERP_BASE: "http://127.0.0.1:5899", T11_SHOP_BASE: "http://127.0.0.1:5898", T11_EVIDENCE_DIR: evidenceDir }, stdio: "inherit" });
  const code = await new Promise(resolve => child.on("exit", resolve));
  if (code !== 0) throw new Error(`Playwright exited with ${code}`);
} finally {
  await stop();
}
