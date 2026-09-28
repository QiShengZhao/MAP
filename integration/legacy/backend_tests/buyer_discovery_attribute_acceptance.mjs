/* Start isolated T09 API/Shopfront, seed real Catalog data, and run Playwright. */
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const python = "/tmp/map-shop-delivery-20260910-venv/bin/python";
const apiPort = 8900;
const shopfrontPort = 5900;
const api = `http://127.0.0.1:${apiPort}`;
const shopfront = `http://127.0.0.1:${shopfrontPort}`;
const evidence = process.env.T09_DISCOVERY_EVIDENCE || "/private/tmp/map-t09-buyer-discovery-attribute/evidence.json";
const logDir = path.dirname(evidence);
fs.mkdirSync(logDir, { recursive: true });
function start(command, args, cwd, env) {
  const child = spawn(command, args, { cwd, env: { ...process.env, ...env }, stdio: ["ignore", "pipe", "pipe"] });
  child._t09Output = [];
  child.stdout.on("data", chunk => child._t09Output.push(String(chunk)));
  child.stderr.on("data", chunk => child._t09Output.push(String(chunk)));
  return child;
}
function waitForHttp(url, timeoutMs = 30000) {
  const started = Date.now();
  return new Promise((resolve, reject) => {
    const retry = () => Date.now() - started > timeoutMs ? reject(new Error(`timed out waiting for ${url}`)) : setTimeout(poll, 100);
    const poll = () => { const request = http.get(url, response => { response.resume(); if (response.statusCode && response.statusCode < 500) resolve(); else response.once("end", retry); }); request.on("error", retry); request.setTimeout(1000, () => { request.destroy(); retry(); }); };
    poll();
  });
}
function stop(child) { if (child && child.exitCode === null) child.kill("SIGTERM"); }

async function main() {
  const harness = start(python, ["integration/legacy/backend_tests/buyer_discovery_attribute_local_harness.py"], root, { PYTHONPATH: "backend:.", PLATFORM_MAPPING_API_PORT: String(apiPort), PLATFORM_MAPPING_FRONTEND_PORT: String(shopfrontPort) });
  const vite = start(path.join(root, "MAPstore/webfront/apps/shopfront/node_modules/.bin/vite"), ["--host", "127.0.0.1", "--port", String(shopfrontPort)], path.join(root, "MAPstore/webfront/apps/shopfront"), { VITE_API_TARGET: api });
  try {
    await waitForHttp(`${api}/healthz`); await waitForHttp(`${shopfront}/store/`);
    const ready = await new Promise((resolve, reject) => {
      const until = Date.now() + 30000;
      const poll = () => { const output = harness._t09Output.join(""); const line = output.split("\n").find(item => item.includes("READY PLATFORM=") && item.includes("SQLITE=")); if (line) return resolve(line); if (harness.exitCode !== null || Date.now() > until) return reject(new Error(`T09 API did not become ready: ${output}`)); setTimeout(poll, 100); };
      poll();
    });
    const sqliteRoot = ready.match(/SQLITE=(\S+)/)?.[1]; assert(sqliteRoot, `cannot parse T09 SQLite root: ${ready}`);
    const seed = spawn(python, ["integration/legacy/backend_tests/buyer_discovery_attribute_seed.py"], { cwd: root, env: { ...process.env, PYTHONPATH: "backend:.", T09_SQLITE_ROOT: sqliteRoot, T09_MERCHANT_EMAIL: "mapping-a@example.com" }, stdio: "inherit" });
    await new Promise((resolve, reject) => { seed.once("exit", code => code === 0 ? resolve() : reject(new Error(`T09 seed exited with ${code}`))); seed.once("error", reject); });
    const playwright = spawn(process.execPath, ["integration/legacy/backend_tests/buyer_discovery_attribute_real.playwright.mjs"], { cwd: root, env: { ...process.env, SHOPFRONT_URL: shopfront, T09_DISCOVERY_EVIDENCE: evidence }, stdio: "inherit" });
    await new Promise((resolve, reject) => { playwright.once("exit", code => code === 0 ? resolve() : reject(new Error(`T09 Playwright exited with ${code}`))); playwright.once("error", reject); });
  } finally {
    stop(vite); stop(harness);
    fs.writeFileSync(path.join(logDir, "t09-api.log"), harness._t09Output.join(""));
    fs.writeFileSync(path.join(logDir, "t09-shopfront.log"), vite._t09Output.join(""));
  }
}
main().catch(error => { console.error(error.stack || error); process.exitCode = 1; });
