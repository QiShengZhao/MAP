import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { mkdir, writeFile } from "node:fs/promises";

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.MAP_PLAYWRIGHT_MODULE || "/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright");
const base = process.env.SHOPFRONT_A11Y_BASE || "http://127.0.0.1:5798/store/";
const output = process.env.SHOPFRONT_A11Y_EVIDENCE || `/tmp/map-shopfront-a11y-${Date.now()}`;
assert(["127.0.0.1", "localhost"].includes(new URL(base).hostname), "Acceptance only targets a local Shopfront");
await mkdir(output, { recursive: true });

const evidence = { source: "real API; no route.fulfill", base, checks: [], runtimeErrors: [], consoleErrors: [], screenshots: [] };
const check = (name, value) => { evidence.checks.push({ name, passed: Boolean(value) }); assert.ok(value, name); };
const noOverflow = async (page, name) => check(`${name}: no horizontal overflow`, await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth));
const capture = async (page, name) => { const file = `${output}/${name}.png`; await page.screenshot({ path: file, fullPage: true, animations: "disabled" }); evidence.screenshots.push(file); };
const tabTo = async (page, selector) => {
  for (let i = 0; i < 40; i += 1) {
    if (await page.locator(selector).evaluate(el => el === document.activeElement)) return true;
    await page.keyboard.press("Tab");
  }
  return false;
};

const browser = await chromium.launch({ headless: true, channel: "chrome" });
try {
  for (const viewport of [{ name: "desktop", width: 1440, height: 1000 }, { name: "mobile", width: 390, height: 844 }]) {
    const context = await browser.newContext({ viewport: { width: viewport.width, height: viewport.height }, locale: "en-US" });
    const page = await context.newPage();
    page.on("pageerror", error => evidence.runtimeErrors.push(`${viewport.name}: ${error.message}`));
    page.on("console", message => { if (message.type() === "error") evidence.consoleErrors.push(`${viewport.name}: ${message.text()}`); });
    await page.addInitScript(() => { localStorage.setItem("mapshop_lang", "en"); });
    await page.goto(new URL("", base).toString(), { waitUntil: "domcontentloaded", timeout: 30_000 });
    await page.locator("#marketplace-title").waitFor({ state: "visible" });
    await page.waitForFunction(() => ![...document.querySelectorAll('[aria-busy="true"]')].length, { timeout: 30_000 });
    await page.evaluate(() => document.documentElement.setAttribute("dir", "rtl"));
    check(`${viewport.name}: RTL document is active`, await page.locator("html[dir=rtl]").count() === 1);
    const input = page.locator('form[role="search"] input[name="q"]');
    const submit = page.locator('form[role="search"] button[type="submit"]');
    check(`${viewport.name}: keyboard reaches search input`, await tabTo(page, 'form[role="search"] input[name="q"]'));
    check(`${viewport.name}: search input has visible keyboard focus`, await page.evaluate(() => { const el = document.activeElement; const style = getComputedStyle(el); return el?.matches(":focus-visible") && style.outlineStyle !== "none" && style.outlineWidth !== "0px"; }));
    check(`${viewport.name}: search controls meet 44px touch height`, await input.evaluate(el => el.getBoundingClientRect().height >= 44) && await submit.evaluate(el => el.getBoundingClientRect().height >= 44));
    await page.keyboard.press("Tab");
    check(`${viewport.name}: submit button has visible keyboard focus`, await page.evaluate(() => { const el = document.activeElement; const style = getComputedStyle(el); return el?.matches(":focus-visible") && style.outlineStyle !== "none" && style.outlineWidth !== "0px"; }));
    const cards = page.locator(".marketplace-product-card");
    if (await cards.count()) check(`${viewport.name}: product card content stays within card`, await cards.evaluateAll(nodes => nodes.every(node => { const title = node.querySelector("h3"); return node.scrollWidth <= node.clientWidth && (!title || title.scrollWidth <= title.clientWidth); })));
    await noOverflow(page, viewport.name);
    await page.emulateMedia({ reducedMotion: "reduce" });
    check(`${viewport.name}: reduced motion disables marketplace transitions`, await page.locator(".marketplace-product-card").first().evaluate(el => parseFloat(getComputedStyle(el).transitionDuration) <= 0.001 && parseFloat(getComputedStyle(el).animationDuration) <= 0.001));
    await capture(page, `home-${viewport.name}-rtl-keyboard`);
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
