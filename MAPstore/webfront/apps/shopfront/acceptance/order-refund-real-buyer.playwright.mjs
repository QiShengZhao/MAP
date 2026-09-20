import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { createRequire } from "node:module";
import { PORTS, PASSWORD, assertReady, pagePath } from "./order-refund-fixtures.mjs";

const require = createRequire(import.meta.url);
const { chromium, request } = require(process.env.MAP_PLAYWRIGHT_MODULE || "/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright");
const root = new URL("../../../../../", import.meta.url).pathname;
const python = process.env.MAP_PYTHON || "/tmp/map-shop-delivery-20260910-venv/bin/python";
const gateway = `http://127.0.0.1:${PORTS.gateway}`;
const shopfront = `http://127.0.0.1:${PORTS.shopfront}`;

function start(command, args, env, cwd = root) {
  const child = spawn(command, args, { cwd, env: { ...process.env, ...env }, stdio: ["ignore", "pipe", "pipe"] });
  let buffer = "";
  let errors = "";
  const ready = new Promise((resolve, reject) => {
    child.stdout.on("data", chunk => { buffer += chunk; const line = buffer.split("\n").shift(); if (line?.startsWith("READY ")) resolve(assertReady(line)); buffer = buffer.slice(buffer.indexOf("\n") + 1); });
    child.stderr.on("data", chunk => { errors += chunk.toString(); });
    child.on("error", reject);
    child.on("exit", code => { if (!child.killed && code !== null && code !== 0) reject(new Error(`${command} exited ${code}: ${errors}`)); });
  });
  return { child, ready };
}
const harness = start(python, ["MAPstore/webfront/apps/shopfront/acceptance/order-refund-harness.py"], { PYTHONPATH: "backend:." });
const vite = start(`${root}/MAPstore/webfront/apps/shopfront/node_modules/.bin/vite`, ["--host", "127.0.0.1", "--port", String(PORTS.shopfront)], { VITE_API_TARGET: gateway }, `${root}/MAPstore/webfront/apps/shopfront`);
const stop = child => { child.kill("SIGTERM"); };
async function waitForHttp(url) {
  for (let i = 0; i < 120; i++) {
    try { const response = await fetch(url); if (response.status < 500) return; } catch {}
    await new Promise(resolve => setTimeout(resolve, 100));
  }
  throw new Error(`server did not become ready: ${url}`);
}

try {
  const fixture = await harness.ready;
  await waitForHttp(`${shopfront}/store/`);
  const browser = await chromium.launch({ channel: "chrome", headless: true });
  const context = await browser.newContext();
  await context.addInitScript(() => localStorage.setItem("mapshop_lang", "en"));
  const page = await context.newPage();
  await page.goto(`${shopfront}/store/account`);
  await page.locator("#account-email").fill(fixture.buyer);
  await page.locator("#account-password").fill(fixture.password || PASSWORD);
  const loginResponse = page.waitForResponse(r => new URL(r.url()).pathname === "/v1/auth/login" && r.request().method() === "POST");
  await page.getByRole("button", { name: "Sign in", exact: true }).last().click();
  assert.equal((await loginResponse).status(), 200);

  async function open(id) {
    const response = page.waitForResponse(r => new URL(r.url()).pathname === `/v1/shop/orders/${id}` && r.request().method() === "GET");
    await page.goto(`${shopfront}${pagePath(id)}`); await response;
    await page.getByTestId("refund-summary").waitFor();
  }
  await open(fixture.no_receipt);
  let values = await page.getByTestId("refund-summary").locator("dd").allTextContents();
  assert.match(values[1], /25\.00/); assert.match(values[2], /No successful refund receipt|No receipt|Awaiting/); assert.doesNotMatch(values[2], /confirmed/i);
  assert.equal(await page.getByTestId("refund-request-status").getAttribute("data-status"), "approved");
  assert(await page.getByRole("button", { name: "Request refund", exact: true }).isVisible());
  assert(await page.getByRole("button", { name: "Request return", exact: true }).isVisible());

  await page.setViewportSize({ width: 390, height: 844 });
  const mobileLayout = await page.evaluate(() => ({ innerWidth: window.innerWidth, scrollWidth: document.documentElement.scrollWidth }));
  assert(mobileLayout.scrollWidth <= mobileLayout.innerWidth, `mobile page overflows: ${JSON.stringify(mobileLayout)}`);
  for (const locator of [page.getByTestId("refund-summary"), page.getByTestId("refund-request-status"), page.getByRole("button", { name: "Request refund", exact: true }), page.getByRole("button", { name: "Request return", exact: true })]) {
    const box = await locator.boundingBox();
    assert(box && box.x >= 0 && box.x + box.width <= 390, `mobile element overflows viewport: ${JSON.stringify(box)}`);
  }
  assert.match(await page.getByTestId("refund-request-status").textContent(), /approved/);
  assert.match((await page.getByTestId("refund-summary").locator("dd").nth(1).textContent()) || "", /25\.00/);
  await page.setViewportSize({ width: 1440, height: 1000 });

  await page.route("**/refund-request**", async route => route.abort());
  await page.getByRole("button", { name: "Request refund", exact: true }).click();
  await page.getByRole("alert").waitFor();
  assert(await page.getByRole("button", { name: "Request refund", exact: true }).isEnabled());
  await page.unroute("**/refund-request**");

  await open(fixture.verified);
  values = await page.getByTestId("refund-summary").locator("dd").allTextContents();
  assert.match(values[1], /40\.00/); assert.match(values[2], /Confirmed refunded amount.*15\.00/);
  assert.notEqual(values[1], values[2]);
  assert.equal(await page.getByTestId("refund-request-status").getAttribute("data-status"), "approved");

  await open(fixture.mismatch);
  const mismatchText = await page.getByTestId("refund-summary").textContent();
  assert.match(mismatchText, /Awaiting payment provider confirmation|No successful refund receipt/);
  assert.doesNotMatch(mismatchText, /Payment provider confirmed|EUR|€|9\.99/);

  await open(fixture.rejected);
  assert.equal(await page.getByTestId("refund-request-status").getAttribute("data-status"), "rejected");
  assert(await page.getByRole("button", { name: "Request refund", exact: true }).isVisible());

  const api = await request.newContext({ baseURL: gateway });
  const otherLogin = await api.post("/v1/auth/login", { data: { email: fixture.other, password: fixture.password || PASSWORD } });
  assert.equal(otherLogin.status(), 200); const other = await otherLogin.json();
  const forbidden = await api.get(`/v1/shop/orders/${fixture.verified}`, { headers: { Authorization: `Bearer ${other.access_token}` } });
  assert.equal(forbidden.status(), 404);
  await api.dispose(); await context.close(); await browser.close();
  console.log(JSON.stringify({ passed: true, gateway, shopfront, order_ids: { no_receipt: fixture.no_receipt, verified: fixture.verified, mismatch: fixture.mismatch, rejected: fixture.rejected }, boundary: "provider receipts are isolated database facts; no payment or external messaging" }));
} finally { stop(vite.child); stop(harness.child); }
