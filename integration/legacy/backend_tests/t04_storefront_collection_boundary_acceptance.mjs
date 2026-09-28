/* Real two-merchant T04 acceptance for storefront product data boundaries. */
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright/index.mjs";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const python = "/tmp/map-shop-delivery-20260910-venv/bin/python";
const api = "http://127.0.0.1:8201";
const shopfront = "http://127.0.0.1:5922";
const evidenceDir = "/private/tmp/map-t04-storefront-collection-boundary";
fs.mkdirSync(evidenceDir, { recursive: true });

function start(command, args, cwd, env = {}) {
  const child = spawn(command, args, { cwd, env: { ...process.env, ...env }, stdio: ["ignore", "pipe", "pipe"] });
  child.output = [];
  child.stdout.on("data", chunk => child.output.push(String(chunk)));
  child.stderr.on("data", chunk => child.output.push(String(chunk)));
  return child;
}
function stop(child) { if (child && child.exitCode === null) child.kill("SIGTERM"); }
function exited(child) { return child.exitCode !== null ? Promise.resolve() : new Promise(resolve => child.once("exit", resolve)); }
function waitForHttp(url, timeoutMs = 30000) {
  const started = Date.now();
  return new Promise((resolve, reject) => {
    const poll = () => {
      if (Date.now() - started > timeoutMs) return reject(new Error(`timed out waiting for ${url}`));
      const request = http.get(url, response => {
        response.resume();
        if (response.statusCode && response.statusCode < 500) return resolve();
        response.once("end", () => setTimeout(poll, 100));
      });
      request.on("error", () => setTimeout(poll, 100));
      request.setTimeout(1000, () => { request.destroy(); setTimeout(poll, 100); });
    };
    poll();
  });
}
async function waitForHarnessReady(child, timeoutMs = 30000) {
  const started = Date.now();
  while (Date.now() - started < timeoutMs) {
    if (child.output.join("").includes("READY BACKEND=")) return;
    if (child.exitCode !== null) throw new Error(`collection harness exited: ${child.output.join("")}`);
    await new Promise(resolve => setTimeout(resolve, 100));
  }
  throw new Error(`collection harness did not become ready: ${child.output.join("")}`);
}
function section(page, title) {
  return page.getByRole("heading", { name: title, exact: true }).locator("xpath=ancestor::section[1]");
}

async function main() {
  let harness;
  let vite;
  const evidence = { checks: [], responses: [], requestFailures: [], runtimeErrors: [], screenshots: [], routeFulfillUsed: false };
  const check = (name, value) => { evidence.checks.push({ name, passed: value }); assert.ok(value, name); };
  const browser = await chromium.launch({ channel: "chrome", headless: true });
  try {
    harness = start(python, ["integration/legacy/backend_tests/shopfront_collection_local_harness.py"], root, { PYTHONPATH: "backend:." });
    vite = start(path.join(root, "MAPstore/webfront/apps/shopfront/node_modules/.bin/vite"),
      ["--host", "127.0.0.1", "--port", "5922"], path.join(root, "MAPstore/webfront/apps/shopfront"), { VITE_API_TARGET: api });
    await waitForHttp(`${api}/healthz`);
    await waitForHarnessReady(harness);
    await waitForHttp(`${shopfront}/store/`);

    const page = await browser.newPage({ viewport: { width: 1440, height: 1100 } });
    page.setDefaultTimeout(15000);
    page.on("pageerror", error => evidence.runtimeErrors.push(error.message));
    page.on("requestfailed", request => { if (request.url().includes("/v1/shop/products")) evidence.requestFailures.push(request.url()); });
    page.on("response", async response => {
      if (!response.url().includes("/v1/shop/")) return;
      const item = { status: response.status(), url: response.url() };
      if (response.status() === 200 && response.url().includes("/v1/shop/products")) {
        try { item.body = await response.json(); } catch { /* non-JSON responses are still recorded by status */ }
      }
      evidence.responses.push(item);
    });

    await page.goto(`${shopfront}/store/shop/collection-shop-a`, { waitUntil: "networkidle" });
    const bound = await section(page, "Bound collection");
    const empty = await section(page, "Empty collection");
    const aText = await page.locator("body").innerText();
    check("merchant A renders real bound products", aText.includes("Bound Product One") || aText.includes("Bound Product Two"));
    check("merchant A never renders merchant B products", !aText.includes("Foreign Product"));
    check("merchant A never renders an unpublished product", !aText.includes("Retired Product"));
    evidence.emptyCollection = { text: await empty.innerText(), browseLinks: await page.locator('a[href="#merchant-store-products"]').count() };
    check("real empty collection exposes a browse action", evidence.emptyCollection.browseLinks === 1 && await page.getByRole("link", { name: "Browse all store products" }).count() === 1);
    check("collection and merchant list use the real tenant-scoped API", evidence.responses.some(item => item.status === 200 && item.url.includes("/v1/shop/products") && new URL(item.url).searchParams.get("shop") === "collection-shop-a"));
    evidence.screenshots.push(`${evidenceDir}/merchant-a.png`);
    await page.screenshot({ path: evidence.screenshots.at(-1), fullPage: true });

    await page.goto(`${shopfront}/store/shop/collection-shop-b`, { waitUntil: "networkidle" });
    const bText = await page.locator("body").innerText();
    check("merchant B renders only its published product", bText.includes("Foreign Product") && !bText.includes("Bound Product One") && !bText.includes("A Other Product"));
    await page.setViewportSize({ width: 390, height: 900 });
    await page.goto(`${shopfront}/store/shop/collection-shop-b`, { waitUntil: "networkidle" });
    check("merchant B storefront remains usable at 390px", await page.locator("body").innerText().then(text => text.includes("Foreign Product")));
    evidence.screenshots.push(`${evidenceDir}/merchant-b-mobile.png`);
    await page.screenshot({ path: evidence.screenshots.at(-1), fullPage: true });

    await page.route("**/v1/shop/products**", route => route.abort("connectionfailed"));
    await page.goto(`${shopfront}/store/shop/collection-shop-a?q=Bound`, { waitUntil: "networkidle" });
    const merchantBoundary = page.locator('[data-storefront-product-boundary="merchant-catalog"]');
    await merchantBoundary.getByRole("alert").waitFor();
    check("real product transport failure is visible and has retry", /Retry|重试/i.test(await merchantBoundary.innerText()) && await merchantBoundary.getByRole("button").count() === 1);
    check("failed merchant catalog does not show cached cards in its boundary", !(await merchantBoundary.innerText()).includes("Bound Product One") && !(await merchantBoundary.innerText()).includes("Retired Product"));
    evidence.screenshots.push(`${evidenceDir}/product-api-failure.png`);
    await page.screenshot({ path: evidence.screenshots.at(-1), fullPage: true });

    await page.unroute("**/v1/shop/products**");
    const recovered = page.waitForResponse(response => response.status() === 200 && response.url().includes("/v1/shop/products") && new URL(response.url()).searchParams.get("q") === "Bound");
    await merchantBoundary.getByRole("button").click();
    await recovered;
    await page.waitForFunction(() => !document.querySelector('[data-storefront-product-boundary="merchant-catalog"] [role="alert"]'));
    check("retry recovers from the real product API without demo data", (await merchantBoundary.innerText()).includes("Bound Product One") && !(await page.locator("body").innerText()).match(/DEMO|演示数据/i));
    check("the browser observed the induced product transport failure", evidence.requestFailures.length > 0);
    check("no browser runtime exceptions occurred", evidence.runtimeErrors.length === 0);
    evidence.screenshots.push(`${evidenceDir}/product-api-recovered.png`);
    await page.screenshot({ path: evidence.screenshots.at(-1), fullPage: true });
    fs.writeFileSync(`${evidenceDir}/evidence.json`, JSON.stringify({ ok: true, ...evidence }, null, 2));
    console.log(JSON.stringify({ ok: true, ...evidence }, null, 2));
  } finally {
    stop(vite); stop(harness);
    await Promise.all([vite && exited(vite), harness && exited(harness)]);
    fs.writeFileSync(`${evidenceDir}/api.log`, harness?.output?.join("") || "");
    fs.writeFileSync(`${evidenceDir}/shopfront.log`, vite?.output?.join("") || "");
    await browser.close();
  }
}

main().catch(error => { console.error(error.stack || error); process.exitCode = 1; });
