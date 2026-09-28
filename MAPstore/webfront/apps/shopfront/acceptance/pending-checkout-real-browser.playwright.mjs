import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import { mkdirSync, writeFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { spawnSync } from "node:child_process";

import { chromium } from "/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright/index.mjs";
const base = process.env.SHOPFRONT_T13_BASE;
const dbRoot = process.env.MAP_STOREFRONT_ACCEPTANCE_DIR;
const python = process.env.SHOPFRONT_T13_PYTHON || "/tmp/map-shop-delivery-20260910-venv/bin/python";
if (!base || !dbRoot) throw new Error("Set SHOPFRONT_T13_BASE and MAP_STOREFRONT_ACCEPTANCE_DIR for the existing isolated service");
const origin = base.replace(/\/$/, "");
const acceptanceDir = dirname(fileURLToPath(import.meta.url));
const artifactDir = process.env.SHOPFRONT_T13_ARTIFACT_DIR || `/tmp/map-t13-pending-checkout-real-browser-${Date.now()}`;
mkdirSync(artifactDir, { recursive: true });
const evidence = { base, order_no: "", lookup: [], states: [], network: [], diagnostics: [], console: [], runtime: [], artifact_dir: artifactDir, boundary: "real Order lookup only; no response substitution, payment, or charge" };
const fixtureResult = spawnSync(python, [resolve(acceptanceDir, "../../../../../integration/commerce/pending-checkout-fixture.py")], { env: process.env, encoding: "utf8", stdio: ["ignore", "pipe", "inherit"] });
if (fixtureResult.status !== 0) throw new Error("T13 pending order fixture failed");
const fixture = JSON.parse(fixtureResult.stdout);
const statusHelper = resolve(acceptanceDir, "pending-checkout-status-fixture.py");
let browser;
let context;
try {
  if (process.env.SHOPFRONT_T13_CDP_URL) {
    browser = await chromium.connectOverCDP(process.env.SHOPFRONT_T13_CDP_URL, { timeout: 20_000 });
    context = browser.contexts()[0];
  } else {
    try {
      browser = await chromium.launch({ channel: "chrome", headless: true, timeout: 20_000, ignoreDefaultArgs: ["--no-startup-window"] });
    } catch (error) {
      writeFileSync(`${artifactDir}/playwright-launch-error.txt`, String(error));
    }
  }
  if (browser && !context) {
    context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
  } else if (!context) {
    try {
      context = await chromium.launchPersistentContext(resolve(artifactDir, "chrome-profile"), {
        channel: "chrome",
        headless: true,
        timeout: 20_000,
        ignoreDefaultArgs: ["--no-startup-window"],
        viewport: { width: 1440, height: 1000 },
      });
    } catch (error) {
      writeFileSync(`${artifactDir}/playwright-launch-error.txt`, `${error}\n` , { flag: "a" });
      browser = await chromium.launch({
        channel: "chrome",
        headless: true,
        timeout: 20_000,
        ignoreDefaultArgs: true,
        args: ["--headless=new", "--no-sandbox", "--disable-gpu", "--disable-software-rasterizer", "--remote-debugging-pipe", `--user-data-dir=${resolve(artifactDir, "chrome-minimal-profile")}`],
      });
      context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
    }
  }
  await context.addInitScript(() => localStorage.setItem("mapshop_lang", "en"));
  const readyResponse = await context.request.get(`${origin}/store/cart`, { timeout: 30_000 });
  if (readyResponse.status() >= 500) throw new Error(`shopfront service was not ready before navigation: HTTP ${readyResponse.status()}`);
  const page = await context.newPage();
  page.on("console", message => evidence.console.push({ type: message.type(), text: message.text(), location: message.location() }));
  page.on("pageerror", error => evidence.runtime.push({ type: "pageerror", message: String(error?.stack || error) }));
  // Establish a real Shopfront origin before the client-state fixture touches localStorage.
const checkoutUrl = `${origin}/store/checkout?group=${encodeURIComponent(JSON.stringify([fixture.shop, fixture.currency]))}`;
const cartItem = { id: "", productId: fixture.product_id, name: "T13 Real Pending Product", price_cents: 4200, currency: fixture.currency, qty: 1, shop: fixture.shop };
await context.addInitScript(({ fixture, cartItem }) => {
  if (localStorage.getItem("t13-pending-bootstrap") === "1") return;
  localStorage.setItem("mapshop_cart", JSON.stringify([cartItem]));
  localStorage.setItem("mapshop_shopping_v1", JSON.stringify({ version: 1, country: "US", recent: [], searches: [] }));
  localStorage.setItem("mapshop_pending_checkout_v2", JSON.stringify({ version: 2, idempotency_key: `t13-browser-${fixture.order_no}`, order_no: fixture.order_no, destination_country: "US", items: [{ product_id: fixture.product_id, qty: 1, currency: fixture.currency, shop: fixture.shop }] }));
  localStorage.setItem("mapshop_guest_orders", JSON.stringify([{ order_no: fixture.order_no, token: fixture.token, saved_at: new Date().toISOString() }]));
  localStorage.setItem("t13-pending-bootstrap", "1");
}, { fixture, cartItem });
  await page.goto(`${origin}/store/`, { waitUntil: "domcontentloaded", timeout: 30_000 });
const setClientState = async (token) => {
  await page.evaluate(({ fixture, token, cartItem }) => {
    localStorage.setItem("mapshop_cart", JSON.stringify([cartItem]));
    localStorage.setItem("mapshop_shopping_v1", JSON.stringify({ version: 1, country: "US", recent: [], searches: [] }));
    localStorage.setItem("mapshop_pending_checkout_v2", JSON.stringify({ version: 2, idempotency_key: `t13-browser-${fixture.order_no}`, order_no: fixture.order_no, destination_country: "US", items: [{ product_id: fixture.product_id, qty: 1, currency: fixture.currency, shop: fixture.shop }] }));
    localStorage.setItem("mapshop_guest_orders", JSON.stringify([{ order_no: fixture.order_no, token, saved_at: Date.now() }]));
  }, { fixture, token, cartItem });
  await page.reload({ waitUntil: "domcontentloaded", timeout: 30_000 });
};
const orderLookup = () => page.waitForResponse(response => {
  try { return new URL(response.url()).pathname === "/v1/shop/guest/orders/lookup"; } catch { return false; }
});
const waitPending = async () => {
  await page.getByRole("heading", { name: "Checkout", exact: true }).waitFor();
  await page.locator('[data-status="payment-pending"]').waitFor();
  assert.equal(await page.getByRole("heading", { name: /Order placed/i }).count(), 0, "pending payment must not show success");
  assert.equal(await page.getByRole("button", { name: "Place order" }).isDisabled(), true, "pending payment must block a second order");
  const saved = await page.evaluate(() => JSON.parse(localStorage.getItem("mapshop_cart") || "[]"));
  assert.equal(saved.length, 1, "pending payment must retain the cart");
};
evidence.order_no = fixture.order_no;
  page.on("request", request => {
    if (request.url().includes("/v1/shop/guest/orders/lookup")) evidence.network.push({ phase: "request", method: request.method(), url: request.url(), body: request.postData() });
  });
  page.on("response", response => {
    if (response.url().includes("/v1/shop/guest/orders/lookup")) evidence.network.push({ phase: "response", method: response.request().method(), status: response.status(), url: response.url() });
  });
  const pendingResponse = orderLookup();
  await setClientState(fixture.token);
  await page.goto(checkoutUrl);
  const visiblePendingState = page.locator('[data-status="payment-checking"], [data-status="payment-pending"], [data-status="payment-unknown"], [data-status="payment-no-access"], [data-status="payment-confirmed"]').first();
  try {
    await visiblePendingState.waitFor({ state: "visible", timeout: 10_000 });
  } catch (error) {
    evidence.diagnostics.push({ phase: "pending-state-timeout", error: String(error), snapshot: await page.evaluate(() => ({
      url: location.href,
      group: new URLSearchParams(location.search).get("group"),
      statuses: [...document.querySelectorAll("[data-status]")].map(node => node.getAttribute("data-status")),
      pending: localStorage.getItem("mapshop_pending_checkout_v2"),
      cart: localStorage.getItem("mapshop_cart"),
      guestOrders: localStorage.getItem("mapshop_guest_orders"),
      guestTokenPresent: JSON.parse(localStorage.getItem("mapshop_guest_orders") || "[]").some(row => typeof row?.token === "string" && row.token.length > 0),
      bodyExcerpt: document.body.innerText.slice(0, 1200),
    })) });
    throw error;
  }
  evidence.diagnostics.push(await page.evaluate(() => ({
    url: location.href,
    group: new URLSearchParams(location.search).get("group"),
    status: document.querySelector("[data-status]")?.getAttribute("data-status"),
    pending: localStorage.getItem("mapshop_pending_checkout_v2"),
    cart: localStorage.getItem("mapshop_cart"),
    guestOrders: localStorage.getItem("mapshop_guest_orders"),
    guestTokenPresent: JSON.parse(localStorage.getItem("mapshop_guest_orders") || "[]").some(row => typeof row?.token === "string" && row.token.length > 0),
  })));
  const response = await pendingResponse;
  evidence.lookup.push({ phase: "pending", status: response.status(), url: response.url() });
  assert.equal(response.status(), 200);
  await waitPending();
  evidence.states.push("pending-payment");
  await page.screenshot({ path: `${artifactDir}/pending-desktop-1440.png`, fullPage: true });

  await page.evaluate((orderNo) => localStorage.setItem("mapshop_guest_orders", JSON.stringify([{ order_no: orderNo, token: "invalid-t13-token", saved_at: Date.now() }])), fixture.order_no);
  const failedResponse = orderLookup();
  await page.reload();
  const failed = await failedResponse;
  evidence.lookup.push({ phase: "api-error", status: failed.status(), url: failed.url() });
  assert.notEqual(failed.status(), 200, "invalid guest access must be rejected by the real Order API");
  try {
    await page.locator('[data-status="payment-unknown"]').waitFor();
  } catch (error) {
    evidence.diagnostics.push({ phase: "api-error-state-timeout", error: String(error), snapshot: await page.evaluate(() => ({
      url: location.href,
      statuses: [...document.querySelectorAll("[data-status]")].map(node => node.getAttribute("data-status")),
      bodyExcerpt: document.body.innerText.slice(0, 1600),
      pending: localStorage.getItem("mapshop_pending_checkout_v2"),
      cart: localStorage.getItem("mapshop_cart"),
      guestOrders: localStorage.getItem("mapshop_guest_orders"),
    })) });
    throw error;
  }
  assert.equal(await page.getByRole("heading", { name: /Order placed/i }).count(), 0, "verification error must not show success");
  assert.equal(await page.evaluate(() => JSON.parse(localStorage.getItem("mapshop_cart") || "[]").length), 1, "verification error must retain the cart");
  evidence.states.push("payment-unknown-api-error");

  await setClientState(fixture.token);
  await waitPending();
  await page.evaluate(() => localStorage.setItem("mapshop_guest_orders", "[]"));
  await page.reload();
  await page.locator('[data-status="payment-no-access"]').waitFor();
  assert.equal(await page.getByRole("heading", { name: /Order placed/i }).count(), 0, "no-access recovery must not show success");
  assert.equal(await page.evaluate(() => JSON.parse(localStorage.getItem("mapshop_cart") || "[]").length), 1, "no-access state must retain the cart");
  evidence.states.push("payment-no-access");
  await setClientState(fixture.token);
  await waitPending();
  const checkingSeen = page.waitForFunction(() => Boolean(document.querySelector('[data-status="payment-checking"]')), null, { timeout: 2_000 });
  await page.locator('[data-action="retry-payment-verification"]').click();
  await checkingSeen;
  evidence.states.push("payment-checking");
  await page.locator('[data-status="payment-unknown"]').waitFor({ timeout: 7000 });
  assert.equal(await page.getByRole("heading", { name: /Order placed/i }).count(), 0, "verification timeout must not show success");
  assert.equal(await page.evaluate(() => JSON.parse(localStorage.getItem("mapshop_cart") || "[]").length), 1, "verification timeout must retain the cart");
  evidence.states.push("payment-unknown-timeout");
  await page.screenshot({ path: `${artifactDir}/unknown-timeout-desktop-1440.png`, fullPage: true });
  const recoveredResponse = orderLookup();
  await page.locator('[data-action="retry-payment-verification"]').click();
  const recovered = await recoveredResponse;
  evidence.lookup.push({ phase: "retry", status: recovered.status(), url: recovered.url() });
  assert.equal(recovered.status(), 200);
  await waitPending();
  evidence.states.push("pending-recovered");
  await page.setViewportSize({ width: 390, height: 844 });
  const mobilePending = await page.evaluate(() => ({ width: innerWidth, scrollWidth: document.documentElement.scrollWidth }));
  assert(mobilePending.scrollWidth <= mobilePending.width, `390px pending checkout overflow: ${JSON.stringify(mobilePending)}`);
  await page.screenshot({ path: `${artifactDir}/pending-mobile-390.png`, fullPage: true });
  evidence.states.push("mobile-390");
  await page.setViewportSize({ width: 1440, height: 1000 });

  const paidResult = spawnSync(python, [statusHelper, fixture.order_no, "paid"], { env: process.env, encoding: "utf8", stdio: ["ignore", "pipe", "inherit"] });
  if (paidResult.status !== 0) throw new Error("T13 paid fixture update failed");
  const paidResponse = orderLookup();
  await page.reload();
  const paid = await paidResponse;
  const paidPayload = await paid.json();
  evidence.lookup.push({ phase: "paid", status: paid.status(), url: paid.url(), order_status: paidPayload.order_status ?? paidPayload.status, payload: paidPayload });
  assert.equal(paid.status(), 200);
  try {
    await page.locator('[data-status="payment-confirmed"]').waitFor();
  } catch (error) {
    evidence.diagnostics.push({ phase: "paid-confirmation-timeout", error: String(error), snapshot: await page.evaluate(() => ({
      url: location.href,
      statuses: [...document.querySelectorAll("[data-status]")].map(node => node.getAttribute("data-status")),
      bodyExcerpt: document.body.innerText.slice(0, 1600),
      pending: localStorage.getItem("mapshop_pending_checkout_v2"),
      cart: localStorage.getItem("mapshop_cart"),
      guestOrders: localStorage.getItem("mapshop_guest_orders"),
    })) });
    throw error;
  }
  assert.equal(await page.getByRole("heading", { name: /Order placed/i }).count(), 1, "only paid confirmation may show success");
  assert.equal(await page.evaluate(() => JSON.parse(localStorage.getItem("mapshop_cart") || "[]").length), 0, "paid confirmation may consume the matching cart snapshot");
  evidence.states.push("payment-confirmed-paid");
  await page.screenshot({ path: `${artifactDir}/paid-desktop-1440.png`, fullPage: true });

  const desktop = await page.evaluate(() => ({ width: innerWidth, scrollWidth: document.documentElement.scrollWidth }));
  assert(desktop.scrollWidth <= desktop.width, `1440px checkout overflow: ${JSON.stringify(desktop)}`);
  writeFileSync(`${artifactDir}/evidence.json`, JSON.stringify(evidence, null, 2));
  console.log(JSON.stringify(evidence, null, 2));
} finally {
  writeFileSync(`${artifactDir}/evidence.json`, JSON.stringify(evidence, null, 2));
  if (context) await context.close();
  if (browser) await browser.close();
}
