import assert from "node:assert/strict";
import { mkdirSync, writeFileSync } from "node:fs";

const runtime = process.env.T03_SUPPORT_PLAYWRIGHT_RUNTIME || process.env.MAP_PLAYWRIGHT_MODULE || "/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright/index.mjs";
const base = process.env.T03_SUPPORT_SHOPFRONT_BASE;
const output = process.env.T03_SUPPORT_ARTIFACT_DIR || "/tmp/map-t03-support-floating-layout-20260911";
if (!base) throw new Error("T03_SUPPORT_SHOPFRONT_BASE is required");
mkdirSync(output, { recursive: true });
const playwright = await import(runtime); const { chromium } = playwright.default || playwright;
const evidence = { source: "real isolated API and Shopfront; no mock or route.fulfill", checks: [], screenshots: [], runtimeErrors: [], consoleErrors: [] };
const check = (name, value) => { const passed = Boolean(value); evidence.checks.push({ name, passed }); assert.ok(passed, name); };
const routes = [["home", "/store/", "floating"], ["cart", "/store/cart", "flow"], ["checkout", "/store/checkout", "flow"]];
const browser = await chromium.launch({ channel: "chrome", headless: true, args: ["--no-proxy-server"] });
try {
  for (const viewport of [{ width: 1440, height: 1000 }, { width: 390, height: 844 }]) {
    const context = await browser.newContext({ viewport }); const page = await context.newPage(); page.setDefaultTimeout(20_000);
    await page.addInitScript(() => { localStorage.setItem("mapshop_lang", "en"); localStorage.removeItem("mapshop_cart"); });
    page.on("pageerror", error => evidence.runtimeErrors.push({ viewport: viewport.width, message: error.message }));
    page.on("console", message => { if (message.type() === "error") evidence.consoleErrors.push({ viewport: viewport.width, message: message.text() }); });
    for (const [name, route, placement] of routes) {
      await page.goto(new URL(route, base).href, { waitUntil: "networkidle" }); await page.locator("main#shop-main").waitFor({ state: "visible" });
      const launch = page.locator(".support-launch"); await launch.waitFor({ state: "visible" });
      const layout = await launch.evaluate(node => { const style = getComputedStyle(node); const rect = node.getBoundingClientRect(); return { position: style.position, width: rect.width, height: rect.height, left: rect.left, right: rect.right, top: rect.top, bottom: rect.bottom, placement: node.getAttribute("data-support-placement") }; });
      check(`${viewport.width}px ${name} uses expected ${placement} placement`, layout.placement === placement && (placement === "flow" ? layout.position === "static" : layout.position === "fixed"));
      check(`${viewport.width}px ${name} support trigger is at least 44px`, layout.width >= 44 && layout.height >= 44);
      check(`${viewport.width}px ${name} support trigger stays inside viewport`, layout.left >= 0 && layout.right <= viewport.width && layout.top >= 0 && layout.bottom <= viewport.height);
      check(`${viewport.width}px ${name} has no horizontal overflow`, await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
      if (placement === "flow") {
        const overlaps = await page.evaluate(() => {
          const support = document.querySelector(".support-launch").getBoundingClientRect();
          const visible = node => { const rect = node.getBoundingClientRect(); const style = getComputedStyle(node); return style.display !== "none" && style.visibility !== "hidden" && rect.width > 0 && rect.height > 0; };
          return [...document.querySelectorAll("main input, main button, main select, main textarea, main a")].filter(visible).filter(node => {
            const rect = node.getBoundingClientRect(); return support.left < rect.right && support.right > rect.left && support.top < rect.bottom && support.bottom > rect.top;
          }).map(node => node.getAttribute("aria-label") || node.textContent?.trim().slice(0, 40) || node.tagName);
        });
        check(`${viewport.width}px ${name} flow support does not overlap page controls`, overlaps.length === 0);
      }
      await launch.focus(); check(`${viewport.width}px ${name} support trigger is keyboard reachable`, await launch.evaluate(node => document.activeElement === node));
      if (name === "home") {
        const cartTrigger = page.locator("[aria-controls='cart-drawer']").first(); await cartTrigger.click(); const drawer = page.locator("[data-cart-drawer]"); await drawer.waitFor({ state: "visible" });
        check(`${viewport.width}px cart drawer moves support to safe flow`, await page.locator(".support-launch").getAttribute("data-support-placement") === "flow" && await page.locator(".support-launch").evaluate(node => getComputedStyle(node).position) === "static");
        await page.locator("[data-cart-drawer-close]").click();
        check(`${viewport.width}px cart drawer close keeps trigger focus`, await cartTrigger.evaluate(node => document.activeElement === node));
      }
      await page.screenshot({ path: `${output}/${name}-${viewport.width}.png`, fullPage: true }); evidence.screenshots.push(`${output}/${name}-${viewport.width}.png`);
    }
    await context.close();
  }
  check("real browser has no unexpected runtime errors", evidence.runtimeErrors.length === 0); check("real browser has no unexpected console errors", evidence.consoleErrors.length === 0); evidence.passed = true;
} catch (error) { evidence.passed = false; evidence.fatal = String(error?.stack || error); process.exitCode = 1; }
finally { writeFileSync(`${output}/evidence.json`, JSON.stringify(evidence, null, 2)); await browser.close(); }
