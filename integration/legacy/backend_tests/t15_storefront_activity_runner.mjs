import { spawn } from "node:child_process";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";

const cwd = "/Users/feifei/MAP";
const evidence = process.env.T15_EVIDENCE_DIR || `/tmp/map-t15-storefront-activity-${Date.now()}`;
const env = { ...process.env,
  PYTHONPATH: [path.join(cwd, "MAPstore"), path.join(cwd, "backend"), path.join(cwd, "integration/legacy/backend_tests"), cwd].join(":"),
  T15_EVIDENCE_DIR: evidence };
const children = [];

function start(command, args, options = {}) {
  const child = spawn(command, args, { cwd: options.cwd || cwd,
    env: { ...env, ...(options.env || {}) }, stdio: "inherit" });
  children.push(child);
  return child;
}

function waitFor(url, timeout = 60000) {
  const deadline = Date.now() + timeout;
  return new Promise((resolve, reject) => {
    const poll = () => {
      if (Date.now() > deadline) return reject(new Error(`timeout waiting for ${url}`));
      const request = http.get(url, response => { response.resume(); if (response.statusCode && response.statusCode < 500) return resolve(); setTimeout(poll, 250); });
      request.on("error", () => setTimeout(poll, 250));
    };
    poll();
  });
}

async function main() {
  start(process.env.T15_PYTHON || path.join(cwd, ".venv-test/bin/python"), ["integration/legacy/backend_tests/t15_storefront_activity_local_harness.py"]);
  await waitFor("http://127.0.0.1:8201/healthz");
  start("npm", ["run", "dev", "--", "--host", "127.0.0.1", "--port", "5201"], {
    env: { VITE_API_TARGET: "http://127.0.0.1:8201" },
    cwd: path.join(cwd, "MAPstore/webfront/apps/shopfront") });
  start("npm", ["run", "dev", "--", "--host", "127.0.0.1", "--port", "5202"], { env: { VITE_API_TARGET: "http://127.0.0.1:8201" }, cwd: path.join(cwd, "MAPstore/webfront/apps/erp") });
  await waitFor("http://127.0.0.1:5201");
  await waitFor("http://127.0.0.1:5202");
  const result = spawn("node", ["integration/legacy/backend_tests/t15_storefront_activity_playwright.mjs"], { cwd, env, stdio: "inherit" });
  await new Promise((resolve, reject) => { result.on("exit", code => code === 0 ? resolve() : reject(new Error(`Playwright exited ${code}`))); result.on("error", reject); });
}

try { await main(); } finally { for (const child of children) child.kill("SIGTERM"); }
