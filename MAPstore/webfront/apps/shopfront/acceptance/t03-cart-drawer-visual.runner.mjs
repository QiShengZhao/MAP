import { createInterface } from "node:readline";
import { spawn } from "node:child_process";
import { createServer } from "node:net";
import { mkdirSync, writeFileSync } from "node:fs";
import { resolve } from "node:path";

const appDir = resolve(new URL(".", import.meta.url).pathname, "..");
const root = resolve(appDir, "../../../../..");
const python = process.env.MAP_PYTHON || "/tmp/map-shop-delivery-20260910-venv/bin/python";
const artifact = process.env.T03_CART_DRAWER_ARTIFACT_DIR || `/tmp/map-t03-cart-drawer-visual-${Date.now()}`;
mkdirSync(artifact, { recursive: true });
const freePort = () => new Promise((resolvePort, reject) => { const server = createServer(); server.once("error", reject); server.listen(0, "127.0.0.1", () => { const address = server.address(); const port = typeof address === "object" && address ? address.port : 0; server.close(error => error ? reject(error) : resolvePort(port)); }); });
const start = (command, args, env, cwd) => spawn(command, args, { cwd, env: { ...process.env, ...env }, stdio: ["ignore", "pipe", "pipe"], detached: true });
const stop = child => { if (!child?.pid) return; try { process.kill(-child.pid, "SIGTERM"); } catch { child.kill("SIGTERM"); } };
const ready = child => new Promise((resolveReady, reject) => { const rl = createInterface({ input: child.stdout }); const timer = setTimeout(() => reject(new Error("T03 cart drawer harness READY timeout")), 30_000); rl.on("line", line => { if (line.startsWith("READY ")) { clearTimeout(timer); resolveReady(line); } }); child.once("error", reject); child.once("exit", code => { if (code !== null && code !== 0) reject(new Error(`harness exited ${code}`)); }); });
const waitHttp = async url => { for (let attempt = 0; attempt < 160; attempt += 1) { try { const response = await fetch(url); if (response.status < 500) return; } catch {} await new Promise(resolveWait => setTimeout(resolveWait, 100)); } throw new Error(`Shopfront not ready: ${url}`); };

const shopfrontPort = await freePort();
const harness = start(python, [resolve(root, "integration/commerce/t06-complete-vertical-harness.py")], { PYTHONPATH: `${root}/backend:${root}`, SHOPFRONT_T06_VERTICAL_SHOPFRONT_PORT: String(shopfrontPort) }, root);
let vite; let browser; let harnessLogs = "";
harness.stdout.on("data", chunk => { harnessLogs += chunk.toString(); });
harness.stderr.on("data", chunk => { harnessLogs += chunk.toString(); });
try {
  const line = await ready(harness);
  const gateway = line.match(/gateway=(\S+)/)?.[1];
  if (!gateway) throw new Error(`Malformed READY: ${line}`);
  vite = start(resolve(appDir, "node_modules/.bin/vite"), ["--host", "127.0.0.1", "--port", String(shopfrontPort)], { VITE_API_TARGET: gateway }, appDir);
  const shopfront = `http://127.0.0.1:${shopfrontPort}`;
  await waitHttp(`${shopfront}/store/`);
  browser = start(process.execPath, [resolve(appDir, "acceptance/t03-cart-drawer-visual.playwright.mjs")], { T03_CART_DRAWER_SHOPFRONT_BASE: shopfront, T03_CART_DRAWER_ARTIFACT_DIR: artifact, T03_CART_DRAWER_PLAYWRIGHT_RUNTIME: process.env.MAP_PLAYWRIGHT_MODULE || "/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright/index.mjs" }, appDir);
  let logs = "";
  browser.stdout.on("data", chunk => { logs += chunk.toString(); process.stdout.write(chunk); });
  browser.stderr.on("data", chunk => { logs += chunk.toString(); process.stderr.write(chunk); });
  const result = await new Promise(resolveResult => browser.once("exit", (code, signal) => resolveResult({ code, signal })));
  writeFileSync(`${artifact}/runner.log`, `${harnessLogs}\n${logs}`);
  if (result.code !== 0) throw new Error(`T03 cart drawer visual failed code=${result.code} signal=${result.signal}; evidence=${artifact}`);
  console.log(JSON.stringify({ passed: true, gateway, shopfront, evidence: `${artifact}/evidence.json` }, null, 2));
} catch (error) {
  writeFileSync(`${artifact}/harness.log`, harnessLogs);
  console.error(`${error?.stack || error}\nT03 cart drawer evidence: ${artifact}`);
  process.exitCode = 1;
} finally {
  stop(browser); stop(vite); stop(harness);
}
