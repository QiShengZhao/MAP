/* T17 local performance gate for real built assets and real browser pages. */
import assert from "node:assert/strict";
import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import zlib from "node:zlib";

const runtime = process.env.T17_PLAYWRIGHT_RUNTIME;
if (!runtime || !path.isAbsolute(runtime)) throw new Error("T17_PLAYWRIGHT_RUNTIME must be absolute");
const playwright = await import(runtime);
const { chromium } = playwright.default || playwright;
const ROOT = path.resolve(path.dirname(new URL(import.meta.url).pathname), "../..");
const builds = { shopfront: path.join(ROOT, "MAPstore/static/store"), erp: path.join(ROOT, "MAPstore/static/erp") };
const evidencePath = process.env.T17_PERFORMANCE_EVIDENCE || "/private/tmp/map-t17-performance/evidence.json";
fs.mkdirSync(path.dirname(evidencePath), { recursive: true });
const report = { gate: [], build: {}, pages: [], screenshots: [] };
const check = (name, ok, details = {}) => { report.gate.push({ name, ok: Boolean(ok), ...details }); if (!ok) throw new Error(`${name}: ${JSON.stringify(details)}`); };

function filesUnder(root) {
  const result = [];
  for (const entry of fs.readdirSync(root, { withFileTypes: true })) {
    const full = path.join(root, entry.name);
    if (entry.isDirectory()) result.push(...filesUnder(full));
    else result.push(full);
  }
  return result;
}

function analyzeBuild(name, root) {
  const files = filesUnder(root).map((file) => {
    const data = fs.readFileSync(file);
    const ext = path.extname(file).toLowerCase();
    return { path: path.relative(root, file), ext, bytes: data.length, gzip_bytes: zlib.gzipSync(data).length, sha256: crypto.createHash("sha256").update(data).digest("hex") };
  });
  const chunks = files.filter((file) => [".js", ".css"].includes(file.ext));
  const duplicateGroups = Object.values(Object.groupBy(chunks, (file) => file.sha256)).filter((group) => group.length > 1);
  const maps = files.filter((file) => file.ext === ".map");
  const overJs = chunks.filter((file) => file.ext === ".js" && file.bytes > 250 * 1024);
  const overCss = chunks.filter((file) => file.ext === ".css" && file.bytes > 150 * 1024);
  const overImages = files.filter((file) => [".png", ".jpg", ".jpeg", ".webp", ".avif"].includes(file.ext) && file.bytes > 5 * 1024 * 1024);
  const result = { files, counts: { total: files.length, js: files.filter((f) => f.ext === ".js").length, css: files.filter((f) => f.ext === ".css").length, images: files.filter((f) => [".png", ".jpg", ".jpeg", ".webp", ".avif"].includes(f.ext)).length }, duplicate_groups: duplicateGroups, sourcemaps: maps, budgets: { max_js_bytes: 250 * 1024, max_css_bytes: 150 * 1024, max_image_bytes: 5 * 1024 * 1024, oversized_js: overJs, oversized_css: overCss, oversized_images: overImages } };
  report.build[name] = result;
  check(`${name} has no source maps`, maps.length === 0, { count: maps.length });
  check(`${name} has no duplicate JS/CSS chunks`, duplicateGroups.length === 0, { groups: duplicateGroups });
  check(`${name} JS chunks fit local budget`, overJs.length === 0, { files: overJs });
  check(`${name} CSS chunks fit local budget`, overCss.length === 0, { files: overCss });
  check(`${name} images fit local budget`, overImages.length === 0, { files: overImages });
}
analyzeBuild("shopfront", builds.shopfront);
analyzeBuild("erp", builds.erp);

async function capturePage(browser, app, url, viewport, screenshotName) {
  const context = await browser.newContext({ viewport });
  const page = await context.newPage();
  await page.addInitScript(() => {
    window.__t17 = { lcp: null, cls: 0, long_task_ms: 0, long_task_count: 0 };
    try { new PerformanceObserver((list) => { for (const entry of list.getEntries()) window.__t17.lcp = entry.startTime; }).observe({ type: "largest-contentful-paint", buffered: true }); } catch {}
    try { new PerformanceObserver((list) => { for (const entry of list.getEntries()) if (!entry.hadRecentInput) window.__t17.cls += entry.value; }).observe({ type: "layout-shift", buffered: true }); } catch {}
    try { new PerformanceObserver((list) => { for (const entry of list.getEntries()) { window.__t17.long_task_ms += entry.duration; window.__t17.long_task_count += 1; } }).observe({ type: "longtask", buffered: true }); } catch {}
  });
  const responses = [];
  page.on("response", (response) => { if (response.request().resourceType() !== "document") responses.push({ url: response.url(), status: response.status(), resource_type: response.request().resourceType() }); });
  const started = performance.now();
  const documentResponse = await page.goto(`${app}${url}`, { waitUntil: "domcontentloaded", timeout: 30000 });
  await page.waitForTimeout(1200);
  const data = await page.evaluate(() => {
    const navigation = performance.getEntriesByType("navigation")[0];
    const resources = performance.getEntriesByType("resource").map((entry) => ({ name: entry.name, initiatorType: entry.initiatorType, transferSize: entry.transferSize || 0, encodedBodySize: entry.encodedBodySize || 0, decodedBodySize: entry.decodedBodySize || 0, duration: entry.duration || 0 })).filter((entry) => /\/assets\/|\/images\//.test(entry.name));
    const images = Array.from(document.images).map((image) => ({ src: image.currentSrc || image.src, loading: image.loading, fetchpriority: image.getAttribute("fetchpriority") || image.fetchPriority || "", width: image.naturalWidth, height: image.naturalHeight }));
    return { navigation: navigation ? { domContentLoaded: navigation.domContentLoadedEventEnd, loadEvent: navigation.loadEventEnd, transferSize: navigation.transferSize || 0 } : null, resources, images, metrics: window.__t17 };
  });
  const total = data.resources.reduce((sum, entry) => sum + (entry.transferSize || entry.encodedBodySize || 0), 0);
  const imageBytes = data.resources.filter((entry) => /\.(avif|png|jpe?g|webp)(\?|$)/i.test(entry.name)).reduce((sum, entry) => sum + (entry.transferSize || entry.encodedBodySize || 0), 0);
  const jsBytes = data.resources.filter((entry) => /\.js(\?|$)/.test(entry.name)).reduce((sum, entry) => sum + (entry.transferSize || entry.encodedBodySize || 0), 0);
  const cssBytes = data.resources.filter((entry) => /\.css(\?|$)/.test(entry.name)).reduce((sum, entry) => sum + (entry.transferSize || entry.encodedBodySize || 0), 0);
  const item = { app, url, viewport, document_status: documentResponse?.status(), elapsed_ms: Math.round(performance.now() - started), metrics: data.metrics, navigation: data.navigation, resource_counts: { total: data.resources.length, js: data.resources.filter((e) => /\.js(\?|$)/.test(e.name)).length, css: data.resources.filter((e) => /\.css(\?|$)/.test(e.name)).length, images: data.resources.filter((e) => /\.(avif|png|jpe?g|webp)(\?|$)/i.test(e.name)).length }, transfer_bytes: { total, js: jsBytes, css: cssBytes, images: imageBytes }, images: data.images, responses };
  const screenshot = evidencePath.replace(/\.json$/, `-${screenshotName}.png`);
  await page.screenshot({ path: screenshot, fullPage: true });
  report.screenshots.push(screenshot);
  report.pages.push(item);
  check(`${app} ${url} document loaded`, item.document_status === 200);
  if (data.metrics.lcp != null) check(`${app} ${url} local LCP budget`, data.metrics.lcp <= 4000, { lcp: data.metrics.lcp });
  if (data.metrics.cls != null) check(`${app} ${url} local CLS budget`, data.metrics.cls <= 0.25, { cls: data.metrics.cls });
  check(`${app} ${url} local long-task budget`, data.metrics.long_task_ms <= 2500, { long_task_ms: data.metrics.long_task_ms, long_task_count: data.metrics.long_task_count });
  return item;
}

const browser = await chromium.launch({ executablePath: process.env.T17_CHROME, headless: true });
try {
  const shopfront = process.env.T17_SHOPFRONT_URL;
  const erp = process.env.T17_ERP_URL;
  for (const [name, width, height] of [["desktop", 1440, 1000], ["mobile", 390, 844]]) {
    for (const url of ["/store/", "/store/search?q=backpack", "/store/product/t17-baseline-missing", "/store/shop/t17-baseline-shop"]) {
      const item = await capturePage(browser, shopfront, url, { width, height }, `shopfront-${name}-${url.replace(/[^a-z0-9]+/gi, "-")}`);
      if (url === "/store/") {
        const hero = item.images.find((image) => image.src.includes("global-marketplace-v2"));
        check(`Shopfront ${name} hero image is high priority`, hero?.fetchpriority === "high", { hero });
      }
    }
  }
  await capturePage(browser, erp, "/erp/", { width: 1440, height: 1100 }, "erp-desktop-entry");
  console.log(JSON.stringify({ ok: true, ...report }, null, 2));
} catch (error) {
  report.error = String(error.stack || error);
  console.error(report.error);
  process.exitCode = 1;
} finally {
  fs.writeFileSync(evidencePath, JSON.stringify(report, null, 2));
  await browser.close();
}
