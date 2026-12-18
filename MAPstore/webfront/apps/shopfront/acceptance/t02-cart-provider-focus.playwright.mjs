import assert from "node:assert/strict";
import fs from "node:fs";

const runtime = process.env.T02_CART_FOCUS_PLAYWRIGHT_RUNTIME || process.env.MAP_PLAYWRIGHT_MODULE || "/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright/index.mjs";
const base = process.env.T02_CART_FOCUS_SHOPFRONT_BASE;
const output = process.env.T02_CART_FOCUS_ARTIFACT_DIR || "/tmp/map-t02-cart-provider-focus-20260911";
if (!base) throw new Error("T02_CART_FOCUS_SHOPFRONT_BASE is required");
fs.mkdirSync(output, { recursive: true });
const playwright = await import(runtime); const { chromium } = playwright.default || playwright;
const evidence = { source: "real isolated API and Shopfront; no mock or route.fulfill", checks: [], routes: [], runtimeErrors: [], consoleErrors: [], screenshots: [] };
const check = (name, value) => { const passed = Boolean(value); evidence.checks.push({ name, passed }); assert.ok(passed, name); };
const waitForFocus = (page, selector) => page.waitForFunction(target => document.activeElement === document.querySelector(target), selector);
const routes = [["homepage", "/store/"], ["search", "/store/search?q=T06V-RED-EXACT"], ["pdp", "/store/product/t06v-long-product?shop=t06v-alpha"], ["checkout", "/store/checkout"]];
const browser = await chromium.launch({ channel: "chrome", headless: true, args: ["--no-proxy-server"] });
try {
  for (const viewport of [{ width: 1440, height: 1000 }, { width: 390, height: 844 }]) {
    const context = await browser.newContext({ viewport }); const page = await context.newPage(); page.setDefaultTimeout(20_000);
    await page.addInitScript(() => { localStorage.setItem("mapshop_lang", "en"); localStorage.removeItem("mapshop_cart"); });
    page.on("pageerror", error => evidence.runtimeErrors.push({ viewport: viewport.width, message: error.message }));
    page.on("console", message => { if (message.type() === "error") evidence.consoleErrors.push({ viewport: viewport.width, message: message.text() }); });
    for (const [name, route] of routes) {
      await page.goto(new URL(route, base).href, { waitUntil: "load", timeout: 30_000 }); await page.locator("main#shop-main").waitFor({ state: "visible" }); await page.waitForFunction(() => document.readyState === "complete");
      const ready = await page.evaluate(() => ({ readyState: document.readyState, main: document.querySelectorAll("main#shop-main").length, loading: document.querySelectorAll('[aria-busy="true"]').length, content: document.querySelectorAll("main#shop-main > *").length, heading: document.querySelectorAll("main h1, main [role=heading]").length, explicitState: document.querySelectorAll("main [role=status], main [role=alert]").length }));
      evidence.routes.push({ viewport: viewport.width, name, route, ready });
      check(`${viewport.width}px ${name} page ready with main`, ready.main === 1 && ready.loading === 0 && ready.content > 0);
      check(`${viewport.width}px ${name} has no provider crash`, !evidence.runtimeErrors.some(error => /useCart must be used within CartProvider/.test(error.message)));
      if (name === "checkout") {
        const review = page.getByRole("link", { name: "Review cart", exact: true });
        await review.focus();
        await page.keyboard.press("Enter");
        await page.waitForURL(url => url.pathname === "/store/cart");
        check(`${viewport.width}px checkout keyboard navigation returns to cart`, await page.locator(".cart-page").isVisible());
      }
      const trigger = page.getByRole("button", { name: /cart/i }).first(); await trigger.focus(); await trigger.click();
      const drawer = page.locator("[data-cart-drawer]"); await drawer.waitFor({ state: "visible" }); check(`${viewport.width}px ${name} drawer opens from real cart trigger`, await drawer.isVisible()); await waitForFocus(page, "[data-cart-drawer-close]"); check(`${viewport.width}px ${name} drawer focuses close control`, await page.locator("[data-cart-drawer-close]").evaluate(node => document.activeElement === node));
      await page.locator("[data-cart-drawer-close]").click(); await waitForFocus(page, "[aria-controls='cart-drawer']"); check(`${viewport.width}px ${name} close button restores focus`, await trigger.evaluate(node => document.activeElement === node));
      await trigger.click(); await drawer.waitFor({ state: "visible" }); await waitForFocus(page, "[data-cart-drawer-close]"); await page.locator("[data-cart-drawer-backdrop]").click({ position: { x: 5, y: 5 } }); await waitForFocus(page, "[aria-controls='cart-drawer']"); check(`${viewport.width}px ${name} backdrop restores focus`, await trigger.evaluate(node => document.activeElement === node));
      await trigger.click(); await drawer.waitFor({ state: "visible" }); await waitForFocus(page, "[data-cart-drawer-close]"); await page.keyboard.press("Escape"); await waitForFocus(page, "[aria-controls='cart-drawer']"); check(`${viewport.width}px ${name} Escape restores focus`, await trigger.evaluate(node => document.activeElement === node));
    }
    await context.close();
  }
  check("all real routes have no useCart provider runtime crash", !evidence.runtimeErrors.some(error => /useCart must be used within CartProvider/.test(error.message))); evidence.passed = true;
} catch (error) { evidence.passed = false; evidence.fatal = String(error.stack || error); process.exitCode = 1; }
finally { fs.writeFileSync(`${output}/evidence.json`, JSON.stringify(evidence, null, 2)); await browser.close(); }
