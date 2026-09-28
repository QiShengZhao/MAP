/* Start the isolated T11 API and Shopfront, seed real data, then run Playwright. */
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const python = "/tmp/map-shop-delivery-20260910-venv/bin/python";
const apiPort = 8898;
const shopfrontPort = 5898;
const api = `http://127.0.0.1:${apiPort}`;
const shopfront = `http://127.0.0.1:${shopfrontPort}`;
const evidence = process.env.T11_OFFER_EVIDENCE || "/private/tmp/map-t11-catalog-admin-offer/evidence.json";
const logDir = path.dirname(evidence);
fs.mkdirSync(logDir, { recursive: true });

function start(command, args, cwd, env, logName) {
  const child = spawn(command, args, {
    cwd,
    env: { ...process.env, ...env },
    stdio: ["ignore", "pipe", "pipe"],
  });
  const output = [];
  child.stdout.on("data", chunk => output.push(String(chunk)));
  child.stderr.on("data", chunk => output.push(String(chunk)));
  child._t11Output = output;
  child._t11LogName = logName;
  return child;
}

function waitForHttp(url, timeoutMs = 30000) {
  const started = Date.now();
  return new Promise((resolve, reject) => {
    const poll = () => {
      const request = http.get(url, response => {
        response.resume();
        if (response.statusCode && response.statusCode < 500) return resolve();
        response.once("end", () => retry());
      });
      request.on("error", retry);
      request.setTimeout(1000, () => { request.destroy(); retry(); });
    };
    const retry = () => {
      if (Date.now() - started > timeoutMs) return reject(new Error(`timed out waiting for ${url}`));
      setTimeout(poll, 100);
    };
    poll();
  });
}

function stop(child) {
  if (child && child.exitCode === null) child.kill("SIGTERM");
}

async function main() {
  const harness = start(python, ["integration/legacy/backend_tests/catalog_admin_offer_local_harness.py"], root, {
    PYTHONPATH: "backend:.",
    PLATFORM_MAPPING_API_PORT: String(apiPort),
    PLATFORM_MAPPING_FRONTEND_PORT: String(shopfrontPort),
    PLATFORM_MAPPING_TRACE: path.join(logDir, "mapping-trace.json"),
  }, "api");
  const vite = start(path.join(root, "MAPstore/webfront/apps/shopfront/node_modules/.bin/vite"),
    ["--host", "127.0.0.1", "--port", String(shopfrontPort)],
    path.join(root, "MAPstore/webfront/apps/shopfront"),
    { VITE_API_TARGET: api }, "shopfront");
  try {
    await waitForHttp(`${api}/healthz`);
    await waitForHttp(`${shopfront}/store/`);
    const ready = await new Promise((resolve, reject) => {
      const deadline = Date.now() + 30000;
      const poll = () => {
        const text = harness._t11Output.join("");
        const line = text.split("\n").find(item => item.includes("SQLITE=") && item.includes("READY PLATFORM="));
        if (line) return resolve(line);
        if (harness.exitCode !== null) return reject(new Error(`isolated API exited: ${text}`));
        if (Date.now() > deadline) return reject(new Error(`isolated API did not announce readiness: ${text}`));
        setTimeout(poll, 100);
      };
      poll();
    });
    const sqliteRoot = ready.match(/SQLITE=(\S+)/)?.[1];
    assert(sqliteRoot, `could not parse isolated SQLite root from ${ready}`);
    const seed = spawn(python, ["integration/legacy/backend_tests/catalog_admin_offer_seed.py"], {
      cwd: root,
      env: { ...process.env, PYTHONPATH: "backend:.", T11_SQLITE_ROOT: sqliteRoot,
        T11_PLATFORM_ADMIN_EMAIL: "mapping-admin@example.com", T11_MERCHANT_EMAIL: "mapping-a@example.com" },
      stdio: "inherit",
    });
    await new Promise((resolve, reject) => {
      seed.once("exit", code => code === 0 ? resolve() : reject(new Error(`T11 seed exited with ${code}`)));
      seed.once("error", reject);
    });
    const playwright = spawn(process.execPath, ["integration/legacy/backend_tests/catalog_admin_offer_playwright.mjs"], {
      cwd: root,
      env: { ...process.env, T11_CATALOG_ADMIN_BASE: shopfront,
        T11_PLATFORM_ADMIN_EMAIL: "mapping-admin@example.com",
        T11_MERCHANT_EMAIL: "mapping-a@example.com", T11_OFFER_EVIDENCE: evidence },
      stdio: "inherit",
    });
    await new Promise((resolve, reject) => {
      playwright.once("exit", code => code === 0 ? resolve() : reject(new Error(`T11 Playwright exited with ${code}`)));
      playwright.once("error", reject);
    });
  } finally {
    for (const child of [vite, harness]) stop(child);
    for (const [name, child] of [["api", harness], ["shopfront", vite]]) {
      fs.writeFileSync(path.join(logDir, `t11-${name}.log`), child._t11Output.join(""));
    }
  }
}

main().catch(error => { console.error(error.stack || error); process.exitCode = 1; });
