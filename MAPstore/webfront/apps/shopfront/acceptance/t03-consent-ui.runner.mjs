import http from "node:http";
import net from "node:net";
import { mkdirSync, writeFileSync } from "node:fs";
import { createInterface } from "node:readline";
import { spawn } from "node:child_process";
import { resolve } from "node:path";

const appDir = resolve(new URL(".", import.meta.url).pathname, "..");
const root = resolve(appDir, "../../../../");
const python = process.env.MAP_PYTHON || "/tmp/map-shop-delivery-20260910-venv/bin/python";
const artifact = process.env.T03_CONSENT_ARTIFACT_DIR || `/tmp/map-t03-consent-ui-${Date.now()}`;
mkdirSync(artifact, { recursive: true });
const freePort = () => new Promise((resolvePort, reject) => {
  const probe = net.createServer();
  probe.once("error", reject);
  probe.listen(0, "127.0.0.1", () => {
    const address = probe.address();
    probe.close(() => resolvePort(typeof address === "object" && address ? address.port : 0));
  });
});
const start = (command, args, env, cwd) => spawn(command, args, { cwd, env: { ...process.env, ...env }, stdio: ["ignore", "pipe", "pipe"] });
const ready = child => new Promise((resolveReady, reject) => {
  const rl = createInterface({ input: child.stdout });
  const timer = setTimeout(() => reject(new Error("T03 consent harness READY timeout")), 45_000);
  rl.on("line", line => { if (line.startsWith("READY ")) { clearTimeout(timer); resolveReady(line); } });
  child.once("error", reject); child.once("exit", code => { if (code !== null && code !== 0) reject(new Error(`T03 consent harness exited ${code}`)); });
});
const waitHttp = async url => { for (let i = 0; i < 240; i += 1) { try { const response = await fetch(url); if (response.status < 500) return; } catch {} await new Promise(resolveWait => setTimeout(resolveWait, 100)); } throw new Error(`Shopfront not ready: ${url}`); };
const gatewayPort = await freePort();
const orderPort = await freePort();
const vitePort = await freePort();
const shopfrontPort = await freePort();
const harness = start(python, [resolve(root, "integration/legacy/backend_tests/t16_content_order_attribution_local_harness.py")], { PYTHONPATH: `${root}/backend:${root}`, T16_ATTRIBUTION_GATEWAY_PORT: String(gatewayPort), T16_ATTRIBUTION_ORDER_PORT: String(orderPort) }, root);
let vite; let browser; let logs = ""; let proxy;
harness.stdout.on("data", chunk => { logs += chunk.toString(); }); harness.stderr.on("data", chunk => { logs += chunk.toString(); });
try {
  const line = await ready(harness); const gateway = line.match(/gateway=(\S+)/)?.[1]; if (!gateway) throw new Error(`Malformed READY: ${line}`);
  vite = start(resolve(appDir, "node_modules/.bin/vite"), ["--host", "127.0.0.1", "--port", String(vitePort)], { VITE_API_TARGET: gateway }, appDir);
  const shopfront = `http://127.0.0.1:${shopfrontPort}`;
  proxy = http.createServer((request, response) => {
    const isApi = /^\/(?:v1|internal|healthz)(?:\/|$)/.test(request.url || "");
    const targetPort = isApi ? gatewayPort : vitePort;
    const headers = { ...request.headers, host: `127.0.0.1:${targetPort}` };
    if (isApi) {
      // The isolated harness registers 5837 as its trusted browser origin.
      // This is a transparent test reverse proxy; it never changes business
      // payloads or returns a synthetic API response.
      headers.origin = "http://127.0.0.1:5837";
      headers.referer = "http://127.0.0.1:5837/store/";
    }
    const upstream = http.request({ hostname: "127.0.0.1", port: targetPort, path: request.url, method: request.method, headers }, upstreamResponse => {
      response.writeHead(upstreamResponse.statusCode || 502, upstreamResponse.headers);
      upstreamResponse.pipe(response);
    });
    upstream.on("error", error => { if (!response.headersSent) response.writeHead(502, { "content-type": "text/plain" }); response.end(String(error.message)); });
    request.pipe(upstream);
  });
  await new Promise((resolveProxy, rejectProxy) => { proxy.once("error", rejectProxy); proxy.listen(shopfrontPort, "127.0.0.1", resolveProxy); });
  await waitHttp(`${shopfront}/store/`);
  browser = start(process.execPath, [resolve(appDir, "acceptance/t03-consent-ui.playwright.mjs")], { T03_CONSENT_SHOPFRONT: shopfront, T03_CONSENT_PORTS: JSON.stringify({ gateway: gatewayPort, order: orderPort, vite: vitePort, browser: shopfrontPort }), T03_CONSENT_ARTIFACT_DIR: artifact, T03_CONSENT_PLAYWRIGHT_RUNTIME: process.env.MAP_PLAYWRIGHT_MODULE || "/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright/index.mjs" }, appDir);
  let browserLogs = ""; browser.stdout.on("data", chunk => { browserLogs += chunk.toString(); process.stdout.write(chunk); }); browser.stderr.on("data", chunk => { browserLogs += chunk.toString(); process.stderr.write(chunk); });
  const result = await new Promise(resolveExit => browser.once("exit", (code, signal) => resolveExit({ code, signal })));
  writeFileSync(`${artifact}/runner.log`, `${logs}\n${browserLogs}`); if (result.code !== 0) throw new Error(`T03 consent Playwright failed code=${result.code} signal=${result.signal}; evidence=${artifact}/evidence.json`);
  console.log(JSON.stringify({ passed: true, shopfront, ports: { gateway: gatewayPort, order: orderPort, vite: vitePort, browser: shopfrontPort }, evidence: `${artifact}/evidence.json` }, null, 2));
} catch (error) { writeFileSync(`${artifact}/harness.log`, logs); console.error(`${error?.stack || error}\nT03 evidence: ${artifact}`); process.exitCode = 1; }
finally { browser?.kill("SIGTERM"); vite?.kill("SIGTERM"); harness.kill("SIGTERM"); await new Promise(resolveClose => proxy?.close(() => resolveClose()) ?? resolveClose()); }
