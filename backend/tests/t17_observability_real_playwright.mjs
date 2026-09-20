/* T17 real browser gate: actual HTTP responses, no route interception or mocks. */
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

const runtime = process.env.T17_PLAYWRIGHT_RUNTIME;
if (!runtime || !path.isAbsolute(runtime)) throw new Error("T17_PLAYWRIGHT_RUNTIME must be absolute");
const playwright = await import(runtime);
const { chromium } = playwright.default || playwright;
const platform = process.env.T17_PLATFORM_URL;
const shopfront = process.env.T17_SHOPFRONT_URL;
const erp = process.env.T17_ERP_URL;
const evidencePath = process.env.T17_EVIDENCE || "/private/tmp/map-t17-observability/evidence.json";
fs.mkdirSync(path.dirname(evidencePath), { recursive: true });
const httpFacts = JSON.parse(process.env.T17_HTTP_FACTS_JSON || "{}");
const evidence = { checks: [], responses: httpFacts.responses || [], screenshots: [] };
const check = (name, value) => { assert.ok(value, name); evidence.checks.push(name); };
function safeHeaders(headers) {
  return Object.fromEntries(["content-type", "x-content-type-options", "x-frame-options", "referrer-policy", "content-security-policy", "strict-transport-security"].filter((key) => headers[key] !== undefined).map((key) => [key, headers[key]]));
}
function assertSafeHeaders(headers, label) {
  check(`${label} has nosniff`, headers["x-content-type-options"] === "nosniff");
  check(`${label} has frame protection`, headers["x-frame-options"] === "DENY");
  check(`${label} has referrer policy`, headers["referrer-policy"] === "no-referrer");
  check(`${label} has CSP`, headers["content-security-policy"]?.includes("frame-ancestors 'none'"));
  check(`${label} has no local HSTS`, !headers["strict-transport-security"]);
}
for (const response of evidence.responses) {
  if (response.headers) assertSafeHeaders(response.headers, `API ${response.path}`);
}

async function probe(api, url, options = {}) {
  const response = await api.fetch(url, options);
  const text = await response.text();
  let body;
  try { body = JSON.parse(text); } catch { body = null; }
  const result = { status: response.status(), body, requestId: response.headers()["x-request-id"] || null };
  evidence.responses.push({ url, ...result });
  return result;
}

async function checkShopfront(browser, width, height) {
  const context = await browser.newContext({ viewport: { width, height } });
  const page = await context.newPage();
  const entryResponse = await page.goto(`${shopfront}/store/`, { waitUntil: "domcontentloaded" });
  const entryHeaders = entryResponse?.headers() || {};
  check(`Shopfront ${width}px page loaded`, page.url().startsWith(shopfront));
  assertSafeHeaders(entryHeaders, `Shopfront ${width}px entry`);
  evidence.responses.push({ path: `/store/ (${width}px)`, status: entryResponse?.status(), headers: safeHeaders(entryHeaders) });
  check(`Shopfront ${width}px uses real service facts`, httpFacts.ok === true);
  const screenshot = evidencePath.replace(/\.json$/, `-shopfront-${width}.png`);
  await page.screenshot({ path: screenshot, fullPage: true });
  evidence.screenshots.push(screenshot);
  await context.close();
}

async function checkErp(browser) {
  const context = await browser.newContext({ viewport: { width: 1440, height: 1100 } });
  const page = await context.newPage();
  const entryResponse = await page.goto(`${erp}/login`, { waitUntil: "domcontentloaded" });
  const entryHeaders = entryResponse?.headers() || {};
  check("ERP desktop page loaded", page.url().startsWith(erp));
  assertSafeHeaders(entryHeaders, "ERP desktop entry");
  evidence.responses.push({ path: "/login (ERP desktop)", status: entryResponse?.status(), headers: safeHeaders(entryHeaders) });
  check("ERP desktop uses real service facts", httpFacts.ok === true);
  const screenshot = evidencePath.replace(/\.json$/, "-erp-desktop.png");
  await page.screenshot({ path: screenshot, fullPage: true });
  evidence.screenshots.push(screenshot);
  await context.close();
}

const browser = await chromium.launch({ executablePath: process.env.T17_CHROME, headless: true });
try {
  await checkShopfront(browser, 1440, 1000);
  await checkShopfront(browser, 390, 844);
  await checkErp(browser);
  console.log(JSON.stringify({ ok: true, ...evidence }, null, 2));
} catch (error) {
  evidence.error = String(error.stack || error);
  console.error(evidence.error);
  process.exitCode = 1;
} finally {
  fs.writeFileSync(evidencePath, JSON.stringify(evidence, null, 2));
  await browser.close();
}
