import { appendFileSync, chmodSync, mkdirSync, writeFileSync } from "node:fs";
import { createInterface } from "node:readline";
import { spawn } from "node:child_process";
import { resolve } from "node:path";

const appDir = resolve(new URL(".", import.meta.url).pathname, "..");
const root = resolve(appDir, "../../../..");
const acceptanceDir = resolve(appDir, "acceptance");
const python = process.env.SHOPFRONT_T13_PYTHON || "/tmp/map-shop-delivery-20260910-venv/bin/python";
const apiPort = process.env.SHOPFRONT_T13_API_PORT || "8897";
const shopfrontPort = process.env.SHOPFRONT_T13_SHOPFRONT_PORT || "5598";
const artifactDir = process.env.SHOPFRONT_T13_ARTIFACT_DIR || `/private/tmp/map-t13-pending-checkout-real-browser-${Date.now()}`;
mkdirSync(artifactDir, { recursive: true });
const processLog = `${artifactDir}/process.log`;
writeFileSync(processLog, "");

function start(command, args, env, cwd) {
  const child = spawn(command, args, { cwd, env: { ...process.env, ...env }, stdio: ["ignore", "pipe", "pipe"] });
  let logs = "";
  for (const stream of [child.stdout, child.stderr]) stream.on("data", chunk => { const value = chunk.toString(); logs += value; appendFileSync(processLog, value); });
  return { child, get logs() { return logs; } };
}

function waitForReady(info, label) {
  return new Promise((resolveReady, reject) => {
    const timer = setTimeout(() => reject(new Error(`${label} READY timeout`)), 30_000);
    const rl = createInterface({ input: info.child.stdout });
    rl.on("line", line => { if (line.startsWith("READY ")) { clearTimeout(timer); resolveReady(line); } });
    info.child.once("error", reject);
    info.child.once("exit", code => { if (code !== null && code !== 0) reject(new Error(`${label} exited ${code}`)); });
  });
}

async function waitForHttp(url, label) {
  for (let attempt = 0; attempt < 180; attempt += 1) {
    try {
      const response = await fetch(url);
      if (response.status < 500) return;
    } catch {}
    await new Promise(resolveWait => setTimeout(resolveWait, 100));
  }
  throw new Error(`${label} health timeout: ${url}`);
}

let api;
let vite;
let browser;
try {
  api = start(python, [resolve(root, "integration/commerce/pending-checkout-harness.py")], {
    PYTHONPATH: `${root}/backend:${root}`,
    MAP_STOREFRONT_ACCEPTANCE_DIR: artifactDir,
    SHOPFRONT_T13_API_PORT: apiPort,
  }, root);
  const ready = await waitForReady(api, "T13 API");
  const apiBase = ready.match(/api=(\S+)/)?.[1] || `http://127.0.0.1:${apiPort}`;
  await waitForHttp(`${apiBase}/healthz`, "T13 API");

  vite = start(resolve(appDir, "node_modules/.bin/vite"), ["--host", "127.0.0.1", "--port", shopfrontPort], { VITE_API_TARGET: apiBase }, appDir);
  const shopfrontBase = `http://127.0.0.1:${shopfrontPort}`;
  await waitForHttp(`${shopfrontBase}/store/`, "T13 Shopfront");

  const browserEnv = {
    SHOPFRONT_T13_BASE: shopfrontBase,
    MAP_STOREFRONT_ACCEPTANCE_DIR: artifactDir,
    SHOPFRONT_T13_ARTIFACT_DIR: artifactDir,
    SHOPFRONT_T13_PYTHON: python,
  };
  browser = start(process.execPath, [resolve(acceptanceDir, "pending-checkout-real-browser.playwright.mjs")], browserEnv, appDir);
  const result = await new Promise(resolveResult => browser.child.once("exit", (code, signal) => resolveResult({ code, signal })));
  writeFileSync(`${artifactDir}/runner.log`, `${api.logs}\n${vite.logs}\n${browser.logs}`);
  if (result.code !== 0) throw new Error(`T13 Playwright failed (code=${result.code}, signal=${result.signal}); evidence=${artifactDir}`);
  console.log(JSON.stringify({ passed: true, api: apiBase, shopfront: shopfrontBase, evidence: artifactDir }, null, 2));
} catch (error) {
  writeFileSync(`${artifactDir}/runner.log`, `${api?.logs || ""}\n${vite?.logs || ""}\n${browser?.logs || ""}\n${error?.stack || error}`);
  console.error(`${error?.stack || error}\nT13 evidence: ${artifactDir}`);
  process.exitCode = 1;
} finally {
  browser?.child.kill("SIGTERM");
  vite?.child.kill("SIGTERM");
  api?.child.kill("SIGTERM");
}
