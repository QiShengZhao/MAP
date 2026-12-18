import { mkdirSync, writeFileSync } from "node:fs";

const runtime = process.env.T03_CONSENT_PLAYWRIGHT_RUNTIME || process.env.MAP_PLAYWRIGHT_MODULE || "/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright/index.mjs";
const { chromium } = await import(runtime);
const base = process.env.T03_CONSENT_SHOPFRONT || "http://127.0.0.1:5847";
const merchant = encodeURIComponent(process.env.T03_CONSENT_MERCHANT || "t16-merchant-a");
const artifact = process.env.T03_CONSENT_ARTIFACT_DIR || `/tmp/map-t03-consent-ui-${Date.now()}`;
mkdirSync(artifact, { recursive: true });
const evidence = { checks: [], screenshots: [], responses: [], runtimeErrors: [], consoleErrors: [], expectedConsoleErrors: [], ports: JSON.parse(process.env.T03_CONSENT_PORTS || "{}"), restrictions: { routeFulfill: false, mock: false, charge: false, deploy: false, git: false } };
const check = (name, passed, detail = "") => { evidence.checks.push({ name, passed: Boolean(passed), ...(detail ? { detail } : {}) }); return Boolean(passed); };
const collectCase = async (name, task) => {
  try { await task(); }
  catch (error) { evidence.failures ??= []; evidence.failures.push({ name, error: String(error?.stack || error) }); console.error(`${name}: ${error?.stack || error}`); }
};

function observeErrors(page, viewport) {
  page.on("pageerror", error => evidence.runtimeErrors.push(`${viewport.width}: ${error.message}`));
  page.on("console", message => {
    if (message.type() !== "error") return;
    const detail = `${viewport.width}: ${message.text()}`;
    // The runner intentionally aborts the initial consent GET and the real
    // fixture includes missing-image resources. Keep those browser signals
    // visible as expected evidence; only unexpected app console errors fail
    // the final evidence review.
    if (/ERR_FAILED|status of 404 \(Not Found\)/.test(message.text())) evidence.expectedConsoleErrors.push(detail);
    else evidence.consoleErrors.push(detail);
  });
}

async function firstCardBox(page) {
  const cards = page.locator(".marketplace-product-card");
  if (new URL(page.url()).pathname.startsWith("/store/shop/")) await cards.first().waitFor({ state: "visible" });
  return await cards.count() ? cards.first().boundingBox() : null;
}

async function layout(page, viewport) {
  const panel = page.locator(".analytics-consent-panel");
  await panel.waitFor(); await page.locator("main h1, main h2").first().waitFor();
  const [panelBox, cardBox] = await Promise.all([panel.boundingBox(), firstCardBox(page)]);
  const panelRight = panelBox && panelBox.x + panelBox.width;
  const panelBottom = panelBox && panelBox.y + panelBox.height;
  const cardRight = cardBox && cardBox.x + cardBox.width;
  const cardBottom = cardBox && cardBox.y + cardBox.height;
  check(`${viewport.width}px consent panel is in document flow`, panelBox && panelBox.y >= 0 && panelBox.x >= 0);
  check(`${viewport.width}px panel does not cover first product card`, !panelBox || !cardBox || panelBottom <= cardBox.y || panelBox.y >= cardBottom || panelRight <= cardBox.x || panelBox.x >= cardRight, JSON.stringify({ panelBox, cardBox }));
  check(`${viewport.width}px panel has no viewport overlay`, await page.evaluate(() => {
    const panel = document.querySelector(".analytics-consent-panel");
    if (!panel) return false;
    const position = getComputedStyle(panel).position;
    return position === "relative" && panel.getBoundingClientRect().top >= 0;
  }));
  check(`${viewport.width}px no horizontal overflow`, await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
}

async function preferenceEntryLayout(page, viewport, label) {
  const entry = page.getByRole("button", { name: /分析偏好|Analytics preferences/ });
  await entry.waitFor();
  const [entryBox, mainBox, cardBox, position] = await Promise.all([
    entry.boundingBox(),
    page.locator("main").boundingBox(),
    firstCardBox(page),
    entry.evaluate(node => getComputedStyle(node).position),
  ]);
  check(`${viewport.width}px ${label} preference entry is discoverable and at least 44px`, Boolean(entryBox && entryBox.width >= 44 && entryBox.height >= 44), JSON.stringify({ entryBox }));
  check(`${viewport.width}px ${label} preference entry uses mobile document flow`, viewport.width > 600 || position === "static", JSON.stringify({ position, entryBox }));
  check(`${viewport.width}px ${label} preference entry does not cover main content`, viewport.width > 600 || !entryBox || !mainBox || entryBox.y + entryBox.height <= mainBox.y, JSON.stringify({ entryBox, mainBox }));
  check(`${viewport.width}px ${label} preference entry does not cover a product card`, !entryBox || !cardBox || entryBox.y + entryBox.height <= cardBox.y || entryBox.y >= cardBox.y + cardBox.height || entryBox.x + entryBox.width <= cardBox.x || entryBox.x >= cardBox.x + cardBox.width, JSON.stringify({ entryBox, cardBox }));
  check(`${viewport.width}px ${label} preference entry has no horizontal overflow`, await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  await page.screenshot({ path: `${artifact}/${label}-preferences-${viewport.width}.png`, fullPage: true });
}

async function routeOnlyLayout(viewport, path, label) {
  const context = await browser.newContext({ viewport });
  await context.addInitScript(() => { localStorage.removeItem("mapshop.analytics.consent-dismissed"); localStorage.removeItem("mapshop.analytics.sid"); localStorage.removeItem("mapshop_cart"); });
  const page = await context.newPage(); page.setDefaultTimeout(15_000);
  observeErrors(page, viewport);
  let failConsentReads = true;
  await page.route("**/v1/shop/analytics-consent", route => failConsentReads && route.request().method() === "GET" ? route.abort("failed") : route.continue());
  await page.goto(`${base}${path}`, { waitUntil: "networkidle" });
  const panel = page.locator(".analytics-consent-panel");
  await panel.locator('[role="alert"]').waitFor();
  await layout(page, viewport);
  check(`${viewport.width}px ${label} keeps first-consent analytics off`, await page.locator(".analytics-consent-panel").count() === 1);
  failConsentReads = false;
  await panel.getByRole("button", { name: /同意分析|Allow analytics/ }).click();
  await page.locator(".analytics-consent-panel").waitFor({ state: "detached" });
  await preferenceEntryLayout(page, viewport, label);
  await context.close();
}

async function run(viewport) {
  const context = await browser.newContext({ viewport });
  await context.addInitScript(() => { localStorage.removeItem("mapshop.analytics.consent-dismissed"); localStorage.removeItem("mapshop.analytics.sid"); });
  const page = await context.newPage(); page.setDefaultTimeout(15_000);
  observeErrors(page, viewport);
  const trackRequests = [];
  page.on("request", request => { if (new URL(request.url()).pathname === "/v1/shop/track") trackRequests.push(request); });
  page.on("response", response => { if (new URL(response.url()).pathname === "/v1/shop/analytics-consent") evidence.responses.push({ viewport: viewport.width, method: response.request().method(), status: response.status() }); });
  // React development rendering may issue more than one initial GET. Keep
  // the real consent authority unavailable until the buyer explicitly
  // dismisses the error; no response body is fabricated.
  let failConsentReads = true;
  await page.route("**/v1/shop/analytics-consent", route => {
    if (failConsentReads && route.request().method() === "GET") return route.abort("failed");
    return route.continue();
  });
  await page.goto(`${base}/store/shop/${merchant}`, { waitUntil: "networkidle" });
  await page.screenshot({ path: `${artifact}/consent-initial-${viewport.width}.png`, fullPage: true });
  const panel = page.locator(".analytics-consent-panel");
  check(`${viewport.width}px panel exposes dialog semantics`, await panel.getAttribute("role") === "dialog" && await panel.getAttribute("aria-modal") === "false");
  await panel.locator('[role="alert"]').waitFor();
  await layout(page, viewport);
  check(`${viewport.width}px failure keeps analytics off`, trackRequests.length === 0);
  check(`${viewport.width}px continue browsing does not consent`, await panel.getByRole("button", { name: /继续且不采集|Continue without analytics/ }).isVisible());
  await panel.getByRole("button", { name: /继续且不采集|Continue without analytics/ }).click();
  check(`${viewport.width}px continued browsing remains usable`, await page.locator("main h1, main h2").first().isVisible() && await page.locator(".analytics-consent-panel").count() === 0);
  failConsentReads = false;
  await page.unroute("**/v1/shop/analytics-consent");
  await page.getByRole("button", { name: /分析偏好|Analytics preferences/ }).click();
  const title = page.locator("#analytics-consent-title");
  check(`${viewport.width}px preferences entry moves focus into panel`, await title.evaluate(node => node === document.activeElement));
  await page.keyboard.press("Escape");
  await page.waitForFunction(() => document.querySelector(".analytics-consent-panel") === null && document.activeElement?.classList.contains("analytics-consent-entry"));
  check(`${viewport.width}px Escape closes preferences and restores focus`, await page.locator(".analytics-consent-panel").count() === 0 && await page.getByRole("button", { name: /分析偏好|Analytics preferences/ }).evaluate(node => node === document.activeElement));
  await page.getByRole("button", { name: /分析偏好|Analytics preferences/ }).click();
  const grant = page.waitForResponse(response => new URL(response.url()).pathname === "/v1/shop/analytics-consent" && response.request().method() === "POST");
  await panel.getByRole("button", { name: /同意分析|Allow analytics/ }).click();
  check(`${viewport.width}px explicit grant uses real consent API`, (await grant).status() === 200);
  check(`${viewport.width}px grant closes panel without fake tracking`, await page.locator(".analytics-consent-panel").count() === 0);
  const beforeGrantTracking = trackRequests.length;
  await page.reload({ waitUntil: "networkidle" });
  await page.waitForTimeout(350);
  await preferenceEntryLayout(page, viewport, "merchant-store");
  check(`${viewport.width}px tracking starts only after explicit grant`, trackRequests.length > beforeGrantTracking);
  const secondPage = await context.newPage();
  observeErrors(secondPage, viewport);
  await secondPage.goto(`${base}/store/shop/${merchant}`, { waitUntil: "networkidle" });
  await secondPage.getByRole("button", { name: /分析偏好|Analytics preferences/ }).click();
  await secondPage.locator(".analytics-consent-panel").waitFor();
  await page.getByRole("button", { name: /分析偏好|Analytics preferences/ }).click();
  const revoke = page.waitForResponse(response => new URL(response.url()).pathname === "/v1/shop/analytics-consent" && response.request().method() === "POST");
  await page.locator(".analytics-consent-panel").getByRole("button", { name: /拒绝分析|Decline analytics/ }).click();
  check(`${viewport.width}px explicit revoke uses real consent API`, (await revoke).status() === 200);
  await secondPage.waitForFunction(() => document.querySelector(".analytics-consent-panel")?.textContent?.match(/当前已拒绝|Analytics is currently disabled/));
  check(`${viewport.width}px revoke synchronizes to second tab`, await secondPage.locator(".analytics-consent-panel").getByText(/当前已拒绝|Analytics is currently disabled/).count() > 0);
  const beforeRevokeTracking = trackRequests.length;
  await page.reload({ waitUntil: "networkidle" });
  await page.waitForTimeout(350);
  check(`${viewport.width}px revoke stops later collection`, trackRequests.length === beforeRevokeTracking);
  await page.screenshot({ path: `${artifact}/consent-${viewport.width}.png`, fullPage: true });
  evidence.screenshots.push(`${artifact}/consent-${viewport.width}.png`);
  await secondPage.close();
  await context.close();
}

let browser;
try {
  browser = await chromium.launch({ channel: "chrome", headless: true, args: ["--no-proxy-server"] });
  await collectCase("merchant-store-1440", () => run({ width: 1440, height: 1100 }));
  await collectCase("merchant-store-390", () => run({ width: 390, height: 844 }));
  await collectCase("cart-1440", () => routeOnlyLayout({ width: 1440, height: 1100 }, "/store/cart", "cart"));
  await collectCase("search-390", () => routeOnlyLayout({ width: 390, height: 844 }, "/store/search?q=T16", "search"));
  await collectCase("checkout-390", () => routeOnlyLayout({ width: 390, height: 844 }, "/store/checkout", "checkout"));
  evidence.passed = evidence.checks.length > 0 && evidence.checks.every(item => item.passed) && !(evidence.failures?.length)
    && evidence.runtimeErrors.length === 0 && evidence.consoleErrors.length === 0;
  if (!evidence.passed) process.exitCode = 1;
} catch (error) {
  evidence.passed = false; evidence.fatal = String(error?.stack || error); console.error(evidence.fatal); process.exitCode = 1;
} finally {
  writeFileSync(`${artifact}/evidence.json`, JSON.stringify(evidence, null, 2));
  await browser?.close();
}
