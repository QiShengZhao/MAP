import { mkdirSync, writeFileSync } from "node:fs";
import { spawn } from "node:child_process";
import { createServer } from "node:net";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "../../../../../"); const appDir = resolve(root, "MAPstore/webfront/apps/shopfront");
const output = process.env.T03_SUPPORT_ARTIFACT_DIR || `/tmp/map-t03-support-floating-layout-${Date.now()}`; const python = process.env.T03_SUPPORT_PYTHON || "/tmp/map-shop-delivery-20260910-venv/bin/python"; mkdirSync(output, { recursive: true });
const freePort = () => new Promise((resolvePort, reject) => { const server = createServer(); server.listen(0, "127.0.0.1", () => { const port = server.address().port; server.close(() => resolvePort(port)); }); server.on("error", reject); });
const start = (command, args, env, cwd) => spawn(command, args, { cwd, env: { ...process.env, ...env }, stdio: ["ignore", "pipe", "pipe"], detached: true }); const stop = child => { if (!child?.pid) return; try { process.kill(-child.pid, "SIGTERM"); } catch { child.kill("SIGTERM"); } };
const waitHttp = async url => { for (let i = 0; i < 120; i += 1) { try { const response = await fetch(url); if (response.ok) return; } catch {} await new Promise(resolveWait => setTimeout(resolveWait, 250)); } throw new Error(`Timed out waiting for ${url}`); };
const shopPort = await freePort(); let harness; let vite; let browser; let logs = "";
try {
  harness = start(python, [resolve(root, "integration/commerce/t06-complete-vertical-harness.py")], { PYTHONPATH: `${root}/backend:${root}`, SHOPFRONT_T06_VERTICAL_SHOPFRONT_PORT: String(shopPort) }, root);
  const ready = await new Promise((resolveReady, reject) => { const timer = setTimeout(() => reject(new Error("Timed out waiting for isolated API")), 30_000); harness.stdout.on("data", chunk => { logs += chunk; const line = String(chunk).split("\n").find(value => value.includes("READY")); if (line) { clearTimeout(timer); resolveReady(line); } }); harness.stderr.on("data", chunk => { logs += chunk; }); harness.once("exit", code => { clearTimeout(timer); reject(new Error(`isolated API exited before READY: ${code}`)); }); });
  const gateway = ready.match(/gateway=(\S+)/)?.[1]; if (!gateway) throw new Error(`Malformed READY line: ${ready}`);
  vite = start(resolve(appDir, "node_modules/.bin/vite"), ["--host", "127.0.0.1", "--port", String(shopPort)], { VITE_API_TARGET: gateway }, appDir); const shopfront = `http://127.0.0.1:${shopPort}`; await waitHttp(`${shopfront}/store/`);
  browser = start(process.execPath, [resolve(appDir, "acceptance/t03-support-floating-layout.playwright.mjs")], { T03_SUPPORT_PLAYWRIGHT_RUNTIME: process.env.MAP_PLAYWRIGHT_MODULE || "/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright/index.mjs", T03_SUPPORT_SHOPFRONT_BASE: shopfront, T03_SUPPORT_ARTIFACT_DIR: output }, appDir);
  const result = await new Promise(resolveResult => { browser.stdout.on("data", chunk => { logs += chunk; process.stdout.write(chunk); }); browser.stderr.on("data", chunk => { logs += chunk; process.stderr.write(chunk); }); browser.once("exit", (code, signal) => resolveResult({ code, signal })); }); writeFileSync(`${output}/runner.log`, logs); if (result.code !== 0) throw new Error(`Playwright failed code=${result.code} signal=${result.signal}; evidence=${output}`); console.log(JSON.stringify({ passed: true, gateway, shopfront, evidence: `${output}/evidence.json` }, null, 2));
} catch (error) { writeFileSync(`${output}/runner.log`, logs); console.error(`${error?.stack || error}\nT03 support evidence: ${output}`); process.exitCode = 1; } finally { stop(browser); stop(vite); stop(harness); }
