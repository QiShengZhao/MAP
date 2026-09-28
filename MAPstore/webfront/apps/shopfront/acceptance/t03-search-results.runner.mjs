import { mkdirSync, writeFileSync } from "node:fs";
import { createInterface } from "node:readline";
import { spawn } from "node:child_process";
import { resolve } from "node:path";

const appDir = resolve(new URL(".", import.meta.url).pathname, "..");
const root = resolve(appDir, "../../../../");
const python = process.env.MAP_PYTHON || "/tmp/map-shop-delivery-20260910-venv/bin/python";
const gatewayPort = process.env.T03_SEARCH_GATEWAY_PORT || "8837";
const shopfrontPort = process.env.T03_SEARCH_SHOPFRONT_PORT || "5837";
const artifact = process.env.T03_SEARCH_ARTIFACT_DIR || `/tmp/map-t03-search-results-${Date.now()}`;
mkdirSync(artifact, { recursive: true });
const start = (command, args, env, cwd) => spawn(command, args, { cwd, env: { ...process.env, ...env }, stdio: ["ignore", "pipe", "pipe"] });
const ready = child => new Promise((resolveReady, reject) => {
  const rl = createInterface({ input: child.stdout });
  const timer = setTimeout(() => reject(new Error("T03 search harness READY timeout")), 45_000);
  rl.on("line", line => { if (line.startsWith("READY ")) { clearTimeout(timer); resolveReady(line); } });
  child.once("error", reject); child.once("exit", code => { if (code !== null && code !== 0) reject(new Error(`T03 search harness exited ${code}`)); });
});
const waitHttp = async url => { for (let i = 0; i < 240; i += 1) { try { const response = await fetch(url); if (response.status < 500) return; } catch {} await new Promise(resolveWait => setTimeout(resolveWait, 100)); } throw new Error(`Shopfront not ready: ${url}`); };
const harness = start(python, [resolve(root, "integration/commerce/t06-complete-vertical-harness.py")], { PYTHONPATH: `${root}/backend:${root}`, SHOPFRONT_T06_VERTICAL_GATEWAY_PORT: gatewayPort }, root);
let vite; let browser; let logs = "";
harness.stdout.on("data", chunk => { logs += chunk.toString(); }); harness.stderr.on("data", chunk => { logs += chunk.toString(); });
try {
  const line = await ready(harness); const gateway = line.match(/gateway=(\S+)/)?.[1]; if (!gateway) throw new Error(`Malformed READY: ${line}`);
  vite = start(resolve(appDir, "node_modules/.bin/vite"), ["--host", "127.0.0.1", "--port", shopfrontPort], { VITE_API_TARGET: gateway }, appDir);
  const shopfront = `http://127.0.0.1:${shopfrontPort}`; await waitHttp(`${shopfront}/store/`);
  browser = start(process.execPath, [resolve(appDir, "acceptance/t03-search-results.playwright.mjs")], { T03_SEARCH_SHOPFRONT: shopfront, T03_SEARCH_ARTIFACT_DIR: artifact, T03_SEARCH_PLAYWRIGHT_RUNTIME: process.env.MAP_PLAYWRIGHT_MODULE || "/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright/index.mjs" }, appDir);
  let browserLogs = ""; browser.stdout.on("data", chunk => { browserLogs += chunk.toString(); process.stdout.write(chunk); }); browser.stderr.on("data", chunk => { browserLogs += chunk.toString(); process.stderr.write(chunk); });
  const result = await new Promise(resolveExit => browser.once("exit", (code, signal) => resolveExit({ code, signal })));
  writeFileSync(`${artifact}/runner.log`, `${logs}\n${browserLogs}`);
  if (result.code !== 0) throw new Error(`T03 search Playwright failed code=${result.code} signal=${result.signal}; evidence=${artifact}/evidence.json`);
  console.log(JSON.stringify({ passed: true, gateway, shopfront, evidence: `${artifact}/evidence.json` }, null, 2));
} catch (error) {
  writeFileSync(`${artifact}/harness.log`, logs);
  console.error(`${error?.stack || error}\nT03 evidence: ${artifact}`);
  process.exitCode = 1;
} finally { browser?.kill("SIGTERM"); vite?.kill("SIGTERM"); harness.kill("SIGTERM"); }
