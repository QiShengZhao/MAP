import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
const runtime = process.env.T06_PLAYWRIGHT_RUNTIME || process.env.MAP_PLAYWRIGHT_MODULE;
if (!runtime || !path.isAbsolute(runtime)) throw new Error("T06_PLAYWRIGHT_RUNTIME must be absolute");
const playwright = await import(runtime); const { chromium } = playwright.default || playwright;
const base = process.env.SHOPFRONT_T06_VERTICAL_BASE; const output = process.env.SHOPFRONT_T06_VERTICAL_ARTIFACT_DIR;
if (!base || !output) throw new Error("T06 vertical base and artifact directory are required");
fs.mkdirSync(output, { recursive: true });
const title = "T06 Professional Precision Travel Workstation Accessory Set With Extra Long Product Name";
const evidence = { checks: [], responses: [], runtimeErrors: [], consoleErrors: [], expectedConsoleErrors: [], fontSnapshots: [], failedFontRequests: [], boundingBoxes: [] };
const check = (name, value) => { const passed = Boolean(value); evidence.checks.push({ name, passed }); assert.ok(passed, name); };
const noOverflow = async (page, name) => check(`${name} no horizontal overflow`, await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1));
const dismissAnalyticsConsent = async page => {
  const deny = page.getByRole("button", { name: /Decline analytics|拒绝分析/i });
  if (await deny.count()) { await deny.first().click(); await page.waitForTimeout(150); }
  const continueWithout = page.getByRole("button", { name: /Continue without analytics|继续浏览/i });
  if (await continueWithout.count()) { await continueWithout.first().click(); await page.waitForTimeout(150); }
};
const waitForFonts = async (page, viewport, name) => {
  const startedAt = Date.now(); let waitError = null;
  try { await page.waitForFunction(() => !document.fonts || document.fonts.status !== "loading", { timeout: 4000 }); } catch (error) { waitError = error; }
  const snapshot = await page.evaluate(() => {
    const nodes = ["body", "main", "[data-pdp-title]", "[data-pdp-seller]", "[data-pdp-price-summary]", "[data-pdp-delivery-summary]"];
    return {
      status: document.fonts?.status || "unsupported",
      fonts: document.fonts ? Array.from(document.fonts).map(font => ({ family: font.family, status: font.status, weight: font.weight, style: font.style })) : [],
      computedFontFamily: Object.fromEntries(nodes.map(selector => [selector, document.querySelector(selector) ? getComputedStyle(document.querySelector(selector)).fontFamily : null])),
    };
  });
  evidence.fontSnapshots.push({ viewport: viewport.width, name, durationMs: Date.now() - startedAt, ...snapshot });
  if (waitError || snapshot.status === "loading") throw new Error(`Fonts not ready for ${viewport.width}px ${name}: status=${snapshot.status}; snapshot=${JSON.stringify(snapshot)}; cause=${waitError?.message || "font loading did not settle"}`);
};
const pdpVisualContract = async (page, viewport, name) => {
  const stage = page.locator("[data-pdp-image-stage]"); const titleNode = page.locator("[data-pdp-title]");
  await stage.waitFor(); await titleNode.waitFor();
  await page.evaluate(() => { document.querySelectorAll("*").forEach(node => { if (node instanceof HTMLElement) { node.scrollTop = 0; node.scrollLeft = 0; } }); document.scrollingElement?.scrollTo({ top: 0, left: 0, behavior: "auto" }); document.documentElement.scrollTop = 0; document.body.scrollTop = 0; });
  await page.waitForTimeout(50);
  const metrics = await stage.evaluate(node => { const rect = node.getBoundingClientRect(); const image = node.querySelector("img"); const placeholder = node.querySelector('[data-image-placeholder="true"]'); return { width: rect.width, height: rect.height, imageObjectFit: image ? getComputedStyle(image).objectFit : null, placeholder: Boolean(placeholder) }; });
  check(`${viewport.width}px ${name} PDP image stage is visible`, metrics.width > 0 && metrics.height > 0);
  if (metrics.placeholder) {
    const compactStage = viewport.width <= 639 ? metrics.height >= 96 && metrics.height <= 128 : metrics.height < metrics.width * 0.82 && metrics.height >= 340;
    check(`${viewport.width}px ${name} missing PDP stage is compact`, compactStage);
    const firstScreenFacts = await page.locator("[data-pdp-title], [data-pdp-seller], [data-pdp-price-summary], [data-pdp-delivery-summary]").evaluateAll(nodes => nodes.length >= 4 && nodes.every(node => { const rect = node.getBoundingClientRect(); return rect.top < window.innerHeight && rect.bottom > 0; }));
    check(`${viewport.width}px ${name} title seller price destination-fee enter first screen`, firstScreenFacts);
    const boxes = await page.locator("[data-pdp-image-stage], [data-pdp-title], [data-pdp-seller], [data-pdp-price-summary], [data-pdp-delivery-summary]").evaluateAll(nodes => nodes.map(node => { const rect = node.getBoundingClientRect(); return { marker: node.hasAttribute("data-pdp-image-stage") ? "stage" : node.hasAttribute("data-pdp-title") ? "title" : node.hasAttribute("data-pdp-seller") ? "seller" : node.hasAttribute("data-pdp-price-summary") ? "price" : "delivery", x: rect.x, y: rect.y, width: rect.width, height: rect.height, top: rect.top, bottom: rect.bottom }; }));
    evidence.boundingBoxes.push({ viewport: viewport.width, name, boxes });
  } else {
    check(`${viewport.width}px ${name} PDP image stage is 1:1`, Math.abs(metrics.width - metrics.height) <= 1);
  }
  check(`${viewport.width}px ${name} PDP title is visible and contained`, await titleNode.isVisible() && await titleNode.evaluate(node => node.scrollWidth <= node.clientWidth + 1 && node.scrollHeight >= node.clientHeight));
  check(`${viewport.width}px ${name} PDP seller/price/delivery summaries are visible`, await page.locator("[data-pdp-seller], [data-pdp-price-summary], [data-pdp-delivery-summary]").evaluateAll(nodes => nodes.length >= 3 && nodes.every(node => getComputedStyle(node).display !== "none")));
  check(`${viewport.width}px ${name} PDP real image uses object-contain when present`, !metrics.imageObjectFit || metrics.imageObjectFit === "contain");
  const controls = await page.locator(".marketplace-product-panel button:visible").evaluateAll(nodes => nodes.map(node => { const rect = node.getBoundingClientRect(); return { width: rect.width, height: rect.height }; }));
  check(`${viewport.width}px ${name} PDP visible controls are at least 44px`, controls.every(rect => rect.width >= 44 && rect.height >= 44));
  await noOverflow(page, `${viewport.width}px ${name} PDP`);
};
const go = (page, url) => page.goto(new URL(url, base).href, { waitUntil: "domcontentloaded", timeout: 30_000 });
const waitReady = page => page.waitForFunction(() => !document.querySelector('[aria-busy="true"]'), { timeout: 20_000 });
const browser = await chromium.launch({ channel: "chrome", headless: true, args: ["--no-proxy-server"] });
try {
  for (const viewport of [{ width: 1440, height: 1000 }, { width: 390, height: 844 }]) {
    const context = await browser.newContext({ viewport }); const page = await context.newPage(); page.setDefaultTimeout(15_000);
    await page.addInitScript(() => { localStorage.setItem("mapshop_lang", "en"); localStorage.removeItem("mapshop_cart"); });
    page.on("pageerror", e => evidence.runtimeErrors.push(e.message));
    page.on("console", m => {
      if (m.type() !== "error") return;
      if (m.text().includes("responded with a status of 422")) evidence.expectedConsoleErrors.push(m.text());
      else evidence.consoleErrors.push(m.text());
    });
    page.on("requestfailed", request => { if (request.resourceType() === "font") evidence.failedFontRequests.push({ kind: "requestfailed", url: request.url(), failure: request.failure()?.errorText || "unknown" }); });
    page.on("response", r => {
      if (r.url().includes("/v1/shop/")) evidence.responses.push({ status: r.status(), url: r.url(), method: r.request().method() });
      if (r.request().resourceType() === "font" && r.status() >= 400) evidence.failedFontRequests.push({ kind: "http", status: r.status(), url: r.url() });
    });

    await go(page, "/store/"); await page.locator("#marketplace-title").waitFor(); await waitReady(page); await dismissAnalyticsConsent(page); await waitForFonts(page, viewport, "homepage");
    check(`${viewport.width}px homepage uses real marketplace response`, evidence.responses.some(r => r.status === 200 && r.url.includes("/marketplace/products")));
    check(`${viewport.width}px homepage renders long real title`, (await page.locator("body").innerText()).includes(title));
    check(`${viewport.width}px sparse homepage shelf keeps real count, compact grid and next steps`, await page.locator('[data-shelf-density="sparse"]').count() > 0 && await page.locator('[data-shelf-end="true"]').count() > 0 && await page.locator('[data-shelf-end="true"] a[href="/store/shops"]').count() > 0);
    await noOverflow(page, `${viewport.width}px homepage`);
    await page.screenshot({ path: `${output}/home-${viewport.width}.png`, fullPage: true });

    const searchResponse = page.waitForResponse(r => r.status() === 200 && r.url().includes("/v1/shop/marketplace/products") && new URL(r.url()).searchParams.get("q") === "T06V-RED-EXACT");
    await go(page, "/store/search?q=T06V-RED-EXACT"); await searchResponse; await waitReady(page);
    const searchLink = page.locator('a[href*="/product/"]').filter({ hasText: title }).first(); await searchLink.waitFor();
    check(`${viewport.width}px search returns real exact-SKU product`, (await page.locator("body").innerText()).includes(title));
    check(`${viewport.width}px search keeps seller context`, (await searchLink.getAttribute("href"))?.includes("shop=t06v-alpha")); await noOverflow(page, `${viewport.width}px search`);

    const categoryResponse = page.waitForResponse(r => r.status() === 200 && r.url().includes("/v1/shop/marketplace/products") && new URL(r.url()).searchParams.get("category") === "t06v-vertical-precision-tools");
    await go(page, "/store/c/precision-tools"); await categoryResponse; await waitReady(page);
    const categoryLink = page.locator('a[href*="/product/"]').filter({ hasText: title }).first(); await categoryLink.waitFor(); check(`${viewport.width}px category uses server category filter`, true);
    await categoryLink.click(); await page.waitForURL(/\/product\/t06v-long-product/); await page.getByRole("heading", { level: 1, name: title, exact: true }).waitFor();
    check(`${viewport.width}px PDP preserves long title`, await page.locator("h1").innerText() === title);
    check(`${viewport.width}px PDP exposes missing-image placeholder`, await page.locator(`[role="img"][aria-label="${title}"]`).count() > 0);
    await waitForFonts(page, viewport, "missing-image long-title"); await pdpVisualContract(page, viewport, "missing-image long-title"); await page.screenshot({ path: `${output}/pdp-missing-long-${viewport.width}.png`, fullPage: true });
    await go(page, "/store/product/t06v-beta-product?shop=t06v-beta"); await page.getByRole("heading", { level: 1, name: "T06V Beta Merchant Travel Accessory", exact: true }).waitFor();
    await page.locator("[data-pdp-image-stage] img").first().waitFor({ state: "visible" });
    check(`${viewport.width}px PDP real image loads from Shopfront static asset`, await page.locator("[data-pdp-image-stage] img").first().evaluate(image => image.complete && image.naturalWidth > 0));
    check(`${viewport.width}px PDP real image does not use missing placeholder`, await page.locator("[data-pdp-image-stage] [data-image-placeholder]").count() === 0);
    await waitForFonts(page, viewport, "real-image"); await pdpVisualContract(page, viewport, "real-image"); await page.screenshot({ path: `${output}/pdp-real-image-${viewport.width}.png`, fullPage: true });
    await go(page, "/store/product/t06v-long-product?shop=t06v-alpha"); await page.getByRole("heading", { level: 1, name: title, exact: true }).waitFor();
    await page.getByRole("button", { name: "Red", exact: true }).click(); await page.getByText("SKU: T06V-RED-EXACT", { exact: true }).waitFor();
    const add = page.getByRole("button", { name: "Add to cart", exact: true }).first(); check(`${viewport.width}px exact SKU enables add`, await add.isEnabled()); await add.click();
    const drawer = page.getByRole("dialog", { name: /Your cart|Shopping cart/i }); await drawer.waitFor(); check(`${viewport.width}px cart drawer shows real product`, (await drawer.innerText()).includes(title));
    const cart = await page.evaluate(() => JSON.parse(localStorage.getItem("mapshop_cart") || "[]"));
    check(`${viewport.width}px cart stores exact product/variant/seller`, cart.length === 1 && cart[0].productId === "t06v-long-product" && cart[0].variant_id === "t06v-red" && cart[0].shop === "t06v-alpha" && cart[0].qty === 1);
    await noOverflow(page, `${viewport.width}px PDP/cart`); await page.screenshot({ path: `${output}/pdp-cart-${viewport.width}.png`, fullPage: true });
    await page.getByRole("button", { name: /Close/i }).click(); await page.locator('select[autocomplete="country"]:visible').first().selectOption("DE");
    const quoteFailure = page.locator('[role="alert"][data-status="quote-unavailable"], [role="alert"][data-status="destination-unavailable"]'); await quoteFailure.waitFor();
    check(`${viewport.width}px DE quote failure is visible and not free`, !(await quoteFailure.innerText()).match(/\b0(?:\.00)?\b|free/i));
    const invalid = await context.newPage(); await invalid.addInitScript(() => localStorage.setItem("mapshop_lang", "en")); await go(invalid, "/store/product/t06v-long-product?shop=t06v-alpha&variant=t06v-invalid"); await invalid.getByRole("alert").first().waitFor();
    check(`${viewport.width}px invalid SKU disables purchase`, await invalid.getByRole("button", { name: /Add to cart|Unavailable/i }).first().isDisabled()); await noOverflow(invalid, `${viewport.width}px invalid SKU`); await invalid.close();
    await go(page, "/store/c/empty-tools"); await waitReady(page); const empty = await page.locator("main").innerText(); check(`${viewport.width}px empty category is explicit`, !empty.includes(title) && /No products|empty/i.test(empty));
    await go(page, "/store/search?q=T06V-Beta-Merchant-Travel-Accessory"); await waitReady(page); const beta = page.locator('a[href*="/product/t06v-beta-product"]').first(); await beta.waitFor(); check(`${viewport.width}px second merchant keeps its own seller URL`, (await beta.getAttribute("href"))?.includes("shop=t06v-beta"));
    await context.close();
  }
  check("no Shopfront runtime errors", evidence.runtimeErrors.length === 0); check("no unexpected console errors", evidence.consoleErrors.length === 0); evidence.passed = true;
} catch (error) { evidence.passed = false; evidence.fatal = String(error.stack || error); console.error(evidence.fatal); process.exitCode = 1; }
finally { fs.writeFileSync(`${output}/evidence.json`, JSON.stringify(evidence, null, 2)); await browser.close(); }
