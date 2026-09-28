import { createServer } from "node:net";
import { createInterface } from "node:readline";
import { mkdirSync, writeFileSync } from "node:fs";
import { spawn } from "node:child_process";
import { resolve } from "node:path";

const acceptanceDir = resolve(new URL(".", import.meta.url).pathname); const appDir = resolve(acceptanceDir, ".."); const root = resolve(appDir, "../../../../..");
const python = process.env.MAP_PYTHON || "/tmp/map-shop-delivery-20260910-venv/bin/python"; const artifact = process.env.T02_CART_FOCUS_ARTIFACT_DIR || "/tmp/map-t02-cart-provider-focus-20260911";
const freePort = () => new Promise((done, fail) => { const server = createServer(); server.once("error", fail); server.listen(0, "127.0.0.1", () => { const port = server.address().port; server.close(error => error ? fail(error) : done(port)); }); });
const start = (command, args, env, cwd) => spawn(command, args, { cwd, env: { ...process.env, ...env }, stdio: ["ignore", "pipe", "pipe"], detached: true }); const stop = child => { if (!child?.pid) return; try { process.kill(-child.pid, "SIGTERM"); } catch { child.kill("SIGTERM"); } };
const ready = child => new Promise((done, fail) => { const lines = createInterface({ input: child.stdout }); const timer = setTimeout(() => fail(new Error("cart focus harness READY timeout")), 45_000); lines.on("line", line => { if (line.startsWith("READY ")) { clearTimeout(timer); done(line); } }); child.once("error", fail); child.once("exit", code => { if (code !== null && code !== 0) fail(new Error(`harness exited ${code}`)); }); });
const waitHttp = async url => { for (let i = 0; i < 240; i += 1) { try { const response = await fetch(url); if (response.status < 500) return; } catch {} await new Promise(done => setTimeout(done, 100)); } throw new Error(`service not ready: ${url}`); };
mkdirSync(artifact, { recursive: true }); const shopPort = await freePort(); const harness = start(python, [resolve(root, "integration/commerce/t06-complete-vertical-harness.py")], { PYTHONPATH: `${root}/backend:${root}` }, root); let vite; let browser; let logs = "";
for (const child of [harness]) { child.stdout.on("data", chunk => { logs += chunk.toString(); }); child.stderr.on("data", chunk => { logs += chunk.toString(); }); }
try {
  const line = await ready(harness); const gateway = line.match(/gateway=(\S+)/)?.[1]; if (!gateway) throw new Error(`Malformed harness READY: ${line}`);
  vite = start(resolve(appDir, "node_modules/.bin/vite"), ["--host", "127.0.0.1", "--port", String(shopPort)], { VITE_API_TARGET: gateway }, appDir); const shopfront = `http://127.0.0.1:${shopPort}`; await waitHttp(`${shopfront}/store/`);
  browser = start(process.execPath, [resolve(acceptanceDir, "t02-cart-provider-focus.playwright.mjs")], { T02_CART_FOCUS_PLAYWRIGHT_RUNTIME: process.env.MAP_PLAYWRIGHT_MODULE || "/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright/index.mjs", T02_CART_FOCUS_SHOPFRONT_BASE: shopfront, T02_CART_FOCUS_ARTIFACT_DIR: artifact }, appDir);
  let browserLogs = ""; browser.stdout.on("data", chunk => { browserLogs += chunk.toString(); process.stdout.write(chunk); }); browser.stderr.on("data", chunk => { browserLogs += chunk.toString(); process.stderr.write(chunk); }); const result = await new Promise(done => browser.once("exit", (code, signal) => done({ code, signal })));
  writeFileSync(`${artifact}/runner.log`, `${logs}\n${browserLogs}`); if (result.code !== 0) throw new Error(`cart provider/focus acceptance failed code=${result.code} signal=${result.signal}; evidence=${artifact}`); console.log(JSON.stringify({ passed: true, gateway, shopfront, evidence: `${artifact}/evidence.json` }, null, 2));
} catch (error) { writeFileSync(`${artifact}/runner.log`, logs); console.error(`${error?.stack || error}\nCart focus evidence: ${artifact}`); process.exitCode = 1; } finally { stop(browser); stop(vite); stop(harness); }
