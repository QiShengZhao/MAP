import { mkdirSync, writeFileSync } from "node:fs";
import { createInterface } from "node:readline";
import { spawn } from "node:child_process";
import { resolve } from "node:path";

const appDir = resolve(new URL(".", import.meta.url).pathname, "..");
const root = resolve(appDir, "../../../../");
const python = process.env.MAP_PYTHON || "/tmp/map-shop-delivery-20260910-venv/bin/python";
const gatewayPort = process.env.T16_ATTRIBUTION_GATEWAY_PORT || "8837";
const orderPort = process.env.T16_ATTRIBUTION_ORDER_PORT || String(Number(gatewayPort) + 1);
const shopfrontPort = process.env.T16_ATTRIBUTION_SHOPFRONT_PORT || "5837";
const erpPort = process.env.T16_ATTRIBUTION_ERP_PORT || "5838";
const artifact = process.env.T16_ATTRIBUTION_ARTIFACT_DIR || `/tmp/map-t16-content-order-${Date.now()}`;
mkdirSync(artifact, { recursive: true });

const start = (command, args, env, cwd) => spawn(command, args, {
  cwd, env: { ...process.env, ...env }, stdio: ["ignore", "pipe", "pipe"],
});
const ready = child => new Promise((resolveReady, reject) => {
  const rl = createInterface({ input: child.stdout });
  const timer = setTimeout(() => reject(new Error("T16 harness READY timeout")), 45_000);
  rl.on("line", line => { if (line.startsWith("READY ")) { clearTimeout(timer); resolveReady(line); } });
  child.once("error", reject);
  child.once("exit", code => { if (code !== null && code !== 0) reject(new Error(`T16 harness exited ${code}`)); });
});
const waitHttp = async (url) => {
  for (let i = 0; i < 240; i += 1) {
    try { const response = await fetch(url); if (response.status < 500) return; } catch { /* wait */ }
    await new Promise(resolveWait => setTimeout(resolveWait, 100));
  }
  throw new Error(`T16 frontend not ready: ${url}`);
};

const gateway = `http://127.0.0.1:${gatewayPort}`;
const shopUrl = `http://127.0.0.1:${shopfrontPort}`;
const erpUrl = `http://127.0.0.1:${erpPort}`;
const harness = start(python, [resolve(root, "integration/legacy/backend_tests/t16_content_order_attribution_local_harness.py")], {
  PYTHONPATH: `${root}/backend:${root}`,
  T16_ATTRIBUTION_GATEWAY_PORT: gatewayPort,
  T16_ATTRIBUTION_ORDER_PORT: orderPort,
}, root);
let viteShop;
let viteErp;
let browser;
let harnessLogs = "";
harness.stdout.on("data", chunk => { harnessLogs += chunk.toString(); });
harness.stderr.on("data", chunk => { harnessLogs += chunk.toString(); });

try {
  const line = await ready(harness);
  const internalToken = line.match(/internal_token=(\S+)/)?.[1];
  const orderBase = line.match(/order=(\S+)/)?.[1];
  const merchantA = line.match(/merchant_a_email=(\S+)/)?.[1];
  const merchantB = line.match(/merchant_b_email=(\S+)/)?.[1];
  if (!internalToken || !orderBase || !merchantA || !merchantB) throw new Error(`Malformed T16 READY: ${line}`);
  viteShop = start(resolve(appDir, "node_modules/.bin/vite"), ["--host", "127.0.0.1", "--port", shopfrontPort], {
    VITE_API_TARGET: gateway,
  }, appDir);
  viteErp = start(resolve(root, "MAPstore/webfront/apps/erp/node_modules/.bin/vite"), ["--host", "127.0.0.1", "--port", erpPort], {
    VITE_API_TARGET: gateway,
  }, resolve(root, "MAPstore/webfront/apps/erp"));
  await waitHttp(`${shopUrl}/store/`);
  await waitHttp(`${erpUrl}/login`);
  browser = start(process.execPath, [resolve(appDir, "acceptance/t16-content-order-attribution.playwright.mjs")], {
    T16_PLAYWRIGHT_RUNTIME: process.env.T16_PLAYWRIGHT_RUNTIME || process.env.MAP_PLAYWRIGHT_MODULE || "/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright/index.mjs",
    T16_ATTRIBUTION_GATEWAY: gateway, T16_ATTRIBUTION_ORDER: orderBase, T16_ATTRIBUTION_SHOPFRONT: shopUrl, T16_ATTRIBUTION_ERP: erpUrl,
    T16_ATTRIBUTION_INTERNAL_TOKEN: internalToken, T16_ATTRIBUTION_ARTIFACT_DIR: artifact,
    T16_ATTRIBUTION_MERCHANT_A_EMAIL: merchantA, T16_ATTRIBUTION_MERCHANT_B_EMAIL: merchantB,
  }, appDir);
  let browserLogs = "";
  browser.stdout.on("data", chunk => { browserLogs += chunk.toString(); process.stdout.write(chunk); });
  browser.stderr.on("data", chunk => { browserLogs += chunk.toString(); process.stderr.write(chunk); });
  const result = await new Promise(resolveExit => browser.once("exit", (code, signal) => resolveExit({ code, signal })));
  writeFileSync(`${artifact}/runner.log`, `${harnessLogs}\n${browserLogs}`);
  if (result.code !== 0) throw new Error(`T16 Playwright failed code=${result.code} signal=${result.signal}; evidence=${artifact}/evidence.json`);
  console.log(JSON.stringify({ passed: true, gateway, shopfront: shopUrl, erp: erpUrl, evidence: `${artifact}/evidence.json` }, null, 2));
} catch (error) {
  writeFileSync(`${artifact}/harness.log`, harnessLogs);
  console.error(`${error?.stack || error}\nT16 evidence: ${artifact}`);
  process.exitCode = 1;
} finally {
  browser?.kill("SIGTERM"); viteShop?.kill("SIGTERM"); viteErp?.kill("SIGTERM"); harness.kill("SIGTERM");
}
