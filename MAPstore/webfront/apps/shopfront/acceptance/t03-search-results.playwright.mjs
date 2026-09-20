import assert from "node:assert/strict";
import { mkdirSync, writeFileSync } from "node:fs";

const runtime = process.env.T03_SEARCH_PLAYWRIGHT_RUNTIME || process.env.MAP_PLAYWRIGHT_MODULE || "/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright/index.mjs";
const { chromium } = await import(runtime);
const base = process.env.T03_SEARCH_SHOPFRONT || "http://127.0.0.1:5837";
const artifact = process.env.T03_SEARCH_ARTIFACT_DIR || `/tmp/map-t03-search-results-${Date.now()}`;
mkdirSync(artifact, { recursive: true });
const evidence = { checks: [], screenshots: [], responses: [], requests: [], runtimeErrors: [], consoleErrors: [], expectedConsoleErrors: [], failures: [], restrictions: { routeFulfill: false, mock: false, charge: false, deploy: false, git: false } };
const check = (name, value, detail = "") => { const passed = Boolean(value); evidence.checks.push({ name, passed, ...(detail ? { detail } : {}) }); if (!passed) evidence.failures.push({ name, ...(detail ? { detail } : {}) }); };
const target = (url) => new URL(url).searchParams;
const go = (page, path) => page.goto(new URL(path, base).href, { waitUntil: "domcontentloaded", timeout: 30_000 });

async function runViewport(viewport) {
  const context = await browser.newContext({ viewport });
  await context.addInitScript(() => {
    localStorage.setItem("mapshop_lang", "en");
    localStorage.removeItem("mapshop_cart");
    localStorage.setItem("mapshop.analytics.consent-dismissed", "1");
  });
  const page = await context.newPage();
  page.setDefaultTimeout(15_000);
  const requestStart = evidence.requests.length;
  let faultInjected = false;
  page.on("pageerror", error => evidence.runtimeErrors.push(`${viewport.width}: ${error.message}`));
  page.on("console", message => {
    if (message.type() !== "error") return;
    if (faultInjected && message.text().includes("net::ERR_FAILED")) evidence.expectedConsoleErrors.push(`${viewport.width}: ${message.text()}`);
    else evidence.consoleErrors.push(`${viewport.width}: ${message.text()}`);
  });
  page.on("request", request => {
    const url = new URL(request.url());
    if (url.pathname === "/v1/shop/marketplace/products") evidence.requests.push({ viewport: viewport.width, url: request.url(), method: request.method() });
  });
  page.on("response", response => {
    const url = new URL(response.url());
    if (url.pathname === "/v1/shop/marketplace/products") evidence.responses.push({ viewport: viewport.width, url: response.url(), method: response.request().method(), status: response.status() });
  });

  await go(page, "/store/search?q=T06V-RED-EXACT&currency=USD");
  await page.locator('[data-search-region="results"]').first().waitFor();
  const exactResponse = evidence.responses.slice().reverse().find(item => item.viewport === viewport.width && item.status === 200 && target(item.url).get("q") === "T06V-RED-EXACT");
  check(`${viewport.width}px exact SKU uses a real 200 search response`, Boolean(exactResponse), JSON.stringify(exactResponse));
  const exactResultRegion = page.locator('[data-search-region="results"]');
  const exactResultCards = exactResultRegion.locator('.marketplace-product-card');
  const exactState = await exactResultRegion.getAttribute("data-search-state");
  const exactCardCount = await exactResultCards.count();
  check(`${viewport.width}px exact SKU stays a truthful zero result when Catalog returns zero`, exactState === null && exactCardCount === 0 && await page.locator('[data-search-state="empty"] > [data-search-region="results"]').count() === 1 && await page.locator('section[data-search-state="suggestions"][data-search-region="recommendations"]').count() === 1, JSON.stringify({ exactState, exactCardCount, resultText: (await exactResultRegion.innerText()).slice(0, 500), bodyText: (await page.locator("body").innerText()).slice(0, 1200) }));
  check(`${viewport.width}px exact SKU never renders the fallback item as a search hit`, await page.locator('[data-search-region="results"] .marketplace-product-card').count() === 0);
  check(`${viewport.width}px exact SKU URL conditions remain intact`, target(page.url()).get("q") === "T06V-RED-EXACT" && target(page.url()).get("currency") === "USD");
  check(`${viewport.width}px exact SKU has no horizontal overflow`, await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
  await page.screenshot({ path: `${artifact}/search-exact-${viewport.width}.png`, fullPage: true });

  await go(page, "/store/search?q=T06%20Professional%20Precision&currency=USD");
  await page.locator('[data-search-region="results"]').first().waitFor();
  check(`${viewport.width}px real catalog product query renders a search hit`, await page.locator('[data-search-state="results"] [data-search-region="results"] .marketplace-product-card').count() > 0 && (await page.locator("body").innerText()).includes("T06 Professional Precision Travel Workstation Accessory Set"));
  check(`${viewport.width}px sparse search results use a compact density marker and end note`, await page.locator('[data-search-state="results"] [data-search-density="sparse"]').count() === 1 && await page.locator('[data-search-end="results"]').count() === 1);

  const zeroPath = "/store/search?q=T06V-NOT-FOUND&brand=T06-no-match&currency=USD";
  const zeroRequestStart = evidence.requests.length;
  await go(page, zeroPath);
  await page.locator('[data-search-state="empty"]').waitFor();
  await page.locator('[data-search-state="suggestions"]').waitFor();
  const zeroRequests = evidence.requests.slice(zeroRequestStart).filter(item => item.viewport === viewport.width);
  const primaryRequest = zeroRequests.find(item => target(item.url).get("q") === "T06V-NOT-FOUND");
  const recommendationRequest = zeroRequests.find(item => target(item.url).get("q") === null);
  check(`${viewport.width}px zero result keeps the real query request`, Boolean(primaryRequest));
  check(`${viewport.width}px zero result is explicitly counted as zero`, await page.locator('[data-search-region="results"]').getAttribute("data-result-count") === "0");
  check(`${viewport.width}px zero result has no product in search results`, await page.locator('[data-search-region="results"] .marketplace-product-card').count() === 0);
  check(`${viewport.width}px suggestions are separately labelled`, await page.locator('[data-search-state="suggestions"] [data-search-region="recommendations"]').count() === 1 && await page.getByRole("heading", { name: "Related suggestions" }).isVisible());
  check(`${viewport.width}px suggestions do not keep the zero-result filter`, Boolean(recommendationRequest) && target(recommendationRequest.url).get("brand") === null && target(recommendationRequest.url).get("q") === null);
  check(`${viewport.width}px recommendation cards do not carry search evidence`, await page.locator('[data-search-region="recommendations"] [role="note"]').count() === 0);
  check(`${viewport.width}px sparse recommendations show an honest end note and real navigation`, await page.locator('[data-search-state="suggestions"] [data-search-density="sparse"]').count() === 1 && await page.locator('[data-search-end="recommendations"]').count() === 1 && await page.locator('[data-search-end="recommendations"] a[href="/store/shops"]').count() === 1);
  check(`${viewport.width}px zero result URL conditions remain intact`, target(page.url()).get("q") === "T06V-NOT-FOUND" && target(page.url()).get("brand") === "T06-no-match" && target(page.url()).get("currency") === "USD");
  check(`${viewport.width}px zero result has no horizontal overflow`, await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
  await page.screenshot({ path: `${artifact}/search-zero-with-suggestions-${viewport.width}.png`, fullPage: true });

  let failNextSearch = true;
  await page.route("**/v1/shop/marketplace/products**", route => {
    if (failNextSearch && target(route.request().url()).get("q") === "T06 Professional Precision") {
      failNextSearch = false;
      faultInjected = true;
      return route.abort("failed");
    }
    return route.continue();
  });
  await go(page, "/store/search?q=T06%20Professional%20Precision&currency=USD");
  await page.locator('[data-status="error"]').waitFor();
  check(`${viewport.width}px search outage is an explicit error state`, await page.locator('[data-status="error"]').getAttribute("data-status") === "error" && await page.locator('[data-search-region="recommendations"]').count() === 0);
  check(`${viewport.width}px search outage preserves URL conditions`, target(page.url()).get("q") === "T06 Professional Precision" && target(page.url()).get("currency") === "USD");
  await page.getByRole("button", { name: "Try again" }).click();
  await page.locator('[data-search-region="results"]').first().waitFor();
  check(`${viewport.width}px search recovers through the real API`, await page.locator('[data-search-region="results"] .marketplace-product-card').count() === 1 && (await page.locator("body").innerText()).includes("T06 Professional Precision Travel Workstation Accessory Set"));
  check(`${viewport.width}px recovered search has no horizontal overflow`, await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
  await page.screenshot({ path: `${artifact}/search-recovered-${viewport.width}.png`, fullPage: true });
  await context.close();
}

let browser;
try {
  browser = await chromium.launch({ channel: "chrome", headless: true, args: ["--no-proxy-server"] });
  await runViewport({ width: 1440, height: 1000 });
  await runViewport({ width: 390, height: 844 });
  check("no Shopfront runtime errors", evidence.runtimeErrors.length === 0, JSON.stringify(evidence.runtimeErrors));
  check("no unexpected console errors", evidence.consoleErrors.length === 0, JSON.stringify(evidence.consoleErrors));
  evidence.passed = evidence.failures.length === 0;
  if (!evidence.passed) throw new Error(`T03 search cases failed: ${JSON.stringify(evidence.failures)}`);
} catch (error) {
  evidence.passed = false;
  evidence.fatal = String(error?.stack || error);
  console.error(evidence.fatal);
  process.exitCode = 1;
} finally {
  writeFileSync(`${artifact}/evidence.json`, JSON.stringify(evidence, null, 2));
  await browser?.close();
}
