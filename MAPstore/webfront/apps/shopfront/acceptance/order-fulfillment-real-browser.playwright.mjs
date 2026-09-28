import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import { mkdirSync, writeFileSync } from "node:fs";
import { spawn, spawnSync } from "node:child_process";
import { dirname, resolve } from "node:path";

import { chromium, request } from "/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright/index.mjs";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "../../../../..");
const appDir = resolve(root, "MAPstore/webfront/apps/shopfront");
const python = process.env.MAP_PYTHON || "/tmp/map-shop-delivery-20260910-venv/bin/python";
const gatewayPort = process.env.SHOPFRONT_ORDER_FULFILLMENT_GATEWAY_PORT || "8817";
const shopfrontPort = process.env.SHOPFRONT_ORDER_FULFILLMENT_SHOPFRONT_PORT || "5817";
const artifactDir = process.env.SHOPFRONT_ORDER_FULFILLMENT_ARTIFACT_DIR || `/private/tmp/map-order-fulfillment-${Date.now()}`;
mkdirSync(artifactDir, { recursive: true });
const processLog = resolve(artifactDir, "process.log");
writeFileSync(processLog, "");

function start(command, args, env, cwd) {
  const child = spawn(command, args, { cwd, env: { ...process.env, ...env }, stdio: ["ignore", "pipe", "pipe"] });
  let logs = "";
  for (const stream of [child.stdout, child.stderr]) stream.on("data", chunk => { const value = chunk.toString(); logs += value; writeFileSync(processLog, value, { flag: "a" }); });
  return { child, get logs() { return logs; } };
}

function waitForReady(info) {
  return new Promise((resolveReady, reject) => {
    let buffer = "";
    const timer = setTimeout(() => reject(new Error("Order fulfillment harness READY timeout")), 30_000);
    info.child.stdout.on("data", chunk => {
      buffer += chunk.toString();
      for (const line of buffer.split("\n").slice(0, -1)) if (line.startsWith("READY ")) { clearTimeout(timer); resolveReady(Object.fromEntries(line.slice(6).split(" ").map(pair => pair.split("=", 2)))); }
      buffer = buffer.split("\n").at(-1) || "";
    });
    info.child.once("error", reject);
    info.child.once("exit", code => { if (code !== null && code !== 0) reject(new Error(`Order fulfillment harness exited ${code}`)); });
  });
}

async function waitForHttp(url) {
  for (let attempt = 0; attempt < 150; attempt += 1) {
    try { const response = await fetch(url); if (response.status < 500) return; } catch {}
    await new Promise(resolveWait => setTimeout(resolveWait, 100));
  }
  throw new Error(`service health timeout: ${url}`);
}

const harness = start(python, [resolve(root, "integration/commerce/order-refund-harness.py")], { PYTHONPATH: `${root}/backend:${root}` }, root);
let vite;
let browser;
const evidence = { states: [], packages: [], api: {}, console: [], runtime: [], artifact_dir: artifactDir, boundary: "real Order projection; no mock, route interception, deployment, or payment" };
try {
  const ready = await waitForReady(harness);
  const gateway = `http://127.0.0.1:${gatewayPort}`;
  const shopfront = `http://127.0.0.1:${shopfrontPort}`;
  vite = start(resolve(appDir, "node_modules/.bin/vite"), ["--host", "127.0.0.1", "--port", shopfrontPort], { VITE_API_TARGET: gateway }, appDir);
  await waitForHttp(`${shopfront}/store/`);
  const fixture = spawnSync(python, [resolve(appDir, "acceptance/order-fulfillment-fixture.py"), ready.sqlite, ready.verified, ready.mismatch, ready.rejected], { cwd: root, env: { ...process.env, PYTHONPATH: `${root}/backend:${root}` }, encoding: "utf8" });
  if (fixture.status !== 0) throw new Error(`fulfillment fixture failed: ${fixture.stderr}`);
  evidence.fixture = JSON.parse(fixture.stdout);
  browser = await chromium.launch({ channel: "chrome", headless: true, timeout: 20_000 });
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
  await context.addInitScript(() => localStorage.setItem("mapshop_lang", "en"));
  const page = await context.newPage();
  page.on("console", message => evidence.console.push({ type: message.type(), text: message.text() }));
  page.on("pageerror", error => evidence.runtime.push(String(error?.stack || error)));
  await page.goto(`${shopfront}/store/account`);
  await page.locator("#account-email").fill(ready.buyer);
  await page.locator("#account-password").fill(ready.password);
  const loginResponse = page.waitForResponse(response => new URL(response.url()).pathname === "/v1/auth/login" && response.request().method() === "POST");
  await page.getByRole("button", { name: "Sign in", exact: true }).last().click();
  assert.equal((await loginResponse).status(), 200);

  async function open(orderId) {
    const response = page.waitForResponse(candidate => new URL(candidate.url()).pathname === `/v1/shop/orders/${orderId}` && candidate.request().method() === "GET");
    await page.goto(`${shopfront}/store/orders/${encodeURIComponent(orderId)}`);
    const result = await response;
    evidence.api[orderId] = result.status();
    return result;
  }
  await open(ready.verified);
  await page.getByTestId("order-shipment").first().waitFor();
  const packages = page.getByTestId("order-shipment");
  assert.equal(await packages.count(), 3);
  assert.equal(await page.locator('[data-shipment-status="shipped"]').count(), 1);
  assert.equal(await page.locator('[data-shipment-status="delivered"]').count(), 1);
  assert.equal(await page.locator('[data-shipment-status="exception"]').count(), 1);
  assert.equal(await page.locator('[data-tracking-present="false"]').count(), 1);
  assert.equal(await page.getByTestId("shipment-exception").count(), 1);
  assert.equal(await page.getByTestId("shipment-events").count(), 3);
  evidence.states.push("partial-shipment-partial-delivery-exception-no-tracking");
  evidence.packages.push(await packages.allTextContents());

  await page.setViewportSize({ width: 390, height: 844 });
  const mobile = await page.evaluate(() => ({ width: innerWidth, scrollWidth: document.documentElement.scrollWidth }));
  assert(mobile.scrollWidth <= mobile.width, `390px order detail overflow: ${JSON.stringify(mobile)}`);
  evidence.states.push("mobile-390");
  await page.setViewportSize({ width: 1440, height: 1000 });

  await open(ready.mismatch);
  assert.equal(await page.getByTestId("order-shipment").count(), 2);
  assert.equal(await page.locator('[data-shipment-status="delivered"]').count(), 2);
  evidence.states.push("all-delivered");
  await open(ready.rejected);
  assert.equal(await page.getByTestId("order-shipment").count(), 0);
  assert(await page.getByText("No shipment has been recorded yet.", { exact: true }).isVisible());
  evidence.states.push("not-shipped");

  const api = await request.newContext({ baseURL: gateway });
  const otherLogin = await api.post("/v1/auth/login", { data: { email: ready.other, password: ready.password } });
  assert.equal(otherLogin.status(), 200);
  const other = await otherLogin.json();
  const forbidden = await api.get(`/v1/shop/orders/${ready.verified}`, { headers: { Authorization: `Bearer ${other.access_token}` } });
  assert.equal(forbidden.status(), 404);
  evidence.cross_buyer = { status: forbidden.status() };
  await api.dispose();
  await context.close();
  evidence.passed = true;
  writeFileSync(resolve(artifactDir, "evidence.json"), JSON.stringify(evidence, null, 2));
  console.log(JSON.stringify({ passed: true, gateway, shopfront, evidence: artifactDir }, null, 2));
} catch (error) {
  evidence.error = String(error?.stack || error);
  writeFileSync(resolve(artifactDir, "evidence.json"), JSON.stringify(evidence, null, 2));
  console.error(`${error?.stack || error}\nEvidence: ${artifactDir}`);
  process.exitCode = 1;
} finally {
  await browser?.close().catch(() => {});
  vite?.child.kill("SIGTERM");
  harness.child.kill("SIGTERM");
}
