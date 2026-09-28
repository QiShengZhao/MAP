/* T12 real two-merchant/two-market Shopfront acceptance. */
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import fs from "node:fs";
import http from "node:http";
import net from "node:net";
import path from "node:path";
import { fileURLToPath } from "node:url";
const playwrightRuntime = process.env.T12_PLAYWRIGHT_RUNTIME
  || process.env.MAP_PLAYWRIGHT_MODULE
  || "/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright/index.mjs";
const { chromium } = await import(playwrightRuntime);

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const python = process.env.MAP_PYTHON || "/tmp/map-shop-delivery-20260910-venv/bin/python";
function freePort() {
  return new Promise((resolve, reject) => {
    const server = net.createServer();
    server.once("error", reject);
    server.listen(0, "127.0.0.1", () => {
      const address = server.address();
      const port = typeof address === "object" && address ? address.port : null;
      server.close(error => error ? reject(error) : resolve(port));
    });
  });
}
const apiPort = await freePort();
const shopfrontPort = await freePort();
const controlPort = await freePort();
const api = `http://127.0.0.1:${apiPort}`;
const shopfront = `http://127.0.0.1:${shopfrontPort}`;
const controlApi = `http://127.0.0.1:${controlPort}`;
const evidenceDir = process.env.T12_LANDED_COST_EVIDENCE || `/private/tmp/map-t12-landed-cost-${Date.now()}`;
fs.mkdirSync(evidenceDir, { recursive: true });

function start(command, args, cwd, env = {}) {
  const child = spawn(command, args, { cwd, env: { ...process.env, ...env }, stdio: ["ignore", "pipe", "pipe"] });
  child.output = [];
  child.stdout.on("data", chunk => child.output.push(String(chunk)));
  child.stderr.on("data", chunk => child.output.push(String(chunk)));
  return child;
}
function stop(child) { if (child && child.exitCode === null) child.kill("SIGTERM"); }
function exited(child) { return child.exitCode !== null ? Promise.resolve() : new Promise(resolve => child.once("exit", resolve)); }
function waitForHttp(url, timeoutMs = 30000) {
  const started = Date.now();
  return new Promise((resolve, reject) => {
    const poll = () => {
      if (Date.now() - started > timeoutMs) return reject(new Error(`timed out waiting for ${url}`));
      const req = http.get(url, response => { response.resume(); if (response.statusCode && response.statusCode < 500) resolve(); else setTimeout(poll, 100); });
      req.on("error", () => setTimeout(poll, 100));
      req.setTimeout(1000, () => { req.destroy(); setTimeout(poll, 100); });
    };
    poll();
  });
}
async function waitReady(child) {
  const started = Date.now();
  while (Date.now() - started < 30000) {
    if (child.output.join("").includes("READY BACKEND=")) return;
    if (child.exitCode !== null) throw new Error(child.output.join(""));
    await new Promise(resolve => setTimeout(resolve, 100));
  }
  throw new Error("T12 harness did not become ready");
}

const evidence = {
  checks: [], quotes: [], orderGates: [], runtimeErrors: [], consoleErrors: [], requestFailures: [], screenshots: [],
  routeFulfillUsed: false,
  product_boundary: "Shopfront supports 1440px and 390px; ERP is not part of this runner",
  required_coverage: {
    successful_order: { status: "unverified" },
    brokerage_confirmed_zero: { status: "unverified" },
    brokerage_confirmed_nonzero: { status: "unverified" },
    not_quoted_fail_closed: { status: "unverified" },
    tax_rule_concurrent_change: { status: "unverified" },
    bundle_change: { status: "unverified" },
    idempotency_no_side_effects: { status: "unverified" },
  },
  payment_path: { provider: "t12_acceptance", environment: "test", charged: false },
};
const check = (name, value) => { evidence.checks.push({ name, passed: Boolean(value) }); assert.ok(value, name); };
async function postRealOrder(page, payload, key) {
  return page.evaluate(async ({ payload, key }) => {
    const response = await fetch("/v1/shop/orders", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": key },
      body: JSON.stringify(payload),
    });
    let body = null;
    try { body = await response.json(); } catch { body = { parse_error: true }; }
    return { status: response.status, body };
  }, { payload, key });
}
async function control(pathname, payload) {
  const response = await fetch(`${controlApi}${pathname}`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-T12-Control-Token": "t12-local-db-control" },
    body: JSON.stringify(payload),
  });
  const body = await response.json();
  assert.equal(response.status, 200, `${pathname} must use the real isolated DB write path`);
  return body;
}
async function realQuote(page, { productId, shop, country, surface }) {
  const record = await page.evaluate(async ({ productId, shop, country }) => {
    const url = new URL("/v1/shop/quote", location.origin);
    url.searchParams.set("product_id", productId);
    url.searchParams.set("shop", shop);
    url.searchParams.set("country", country);
    url.searchParams.set("currency", "USD");
    const response = await fetch(url);
    return { status: response.status, body: await response.json(), url: url.toString() };
  }, { productId, shop, country });
  evidence.quotes.push({ surface, url: `${shopfront}${record.url}`, status: record.status, body: record.body });
  if (record.status === 200) {
    assert.equal(record.body.currency, "USD");
    assert.match(String(record.body.quote_id), /^[a-f0-9]{64}$/);
  }
  return record;
}
function quoteWait(page, surface, expectedCountry) {
  return page.waitForResponse(async response => {
    try {
      const url = new URL(response.url());
      return url.pathname === "/v1/shop/quote" && (!expectedCountry || url.searchParams.get("country") === expectedCountry);
    } catch { return false; }
  }).then(async response => {
    const url = new URL(response.url());
    const body = await response.json();
    const record = { surface, url: response.url(), status: response.status(), body };
    evidence.quotes.push(record);
    if (response.status() === 200) {
      assert.equal(body.currency, "USD");
      assert.match(String(body.quote_id), /^[a-f0-9]{64}$/);
      assert.equal(body.charges.item.status, "confirmed");
      assert.equal(body.charges.shipping.status, "confirmed");
      assert.equal(body.charges.shipping.currency, "USD");
      for (const [name, fact] of Object.entries(body.charges || {})) {
        assert.ok(["confirmed", "not_quoted", "unknown"].includes(fact?.status), `${name} charge status must be explicit`);
        assert.equal(typeof fact?.source, "string", `${name} charge source must be present`);
        assert.equal(typeof fact?.currency, "string", `${name} charge currency must be present`);
        if (fact.status === "confirmed") assert(Number.isInteger(fact.amount_cents) && fact.amount_cents >= 0, `${name} confirmed amount must be an integer`);
        else assert.equal(fact.amount_cents, null, `${name} non-confirmed amount must remain null`);
      }
      if (body.brokerage.status === "confirmed" && body.brokerage.amount_cents === 0) evidence.required_coverage.brokerage_confirmed_zero.status = "verified";
      if (body.brokerage.status === "confirmed" && body.brokerage.amount_cents > 0) evidence.required_coverage.brokerage_confirmed_nonzero.status = "verified";
      if (body.brokerage.status === "not_quoted") evidence.required_coverage.not_quoted_fail_closed.status = "observed";
      assert.equal(body.total_cents, body.subtotal_cents + body.shipping_fee_cents + (body.tax.payable_cents ?? 0) + (body.brokerage.status === "confirmed" ? (body.brokerage.amount_cents ?? 0) : 0));
    }
    return record;
  });
}

let harness;
let vite;
const contexts = [];
const chromeRoot = fs.mkdtempSync("/private/tmp/map-t12-chrome-");
const chromeEnv = {
  ...process.env,
  HOME: path.join(chromeRoot, "home"),
  XDG_CONFIG_HOME: path.join(chromeRoot, "config"),
  XDG_CACHE_HOME: path.join(chromeRoot, "cache"),
};
fs.mkdirSync(chromeEnv.HOME, { recursive: true });
fs.mkdirSync(chromeEnv.XDG_CONFIG_HOME, { recursive: true });
fs.mkdirSync(chromeEnv.XDG_CACHE_HOME, { recursive: true });
const chromeUserData = path.join(chromeRoot, "user-data");
try {
  const chromeOptions = {
    channel: "chrome",
    headless: true,
    env: chromeEnv,
    viewport: { width: 1440, height: 1050 },
  };
  const context = await chromium.launchPersistentContext(chromeUserData, chromeOptions);
  contexts.push(context);
  harness = start(python, ["integration/legacy/backend_tests/t12_landed_cost_local_harness.py"], root, { PYTHONPATH: "backend:.", T12_HARNESS_PORT: String(apiPort), T12_CONTROL_PORT: String(controlPort) });
  vite = start(path.join(root, "MAPstore/webfront/apps/shopfront/node_modules/.bin/vite"), ["--host", "127.0.0.1", "--port", String(shopfrontPort), "--strictPort"], path.join(root, "MAPstore/webfront/apps/shopfront"), { VITE_API_TARGET: api });
  await waitForHttp(`${api}/healthz`); await waitReady(harness);
  const fixtureResponse = await fetch(`${controlApi}/fixture`, { headers: { "X-T12-Control-Token": "t12-local-db-control" } });
  assert.equal(fixtureResponse.status, 200, "T12 fixture must be exposed only through the isolated control path");
  const fixture = await fixtureResponse.json();
  await waitForHttp(`${shopfront}/store/`);

  await context.addInitScript(() => localStorage.setItem("mapshop_lang", "en"));
  const page = await context.newPage();
  page.setDefaultTimeout(15000);
  page.on("pageerror", error => evidence.runtimeErrors.push(error.message));
  page.on("console", message => {
    // Browser console noise for intentionally asserted HTTP 4xx responses is
    // not a runtime error. Keep only errors that could hide a UI failure.
    if (message.type() === "error" && !/Failed to load resource: the server responded with (?:a )?status of 4\d\d/.test(message.text())) {
      evidence.consoleErrors.push(message.text());
    }
  });
  page.on("requestfailed", request => {
    // React Query cancellation is an expected part of destination/basket
    // replacement. It must not turn a real supersession into a false failure.
    if (request.failure()?.errorText !== "net::ERR_ABORTED") evidence.requestFailures.push({ url: request.url(), error: request.failure()?.errorText || "unknown" });
  });

  await page.goto(`${shopfront}/store/shop/collection-shop-a`, { waitUntil: "networkidle" });
  const aHref = await page.locator('a[href*="/store/product/"]').first().getAttribute("href");
  assert(aHref, "merchant A must expose a real product link");
  await page.goto(`${shopfront}${aHref}`, { waitUntil: "networkidle" });
  const aUs = quoteWait(page, "merchant-a-product-US", "US");
  await page.locator('main select[autocomplete="country"]').first().selectOption("US");
  const aUsQuote = await aUs;
  check("merchant A US quote has confirmed zero brokerage", aUsQuote.status === 200 && aUsQuote.body.tax.status === "confirmed" && aUsQuote.body.brokerage.status === "confirmed" && aUsQuote.body.brokerage.amount_cents === 0);
  evidence.required_coverage.brokerage_confirmed_zero.status = "verified";
  check("merchant A product page renders confirmed brokerage zero", Boolean((await page.locator("body").innerText()).match(/Brokerage[^\n]*(?:0\.00|free)/i)));
  const aId = new URL(aUsQuote.url).searchParams.get("items").split(":")[0];
  const orderAddress = { name: "T12 Buyer", phone: "1", country: "US", state: "CA", city: "LA", line1: "1 Main St", zip: "90001" };
  const orderBase = { product_id: aId, qty: 1, currency: "USD", guest_email: "t12-playwright@example.com", address: orderAddress, shop: "collection-shop-a", quote_id: aUsQuote.body.quote_id, quote_snapshot: aUsQuote.body.quote_snapshot };
  const gateCases = [
    ["missing quote_id", ({ ...orderBase, quote_id: undefined }), "quote_required", [422]],
    ["null quote_id", ({ ...orderBase, quote_id: null }), "quote_required", [422]],
    ["empty quote_id", ({ ...orderBase, quote_id: "" }), "quote_required", [422]],
    ["old quote_id", ({ ...orderBase, quote_id: "0".repeat(64) }), "quote_stale", [409]],
    ["destination changed", ({ ...orderBase, address: { ...orderAddress, country: "CA", state: "ON", city: "Toronto", zip: "M5V 1A1" } }), "quote_stale", [409]],
    ["quantity changed", ({ ...orderBase, qty: 2 }), "quote_stale", [409]],
    ["currency changed", ({ ...orderBase, currency: "EUR" }), null, [409]],
    ["tax-rule context changed with destination", ({ ...orderBase, address: { ...orderAddress, country: "CA", state: "ON", city: "Toronto", zip: "M5V 1A1" } }), "quote_stale", [409]],
  ];
  for (const [name, payload, code, statuses] of gateCases) {
    const result = await postRealOrder(page, payload, `t12-${name.replaceAll(/[^a-z0-9]+/gi, "-")}`);
    evidence.orderGates.push({ name, status: result.status, body: result.body, hasOrderId: Boolean(result.body?.order_id) });
    check(`real API rejects ${name} before order/payment`, statuses.includes(result.status) && (!code || result.body?.error?.code === code) && !result.body?.order_id);
  }
  const unquoted = await realQuote(page, { productId: "t12-unquoted", shop: "collection-shop-a", country: "GB", surface: "merchant-a-unquoted-GB" });
  check("merchant A unquoted brokerage is explicit", unquoted.status === 200 && unquoted.body.brokerage.status === "not_quoted" && unquoted.body.brokerage.amount_cents === null);
  const unquotedOrder = { ...orderBase, product_id: "t12-unquoted", address: { ...orderAddress, country: "GB" }, quote_id: unquoted.body.quote_id, quote_snapshot: unquoted.body.quote_snapshot };
  const incompleteOrder = await postRealOrder(page, unquotedOrder, "t12-incomplete-fee-playwright");
  evidence.orderGates.push({ name: "not_quoted brokerage", status: incompleteOrder.status, body: incompleteOrder.body, hasOrderId: Boolean(incompleteOrder.body?.order_id) });
  check("real API fails closed for not_quoted without order/payment", incompleteOrder.status === 422 && incompleteOrder.body?.error?.code === "fee_quote_incomplete" && !incompleteOrder.body?.order_id);
  evidence.required_coverage.not_quoted_fail_closed.status = "passed";
  const incompleteRetry = await postRealOrder(page, unquotedOrder, "t12-incomplete-fee-playwright");
  evidence.orderGates.push({ name: "not_quoted brokerage idempotent retry", status: incompleteRetry.status, body: incompleteRetry.body, hasOrderId: Boolean(incompleteRetry.body?.order_id) });
  check("same idempotency key repeats the same fail-closed gate", incompleteRetry.status === incompleteOrder.status && incompleteRetry.body?.error?.code === incompleteOrder.body?.error?.code && !incompleteRetry.body?.order_id);
  evidence.required_coverage.not_quoted_fail_closed.status = "verified";
  evidence.required_coverage.idempotency_no_side_effects.status = "verified";
  const successful = await postRealOrder(page, orderBase, "t12-successful-order-playwright");
  evidence.orderGates.push({ name: "confirmed zero brokerage successful order", status: successful.status, body: successful.body, hasOrderId: Boolean(successful.body?.order_id) });
  check("confirmed zero brokerage creates a real order through the test provider", successful.status === 200 && Boolean(successful.body?.order_id) && String(successful.body?.checkout_url).startsWith("https://checkout.stripe.com/c/pay/cs_test_t12_"));
  evidence.required_coverage.successful_order.status = "verified";
  evidence.screenshots.push(`${evidenceDir}/merchant-a-product-1440.png`); await page.screenshot({ path: evidence.screenshots.at(-1), fullPage: true });
  const aCa = quoteWait(page, "merchant-a-product-CA", "CA");
  await page.locator('main select[autocomplete="country"]').first().selectOption("CA"); await aCa;
  check("merchant A destination change requests a new CA quote", evidence.quotes.some(q => q.surface === "merchant-a-product-CA" && new URL(q.url).searchParams.get("country") === "CA"));
  await page.getByRole("button", { name: "Add to cart" }).click();
  await page.goto(`${shopfront}/store/cart`, { waitUntil: "networkidle" });
  const cartQuote = quoteWait(page, "merchant-a-cart-quantity", "CA");
  await page.getByRole("button", { name: "Increase quantity" }).click(); await cartQuote;
  check("merchant A cart quantity change changes quote identity", new Set(evidence.quotes.filter(q => q.status === 200).map(q => q.body.quote_id)).size >= 3);
  await page.getByRole("button", { name: "Check out this group" }).click();
  await page.getByRole("heading", { name: "Checkout", exact: true }).waitFor();
  await page.locator('[data-status="quote-current"]').waitFor();
  check("checkout identifies the actual payment currency", (await page.locator('[data-currency-role="payment"]').innerText()).includes("USD"));
  check("checkout renders the confirmed zero brokerage quote", await page.locator('[data-status="fee-quote-incomplete"]').count() === 0 && await page.locator('[data-charge-kind="brokerage"][data-charge-status="confirmed"]').count() > 0);
  const deQuote = quoteWait(page, "merchant-a-checkout-DE", "DE");
  await page.locator('main select[autocomplete="country"]').first().selectOption("DE");
  const unavailable = await deQuote;
  check("unsupported destination returns a real 422", unavailable.status === 422);
  check("failed destination quote clears old quote and blocks submission", await page.locator('[data-status="quote-current"]').count() === 0 && await page.getByRole("button", { name: "Place order" }).isDisabled());
  evidence.screenshots.push(`${evidenceDir}/merchant-a-checkout-1440-failed.png`); await page.screenshot({ path: evidence.screenshots.at(-1), fullPage: true });

  const bContext = await chromium.launchPersistentContext(path.join(chromeRoot, "user-data-b"), { ...chromeOptions, viewport: { width: 1440, height: 1050 } }); contexts.push(bContext);
  await bContext.addInitScript(() => localStorage.setItem("mapshop_lang", "en"));
  const bPage = await bContext.newPage(); bPage.setDefaultTimeout(15000);
  bPage.on("pageerror", error => evidence.runtimeErrors.push(error.message));
  bPage.on("console", message => {
    if (message.type() === "error" && !/Failed to load resource: the server responded with (?:a )?status of 4\d\d/.test(message.text())) {
      evidence.consoleErrors.push(message.text());
    }
  });
  bPage.on("requestfailed", request => {
    if (request.failure()?.errorText !== "net::ERR_ABORTED") evidence.requestFailures.push({ url: request.url(), error: request.failure()?.errorText || "unknown" });
  });
  await bPage.goto(`${shopfront}/store/shop/collection-shop-b`, { waitUntil: "networkidle" });
  const bHref = await bPage.locator('a[href*="/store/product/"]').first().getAttribute("href");
  assert(bHref, "merchant B must expose a real product link");
  await bPage.goto(`${shopfront}${bHref}`, { waitUntil: "networkidle" });
  const bUs = quoteWait(bPage, "merchant-b-product-US", "US");
  await bPage.locator('main select[autocomplete="country"]').first().selectOption("US");
  const bUsQuote = await bUs;
  check("merchant B US quote has confirmed nonzero brokerage", bUsQuote.status === 200 && bUsQuote.body.brokerage.status === "confirmed" && bUsQuote.body.brokerage.amount_cents > 0);
  evidence.required_coverage.brokerage_confirmed_nonzero.status = "verified";
  const bId = new URL(bUsQuote.url).searchParams.get("items").split(":")[0];
  const skuChanged = await postRealOrder(page, { ...orderBase, product_id: bId, shop: "collection-shop-b" }, "t12-sku-changed-playwright");
  evidence.orderGates.push({ name: "SKU changed", status: skuChanged.status, body: skuChanged.body, hasOrderId: Boolean(skuChanged.body?.order_id) });
  check("real API rejects SKU change before order/payment", skuChanged.status === 409 && skuChanged.body?.error?.code === "quote_stale" && !skuChanged.body?.order_id);
  await control("/control/tax-rule", { tenant_id: fixture.tenant_a, country: "US", rate_bps: 900, duty_rate_bps: 200 });
  const taxChanged = await postRealOrder(page, orderBase, "t12-tax-rule-concurrent-change-playwright");
  evidence.orderGates.push({ name: "tax rule changed after quote", status: taxChanged.status, body: taxChanged.body, hasOrderId: Boolean(taxChanged.body?.order_id) });
  check("real tax authority change rejects stale quote before order/payment", taxChanged.status === 409 && taxChanged.body?.error?.code === "quote_stale" && !taxChanged.body?.order_id);
  evidence.required_coverage.tax_rule_concurrent_change.status = "verified";
  const bundleQuote = await realQuote(page, { productId: "t12-bundle", shop: "collection-shop-a", country: "US", surface: "merchant-a-bundle-US" });
  check("bundle quote contains child SKU and versions", bundleQuote.status === 200 && bundleQuote.body.quote_snapshot?.bundles?.[0]?.bundle_version && bundleQuote.body.quote_snapshot?.bundles?.[0]?.composition_version && bundleQuote.body.quote_snapshot?.bundles?.[0]?.lines?.length);
  await control("/control/bundle", { items: [{ child_id: fixture.bundle_child_two, qty: 2 }] });
  const bundleChanged = await postRealOrder(page, { product_id: "t12-bundle", qty: 1, currency: "USD", guest_email: "t12-playwright@example.com", address: orderAddress, shop: "collection-shop-a", quote_id: bundleQuote.body.quote_id, quote_snapshot: bundleQuote.body.quote_snapshot }, "t12-bundle-change-playwright");
  evidence.orderGates.push({ name: "bundle composition changed after quote", status: bundleChanged.status, body: bundleChanged.body, hasOrderId: Boolean(bundleChanged.body?.order_id) });
  check("real bundle version and child change rejects stale quote before order/payment", bundleChanged.status === 409 && bundleChanged.body?.error?.code === "quote_stale" && !bundleChanged.body?.order_id);
  evidence.required_coverage.bundle_change.status = "verified";
  const bCa = quoteWait(bPage, "merchant-b-product-CA", "CA");
  await bPage.locator('main select[autocomplete="country"]').first().selectOption("CA"); await bCa;
  check("merchant B has isolated US and CA quotes", evidence.quotes.filter(q => q.surface.startsWith("merchant-b-")).every(q => new URL(q.url).searchParams.get("shop") === "collection-shop-b"));
  await bPage.getByRole("button", { name: "Add to cart" }).click();
  await bPage.setViewportSize({ width: 390, height: 844 });
  await bPage.goto(`${shopfront}/store/cart`, { waitUntil: "networkidle" });
  check("Shopfront 390px stays within viewport", await bPage.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  await bPage.getByRole("button", { name: "Check out this group" }).click();
  await bPage.getByRole("heading", { name: "Checkout", exact: true }).waitFor();
  await bPage.locator('[data-status="quote-current"]').waitFor();
  check("Shopfront 390px checkout renders confirmed nonzero brokerage", await bPage.locator('[data-status="fee-quote-incomplete"]').count() === 0 && await bPage.locator('[data-charge-kind="brokerage"][data-charge-status="confirmed"]').count() > 0);
  check("Shopfront 390px checkout has no horizontal overflow", await bPage.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  evidence.screenshots.push(`${evidenceDir}/merchant-b-checkout-390.png`); await bPage.screenshot({ path: evidence.screenshots.at(-1), fullPage: true });
  evidence.screenshots.push(`${evidenceDir}/merchant-b-cart-390.png`); await bPage.screenshot({ path: evidence.screenshots.at(-1), fullPage: true });
  check("both merchants and both markets were observed", evidence.quotes.some(q => q.surface === "merchant-a-product-US") && evidence.quotes.some(q => q.surface === "merchant-a-product-CA") && evidence.quotes.some(q => q.surface === "merchant-b-product-US") && evidence.quotes.some(q => q.surface === "merchant-b-product-CA"));
  check("no unexpected browser runtime errors", evidence.runtimeErrors.length === 0 && evidence.consoleErrors.length === 0 && evidence.requestFailures.length === 0);
  const unverified = Object.entries(evidence.required_coverage).filter(([, value]) => value.status === "unverified");
  evidence.unverified_required_coverage = unverified.map(([name, value]) => ({ name, ...value }));
  evidence.ok = unverified.length === 0;
  fs.writeFileSync(`${evidenceDir}/evidence.json`, JSON.stringify(evidence, null, 2));
  if (!evidence.ok) throw new Error(`T12 required coverage is unverified: ${unverified.map(([name]) => name).join(", ")}`);
  console.log(JSON.stringify({ ok: true, checks: evidence.checks.length, quotes: evidence.quotes.length, evidenceDir, routeFulfillUsed: false }));
} catch (error) {
  evidence.ok = false; evidence.error = String(error?.stack || error);
  fs.writeFileSync(`${evidenceDir}/evidence.json`, JSON.stringify(evidence, null, 2));
  throw error;
} finally {
  for (const context of contexts) await context.close().catch(() => {});
  stop(vite); stop(harness); await Promise.all([vite && exited(vite), harness && exited(harness)]);
  if (harness) fs.writeFileSync(`${evidenceDir}/harness.log`, harness.output.join(""));
  if (vite) fs.writeFileSync(`${evidenceDir}/vite.log`, vite.output.join(""));
  fs.rmSync(chromeRoot, { recursive: true, force: true });
}
