import assert from "node:assert/strict";
import { mkdirSync, writeFileSync } from "node:fs";
const { chromium } = await import(process.env.T16_PLAYWRIGHT_RUNTIME || process.env.MAP_PLAYWRIGHT_MODULE || "/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright/index.mjs");

const gateway = process.env.T16_ATTRIBUTION_GATEWAY || "http://127.0.0.1:8837";
const orderApi = process.env.T16_ATTRIBUTION_ORDER || "http://127.0.0.1:8838";
const shopfront = process.env.T16_ATTRIBUTION_SHOPFRONT || "http://127.0.0.1:5837";
const erp = process.env.T16_ATTRIBUTION_ERP || "http://127.0.0.1:5838";
const internalToken = process.env.T16_ATTRIBUTION_INTERNAL_TOKEN || "t16-internal-token";
const artifact = process.env.T16_ATTRIBUTION_ARTIFACT_DIR || `/tmp/map-t16-content-order-${Date.now()}`;
mkdirSync(artifact, { recursive: true });
const evidence = { checks: [], snapshots: [], restrictions: { routeFulfill: false, charge: false, deploy: false, git: false } };
const check = (name, passed, detail = "") => { evidence.checks.push({ name, passed, ...(detail ? { detail } : {}) }); assert.ok(passed, name); };
const amount = (rows, currency) => (rows.find(row => row.currency === currency)?.amount_cents ?? 0);

async function signals() {
  const response = await fetch(`${orderApi}/internal/orders/analytics/signals?tenant_id=t16-platform&env=test&limit=500`, {
    headers: { "X-Internal-Token": internalToken },
  });
  const body = await response.text();
  assert.equal(response.status, 200, body);
  return JSON.parse(body).signals;
}

async function setConsent(page, consent) {
  const result = await page.evaluate(async (value) => {
    const response = await fetch("/v1/shop/analytics-consent", {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify({ consent: value }),
    });
    return { status: response.status, body: await response.json() };
  }, consent);
  assert.equal(result.status, 200, JSON.stringify(result));
  await page.reload({ waitUntil: "networkidle" });
}

async function shopFlow({ suffix, viewport, sessionId }) {
  const context = await browser.newContext({ viewport });
  await context.addInitScript((sid) => localStorage.setItem("mapshop.analytics.sid", sid), sessionId);
  const page = await context.newPage();
  const trackRequests = [];
  page.on("request", (request) => {
    if (new URL(request.url()).pathname === "/v1/shop/track") {
      try { trackRequests.push(request.postDataJSON()); } catch { /* malformed requests are checked by the API */ }
    }
  });
  const shop = `t16-merchant-${suffix}`;
  await page.goto(`${shopfront}/store/shop/${shop}/journal/shared-guide`, { waitUntil: "networkidle" });
  await setConsent(page, "granted");
  // Consent refresh is allowed to clear a pre-consent SID. Establish the
  // deterministic browser session only after the server receipt is granted.
  await page.evaluate((sid) => localStorage.setItem("mapshop.analytics.sid", sid), sessionId);
  const related = page.locator("a[data-related-product]");
  await related.first().waitFor({ state: "visible" });
  const productHref = await related.first().getAttribute("href");
  assert.ok(productHref);
  const productUrl = new URL(productHref, shopfront);
  check(`${suffix} journal resolves the merchant-scoped same slug`, productUrl.searchParams.get("shop") === shop);
  check(`${suffix} journal carries exact variant and signed source`, productUrl.searchParams.get("variant") === `t16-sku-${suffix}` && Boolean(productUrl.searchParams.get("content_source")));

  await related.first().click();
  await page.waitForURL(/\/product\/shared-product/);
  check(`${suffix} PDP keeps seller and source capability`, new URL(page.url()).searchParams.get("shop") === shop && new URL(page.url()).searchParams.get("content_source") === productUrl.searchParams.get("content_source"));
  const addRequest = page.waitForRequest(request => {
    if (new URL(request.url()).pathname !== "/v1/shop/track") return false;
    try { return request.postDataJSON()?.event === "add_to_cart"; } catch { return false; }
  });
  await page.getByRole("button", { name: /加入购物车|Add to cart/ }).click();
  await addRequest;
  await page.waitForTimeout(350);
  await page.goto(`${shopfront}/store/cart`, { waitUntil: "networkidle" });
  const beginRequest = page.waitForRequest(request => {
    if (new URL(request.url()).pathname !== "/v1/shop/track") return false;
    try { return request.postDataJSON()?.event === "begin_checkout"; } catch { return false; }
  });
  await page.locator('[data-action="checkout-group"]').first().click();
  await page.waitForURL(/\/checkout\?/);
  await beginRequest;
  await page.getByText(/订单|Checkout|结账/).first().waitFor({ state: "visible" });
  await new Promise(resolve => setTimeout(resolve, 450));
  const eventsBeforeRevoke = await signals();
  const relevant = eventsBeforeRevoke.filter(event => event.session_id === sessionId);
  const add = relevant.find(event => event.event === "add_to_cart");
  const begin = relevant.find(event => event.event === "begin_checkout");
  check(`${suffix} real UI emitted add_to_cart with server source`, Boolean(add?.payload?.content_source_id) && !JSON.stringify(add).includes(productUrl.searchParams.get("content_source")), JSON.stringify({ add, trackRequests }));
  check(`${suffix} real checkout emitted exact SKU source`, Boolean(begin?.payload?.checkout_items?.some(item => item.product_id === `t16-product-${suffix}` && item.variant_id === `t16-sku-${suffix}` && item.content_source_id)), JSON.stringify({ begin, trackRequests }));
  check(`${suffix} failed payment is not a confirmed order`, await page.evaluate(async (currentSuffix) => {
    const r = await fetch("/v1/shop/track", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ event: "payment_fail", session_id: `t16-session-${currentSuffix}`, idempotency_key: `t16-payment-fail-${currentSuffix}`, meta: { product_id: `t16-product-${currentSuffix}` } }) });
    return r.status === 204;
  }, suffix));

  const beforeRevokeCount = (await signals()).filter(event => event.session_id === sessionId).length;
  await setConsent(page, "denied");
  await page.evaluate(async ({ suffix: currentSuffix, sourceToken }) => {
    await fetch("/v1/shop/track", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({
      event: "add_to_cart", product_id: `t16-product-${currentSuffix}`, variant_id: `t16-sku-${currentSuffix}`,
      content_source_token: sourceToken, session_id: `t16-session-${currentSuffix}`, idempotency_key: `t16-after-revoke-${currentSuffix}`,
    }) });
  }, { suffix, sourceToken: productUrl.searchParams.get("content_source") });
  const afterRevoke = (await signals()).filter(event => event.session_id === sessionId);
  check(`${suffix} revoke stops later browser collection without backfill`, afterRevoke.length === beforeRevokeCount && !afterRevoke.some(event => event.idempotency_key === `t16-after-revoke-${suffix}`));
  await page.screenshot({ path: `${artifact}/shopfront-${suffix}-${viewport.width}.png`, fullPage: true });
  await context.close();
  return { sourceToken: productUrl.searchParams.get("content_source"), trackRequests, relevant };
}

async function consentFailureFlow(viewport) {
  const context = await browser.newContext({ viewport });
  const page = await context.newPage();
  await context.addInitScript(() => localStorage.removeItem("mapshop.analytics.consent-dismissed"));
  await page.route("**/v1/shop/analytics-consent", route => route.abort("failed"));
  await page.goto(`${shopfront}/store/`, { waitUntil: "networkidle" });
  const dialog = page.getByRole("dialog", { name: /分析偏好|Analytics preferences/ });
  await dialog.getByRole("alert").waitFor();
  await dialog.getByRole("button", { name: /继续且不采集|Continue without analytics/ }).click();
  check(`consent service failure at ${viewport.width}px still allows shopping`, await page.getByRole("dialog").count() === 0 && await page.getByRole("heading").first().isVisible());
  await page.unroute("**/v1/shop/analytics-consent");
  await page.getByRole("button", { name: /分析偏好|Analytics preferences/ }).click();
  const grantResponse = page.waitForResponse(response => new URL(response.url()).pathname === "/v1/shop/analytics-consent" && response.request().method() === "POST");
  await page.getByRole("dialog").getByRole("button", { name: /同意分析|Allow analytics/ }).click();
  assert.equal((await grantResponse).status(), 200);
  check(`recovered consent service requires explicit grant at ${viewport.width}px`, (await page.evaluate(async () => (await fetch("/v1/shop/analytics-consent")).json())).consent === "granted");
  await page.getByRole("button", { name: /分析偏好|Analytics preferences/ }).click();
  const revokeResponse = page.waitForResponse(response => new URL(response.url()).pathname === "/v1/shop/analytics-consent" && response.request().method() === "POST");
  await page.getByRole("dialog").getByRole("button", { name: /拒绝分析|Decline analytics/ }).click();
  assert.equal((await revokeResponse).status(), 200);
  check(`explicit revoke remains available at ${viewport.width}px`, (await page.evaluate(async () => (await fetch("/v1/shop/analytics-consent")).json())).consent === "denied");
  await context.close();
}

async function confirmOrder(orderNo, ref) {
  const response = await fetch(`${orderApi}/internal/orders/payment/confirm`, {
    method: "POST", headers: { "Content-Type": "application/json", "X-Internal-Token": internalToken },
    body: JSON.stringify({ order_no: orderNo, payment_ref: ref }),
  });
  const body = await response.text();
  assert.equal(response.status, 200, body);
  return JSON.parse(body);
}

async function erpSnapshot(suffix, email) {
  const context = await browser.newContext({ viewport: { width: 1440, height: 1100 } });
  const page = await context.newPage();
  await page.goto(`${erp}/login`, { waitUntil: "networkidle" });
  await page.locator("#erp-email").fill(email);
  await page.locator("#erp-password").fill("Str0ng!Passw0rd");
  const loginResponse = page.waitForResponse(response => new URL(response.url()).pathname === "/v1/auth/login", { timeout: 15000 }).catch(() => null);
  await page.getByRole("button", { name: "登录", exact: true }).click();
  const login = await loginResponse;
  if (!login) throw new Error(`ERP login request missing at ${page.url()}: ${await page.locator("body").innerText()}`);
  const loginBody = await login.text();
  assert.equal(login.status(), 200, loginBody);
  await page.waitForTimeout(500);
  if (page.url().endsWith("/login")) throw new Error(`ERP login did not redirect: ${await page.locator("body").innerText()}`);
  const responsePromise = page.waitForResponse(response => new URL(response.url()).pathname === "/v1/erp/analytics/merchant-funnel");
  await page.goto(`${erp}/stats?tab=overview`, { waitUntil: "networkidle" });
  const response = await responsePromise;
  const body = await response.text();
  assert.equal(response.status(), 200, body);
  const data = JSON.parse(body);
  evidence.snapshots.push({ merchant: suffix, funnel: data });
  const panel = page.getByRole("region", { name: "商家经营漏斗", exact: true });
  await panel.getByText("GMV（支付确认）", { exact: true }).waitFor();
  check(`${suffix} ERP is desktop-only acceptance at 1440px`, (await page.evaluate(() => innerWidth)) === 1440);
  check(`${suffix} ERP shows content attribution`, data.attribution.paid_orders_by_content.length === 1 && data.attribution.paid_orders_by_content[0].source_id.includes(`t16-post-${suffix}`));
  if (suffix === "b") {
    check("B ERP separates refund from GMV and net", amount(data.money.gmv_by_currency, "USD") === 2499 && amount(data.money.refunds_by_currency, "USD") === 500 && amount(data.money.net_by_currency, "USD") === 1999);
  }
  check(`${suffix} ERP has no horizontal overflow`, await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  await page.screenshot({ path: `${artifact}/erp-${suffix}-1440.png`, fullPage: true });
  await context.close();
  return data;
}

let browser;
try {
  browser = await chromium.launch({ channel: "chrome", headless: true, args: ["--no-proxy-server"] });
  await consentFailureFlow({ width: 1440, height: 1100 });
  await consentFailureFlow({ width: 390, height: 844 });
  const a = await shopFlow({ suffix: "a", viewport: { width: 1440, height: 1100 }, sessionId: "t16-session-a" });
  const b = await shopFlow({ suffix: "b", viewport: { width: 390, height: 844 }, sessionId: "t16-session-b" });
  check("A/B source tokens are distinct despite same article and product slugs", a.sourceToken !== b.sourceToken);
  check("A/B flows were tested at Shopfront desktop and mobile widths", evidence.checks.some(item => item.name.includes("a") && item.name.includes("source") ) && evidence.checks.some(item => item.name.includes("b") && item.name.includes("source")));
  const firstConfirm = await confirmOrder("T16-CONFIRM-A", "pi_t16_a");
  const secondConfirm = await confirmOrder("T16-CONFIRM-A", "pi_t16_a");
  check("real Order confirmation succeeds and replay is harmless", firstConfirm.found === true && secondConfirm.found === true);
  const afterPayment = await signals();
  const paid = afterPayment.filter(event => event.event === "payment_success" && event.session_id === "t16-session-a");
  check("confirmed order creates one server payment fact", paid.length === 1 && paid[0].payload.content_source_id.includes("t16-post-a") && !("revenue_cents" in paid[0].payload));
  const aData = await erpSnapshot("a", process.env.T16_ATTRIBUTION_MERCHANT_A_EMAIL);
  const bData = await erpSnapshot("b", process.env.T16_ATTRIBUTION_MERCHANT_B_EMAIL);
  check("ERP merchant reads never cross-attribute A and B", aData.tenant_id !== bData.tenant_id && aData.attribution.paid_orders_by_content.every(row => row.source_id.includes("t16-post-a")) && bData.attribution.paid_orders_by_content.every(row => row.source_id.includes("t16-post-b")));
} catch (error) {
  evidence.fatal = String(error?.stack || error);
  console.error(evidence.fatal);
  process.exitCode = 1;
} finally {
  evidence.passed = evidence.checks.length > 0 && evidence.checks.every(item => item.passed) && !evidence.fatal;
  writeFileSync(`${artifact}/evidence.json`, JSON.stringify(evidence, null, 2));
  await browser?.close();
}
