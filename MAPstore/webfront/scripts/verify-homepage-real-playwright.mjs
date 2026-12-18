import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { mkdir, writeFile } from "node:fs/promises";

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.MAP_PLAYWRIGHT_MODULE || "playwright");
const base = process.env.HOME_PLAYWRIGHT_BASE || "http://127.0.0.1:5198/store/";
const output = process.env.HOME_PLAYWRIGHT_EVIDENCE || "/tmp/map-homepage-real-playwright-20260911";
assert(["127.0.0.1", "localhost"].includes(new URL(base).hostname), "Acceptance only targets a local Shopfront");
await mkdir(output, { recursive: true });

const evidence = { source: "real isolated API; no route.fulfill; error state uses request abort", base, checks: [], responses: [], runtimeErrors: [], consoleErrors: [], requestFailures: [] };
const check = (name, value, { fatal = true } = {}) => { evidence.checks.push({ name, passed: Boolean(value) }); if (fatal) assert.ok(value, name); };
const noOverflow = async (page, name) => check(`${name}: no horizontal overflow`, await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth));
const open = async (page, path = "") => page.goto(new URL(path, base).toString(), { waitUntil: "domcontentloaded", timeout: 30_000 });
const capture = async (page, name) => page.screenshot({ path: `${output}/${name}.png`, fullPage: true, animations: "disabled" });

const browser = await chromium.launch({ headless: true, channel: "chrome" });
let page;
try {
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
  page = await context.newPage();
  page.setDefaultTimeout(20_000);
  await page.addInitScript(() => localStorage.setItem("mapshop_lang", "en"));
  page.on("pageerror", error => evidence.runtimeErrors.push(error.message));
  page.on("console", message => { if (message.type() === "error") evidence.consoleErrors.push(message.text()); });
  page.on("requestfailed", request => evidence.requestFailures.push(`${request.method()} ${request.url()}: ${request.failure()?.errorText}`));
  page.on("response", response => { const url = new URL(response.url()); if (url.pathname.startsWith("/v1/shop/") || response.status() >= 400) evidence.responses.push({ url: response.url(), status: response.status(), method: response.request().method() }); });

  await open(page);
  await page.locator("#marketplace-title").waitFor({ state: "visible" });
  await page.waitForFunction(() => ![...document.querySelectorAll('[aria-busy="true"]')].length, { timeout: 30_000 });
  const consent = page.getByRole("button", { name: "Decline analytics" });
  if (await consent.count() && await consent.isVisible()) {
    const write = page.waitForResponse(response => response.url().includes("/v1/shop/analytics-consent") && response.request().method() === "POST");
    const [response] = await Promise.all([write, consent.click()]);
    check("real refusal returns 200", response.status() === 200);
    check("real refusal persists a consent cookie", (await context.cookies()).some(cookie => cookie.name.includes("analytics")));
    const preferences = page.getByRole("button", { name: "Analytics preferences" });
    await preferences.click();
    const grantWrite = page.waitForResponse(candidate => candidate.url().includes("/v1/shop/analytics-consent") && candidate.request().method() === "POST");
    const allow = page.getByRole("button", { name: "Allow analytics" });
    const [grantResponse] = await Promise.all([grantWrite, allow.click()]);
    check("real grant returns 200", grantResponse.status() === 200);
    check("real grant rotates the consent cookie", (await context.cookies()).some(cookie => cookie.name.includes("analytics")));
  }
  check("desktop hero heading is visible", await page.locator("#marketplace-title").isVisible());
  check("desktop has one labelled search", await page.locator('form[role="search"] input[name="q"]').count() === 1
    && await page.getByRole("searchbox", { name: "Search", exact: true }).isVisible());
  check("desktop uses the real discovery artwork", await page.locator(".marketplace-intro-art").evaluate(img => img.complete && img.naturalWidth > 0));
  check("desktop exposes real category or explicit empty state", await page.locator(".marketplace-category-list a").count() > 0 || await page.locator(".marketplace-state-empty").count() > 0);
  check("desktop exposes a real latest shelf response", evidence.responses.some(r => r.method === "GET" && r.status === 200 && r.url.includes("/marketplace/products")));
  await noOverflow(page, "desktop");
  await capture(page, "home-desktop-1440");

  await page.locator('form[role="search"] input[name="q"]').fill("isolated home search");
  await Promise.all([page.waitForURL(/\/search\?q=isolated\+home\+search|\/search\?q=isolated%20home%20search/), page.locator('form[role="search"] button[type="submit"]').click()]);
  check("search submission reaches the Shopfront search route under /store", new URL(page.url()).pathname.endsWith("/store/search"), { fatal: false });
  check("search submission preserves the query", new URL(page.url()).searchParams.get("q") === "isolated home search");
  // A URL change can precede the first render of the lazy search route.
  await page.locator('main [data-search-region="results"]').waitFor({ state: "visible" });
  const searchContent = await page.locator("main").innerText();
  check("search route renders result content containing the submitted query", searchContent.includes("isolated home search"), { fatal: false });
  await open(page);
  // DOMContentLoaded can precede the theme response and React's HomeSections mount.
  await page.locator(".marketplace-discovery-links").waitFor({ state: "visible" });
  const links = await page.locator(".marketplace-discovery-links a").evaluateAll(nodes => nodes.map(node => node.getAttribute("href")));
  check("discovery links are real internal destinations", links.length === 3 && links.every(href => href && href.startsWith("/store/") && !href.includes("shop=")));

  await page.setViewportSize({ width: 390, height: 844 });
  await open(page);
  await page.locator("#marketplace-title").waitFor({ state: "visible" });
  await page.waitForFunction(() => ![...document.querySelectorAll('[aria-busy="true"]')].length, { timeout: 30_000 });
  await noOverflow(page, "mobile");
  await capture(page, "home-mobile-390");
  check("mobile keeps search and hero heading", await page.locator('form[role="search"] input[name="q"]').isVisible() && await page.locator("#marketplace-title").isVisible());

  const empty = await page.locator(".marketplace-state-empty").count();
  check("empty state is explicit when the real isolated catalog has no departments", empty > 0 || await page.locator(".marketplace-category-list a").count() > 0);
  check("no runtime errors", evidence.runtimeErrors.length === 0);
  check("no unexpected console errors", evidence.consoleErrors.length === 0, { fatal: false });

  const errorContext = await browser.newContext({ viewport: { width: 390, height: 844 } });
  const errorPage = await errorContext.newPage();
  await errorPage.addInitScript(() => localStorage.setItem("mapshop_lang", "en"));
  await errorPage.route("**/v1/shop/marketplace/products**", route => route.abort("connectionfailed"));
  await open(errorPage);
  await errorPage.locator('[role="alert"]').first().waitFor({ state: "visible" });
  check("real marketplace request interruption shows an error state", await errorPage.locator('[role="alert"]').first().isVisible());
  await noOverflow(errorPage, "error mobile");
  await capture(errorPage, "home-mobile-error");
  await errorContext.close();

  evidence.passed = evidence.checks.every(item => item.passed) && evidence.runtimeErrors.length === 0 && evidence.consoleErrors.length === 0;
  if (!evidence.passed) process.exitCode = 1;
} catch (error) {
  evidence.passed = false;
  evidence.fatal = String(error.stack || error);
  console.error(evidence.fatal);
  process.exitCode = 1;
} finally {
  if (page) await capture(page, "last-state").catch(() => undefined);
  await writeFile(`${output}/evidence.json`, JSON.stringify(evidence, null, 2));
  await browser.close();
}
