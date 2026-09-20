import { mkdirSync, writeFileSync } from "node:fs";
import { createInterface } from "node:readline";
import { spawn } from "node:child_process";
import net from "node:net";
import { resolve } from "node:path";

const acceptanceDir = resolve(new URL(".", import.meta.url).pathname);
const root = resolve(acceptanceDir, "../../../../..");
const python = process.env.MAP_PYTHON || "/tmp/map-shop-delivery-20260910-venv/bin/python";
const artifact = process.env.T02_EVIDENCE_DIR || `/tmp/map-t02-key-journeys-a11y-${Date.now()}`;
const freePort = () => new Promise((resolvePort, reject) => {
  const server = net.createServer();
  server.once("error", reject);
  server.listen(0, "127.0.0.1", () => {
    const address = server.address();
    const port = typeof address === "object" && address ? address.port : 0;
    server.close(() => resolvePort(String(port)));
  });
});
const gatewayPort = process.env.T02_GATEWAY_PORT || await freePort();
const shopPort = process.env.T02_SHOPFRONT_PORT || await freePort();
const erpPort = process.env.T02_ERP_PORT || await freePort();
const erpEmail = process.env.T02_ERP_EMAIL || `t02-erp-${Date.now()}@example.com`;
const erpPassword = process.env.T02_ERP_PASSWORD || "Str0ng!Passw0rd";
mkdirSync(artifact, { recursive: true });
const start = (command, args, env, cwd) => spawn(command, args, { cwd, env: { ...process.env, ...env }, stdio: ["ignore", "pipe", "pipe"] });
const ready = child => new Promise((resolveReady, reject) => {
  const lines = createInterface({ input: child.stdout });
  const timer = setTimeout(() => reject(new Error("T02 harness READY timeout")), 45_000);
  lines.on("line", line => { if (line.startsWith("READY ")) { clearTimeout(timer); resolveReady(line); } });
  child.once("error", reject); child.once("exit", code => { if (code !== null && code !== 0) reject(new Error(`T02 harness exited ${code}`)); });
});
const waitHttp = async url => { for (let i = 0; i < 240; i += 1) { try { const r = await fetch(url); if (r.status < 500) return; } catch {} await new Promise(r => setTimeout(r, 100)); } throw new Error(`T02 service not ready: ${url}`); };
const harness = start(python, [resolve(root, "MAPstore/webfront/apps/shopfront/acceptance/t06-complete-vertical-harness.py")], {
  PYTHONPATH: `${root}/backend:${root}`,
  PYTHONUNBUFFERED: "1",
  SHOPFRONT_T06_VERTICAL_GATEWAY_PORT: gatewayPort,
  SHOPFRONT_T06_VERTICAL_SHOPFRONT_PORT: shopPort,
}, root);
let shop; let erp; let browser; let logs = "";
for (const child of [harness]) { child.stdout.on("data", c => { logs += c; }); child.stderr.on("data", c => { logs += c; }); }
try {
  const gateway = `http://127.0.0.1:${gatewayPort}`;
  await waitHttp(`${gateway}/healthz`);
  console.log(`T02 isolated gateway ready at ${gateway}`);
  const shopDir = resolve(root, "MAPstore/webfront/apps/shopfront");
  const erpDir = resolve(root, "MAPstore/webfront/apps/erp");
  shop = start(resolve(shopDir, "node_modules/.bin/vite"), ["--host", "127.0.0.1", "--port", shopPort, "--strictPort"], { VITE_API_TARGET: gateway }, shopDir);
  erp = start(resolve(erpDir, "node_modules/.bin/vite"), ["--host", "127.0.0.1", "--port", erpPort, "--strictPort"], { VITE_API_TARGET: gateway }, erpDir);
  for (const child of [shop, erp]) { child.stdout.on("data", c => { logs += c; }); child.stderr.on("data", c => { logs += c; }); }
  const shopBase = `http://127.0.0.1:${shopPort}`;
  const erpBase = `http://127.0.0.1:${erpPort}`;
  await waitHttp(`${shopBase}/store/`); await waitHttp(`${erpBase}/login`);
  const runtime = process.env.T02_PLAYWRIGHT_RUNTIME || process.env.MAP_PLAYWRIGHT_MODULE || "/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright/index.mjs";
  browser = start(process.execPath, [resolve(acceptanceDir, "t02-key-journeys-a11y.playwright.mjs")], {
    T02_PLAYWRIGHT_RUNTIME: runtime, T02_SHOPFRONT_BASE: shopBase, T02_ERP_BASE: erpBase, T02_EVIDENCE_DIR: artifact,
    T02_ERP_EMAIL: erpEmail, T02_ERP_PASSWORD: erpPassword, T02_ERP_BOOTSTRAP: "register", T02_ERP_ONLY: process.env.T02_ERP_ONLY ?? "0",
  }, acceptanceDir);
  let testLogs = ""; browser.stdout.on("data", c => { testLogs += c; process.stdout.write(c); }); browser.stderr.on("data", c => { testLogs += c; process.stderr.write(c); });
  const result = await new Promise(resolveResult => browser.once("exit", (code, signal) => resolveResult({ code, signal })));
  writeFileSync(`${artifact}/runner.log`, `${logs}\n${testLogs}`);
  if (result.code !== 0) throw new Error(`T02 key journey acceptance failed code=${result.code} signal=${result.signal}; evidence=${artifact}`);
  console.log(JSON.stringify({ passed: true, gateway, shopfront: shopBase, erp: erpBase, evidence: `${artifact}/evidence.json` }, null, 2));
} catch (error) { writeFileSync(`${artifact}/runner.log`, logs); console.error(`${error?.stack || error}\nT02 evidence: ${artifact}`); process.exitCode = 1; }
finally { browser?.kill("SIGTERM"); shop?.kill("SIGTERM"); erp?.kill("SIGTERM"); harness.kill("SIGTERM"); }
