import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { mkdir, writeFile } from "node:fs/promises";

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.MAP_PLAYWRIGHT_MODULE || "/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright");
const base = process.env.VISUAL_ASSETS_BASE || "http://127.0.0.1:5598/store/";
const output = process.env.VISUAL_ASSETS_EVIDENCE || `/tmp/map-visual-assets-${Date.now()}`;
assert(["127.0.0.1", "localhost"].includes(new URL(base).hostname), "Acceptance only targets a local Shopfront");
await mkdir(output, { recursive: true });
const evidence = { source: "real API; no route.fulfill", base, checks: [], responses: [], runtimeErrors: [], consoleErrors: [], screenshots: [] };
const check = (name, value) => { evidence.checks.push({ name, passed: Boolean(value) }); assert.ok(value, name); };
const browser = await chromium.launch({ headless: true, channel: "chrome" });
try {
  for (const viewport of [{ name: "desktop", width: 1440, height: 1000 }, { name: "mobile", width: 390, height: 844 }]) {
    const context = await browser.newContext({ viewport: { width: viewport.width, height: viewport.height }, locale: "en-US" });
    const page = await context.newPage();
    page.on("pageerror", error => evidence.runtimeErrors.push(`${viewport.name}: ${error.message}`));
    page.on("console", message => { if (message.type() === "error") evidence.consoleErrors.push(`${viewport.name}: ${message.text()}`); });
    page.on("response", response => { if (response.url().includes("/v1/shop/") || response.url().includes("marketplace/")) evidence.responses.push({ url: response.url(), status: response.status(), type: response.request().resourceType() }); });
    await page.addInitScript(() => localStorage.setItem("mapshop_lang", "en"));
    await page.goto(new URL("", base).toString(), { waitUntil: "domcontentloaded", timeout: 30_000 });
    await page.locator("#marketplace-title").waitFor({ state: "visible" });
    await page.waitForFunction(() => ![...document.querySelectorAll('[aria-busy="true"]')].length, { timeout: 30_000 });
    const art = page.locator(".marketplace-intro-art");
    check(`${viewport.name}: decorative hero is loaded`, await art.evaluate(img => img.complete && img.naturalWidth > 0));
    check(`${viewport.name}: browser selected responsive AVIF`, await art.evaluate(img => img.currentSrc.endsWith(".avif")));
    check(`${viewport.name}: hero has responsive source hints`, await art.getAttribute("srcset") !== null && await art.getAttribute("sizes") === "(max-width: 639px) 100vw, 61vw");
    check(`${viewport.name}: decorative hero remains hidden from assistive tech`, await art.getAttribute("alt") === "" && await art.getAttribute("aria-hidden") === "true");
    check(`${viewport.name}: hero preserves intrinsic dimensions`, await art.evaluate(img => img.width > 0 && img.height > 0));
    check(`${viewport.name}: hero resource has transfer evidence`, await art.evaluate(img => performance.getEntriesByName(img.currentSrc).some(entry => entry.transferSize > 0 || entry.decodedBodySize > 0)));
    check(`${viewport.name}: no horizontal overflow`, await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth));
    await page.screenshot({ path: `${output}/home-${viewport.name}-asset-crop.png`, fullPage: true, animations: "disabled" });
    evidence.screenshots.push(`${output}/home-${viewport.name}-asset-crop.png`);
    await context.close();
  }
  evidence.passed = evidence.checks.every(item => item.passed) && evidence.runtimeErrors.length === 0 && evidence.consoleErrors.length === 0;
} catch (error) {
  evidence.passed = false;
  evidence.fatal = String(error.stack || error);
  console.error(evidence.fatal);
  process.exitCode = 1;
} finally {
  await writeFile(`${output}/evidence.json`, JSON.stringify(evidence, null, 2));
  await browser.close();
}
