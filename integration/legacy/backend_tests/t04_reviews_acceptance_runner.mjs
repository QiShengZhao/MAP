/* Start isolated real API/Shopfront, seed controlled review states, and run Playwright. */
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright/index.mjs";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const python = "/tmp/map-shop-delivery-20260910-venv/bin/python";
const apiPort = 8911;
const shopfrontPort = 5911;
const api = `http://127.0.0.1:${apiPort}`;
const shopfront = `http://127.0.0.1:${shopfrontPort}`;
const evidenceDir = "/private/tmp/map-t04-reviews-boundary";
fs.mkdirSync(evidenceDir, { recursive: true });

function start(command, args, cwd, env = {}) {
  const child = spawn(command, args, { cwd, env: { ...process.env, ...env }, stdio: ["ignore", "pipe", "pipe"] });
  child.output = [];
  child.stdout.on("data", (chunk) => child.output.push(String(chunk)));
  child.stderr.on("data", (chunk) => child.output.push(String(chunk)));
  return child;
}
function stop(child) { if (child && child.exitCode === null) child.kill("SIGTERM"); }
function exited(child) { return child.exitCode !== null ? Promise.resolve() : new Promise((resolve) => child.once("exit", resolve)); }
function waitForHttp(url, timeoutMs = 30000) {
  const started = Date.now();
  return new Promise((resolve, reject) => {
    const poll = () => {
      if (Date.now() - started > timeoutMs) return reject(new Error(`timed out waiting for ${url}`));
      const request = http.get(url, (response) => {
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
async function readyRoot(harness) {
  const started = Date.now();
  while (Date.now() - started < 30000) {
    const line = harness.output.join("").split("\n").find((item) => item.includes("READY PLATFORM=") && item.includes("SQLITE="));
    if (line) return line.match(/SQLITE=(\S+)/)?.[1];
    if (harness.exitCode !== null) throw new Error(`review harness exited: ${harness.output.join("")}`);
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  throw new Error(`review harness did not become ready: ${harness.output.join("")}`);
}
function seed(rootPath) {
  const env = { ...process.env, PYTHONPATH: "backend:.", T09_SQLITE_ROOT: rootPath,
    T09_MERCHANT_EMAIL: "mapping-a@example.com", T04_REVIEWS_SQLITE_ROOT: rootPath,
    T04_MERCHANT_EMAIL: "mapping-a@example.com" };
  const run = (file) => new Promise((resolve, reject) => {
    const child = spawn(python, [file], { cwd: root, env, stdio: "inherit" });
    child.once("error", reject);
    child.once("exit", (code) => code === 0 ? resolve() : reject(new Error(`${file} exited with ${code}`)));
  });
  return run("integration/legacy/backend_tests/buyer_discovery_seed.py").then(() => run("integration/legacy/backend_tests/t04_reviews_seed.py"));
}
function launchHarness() {
  return start(python, ["integration/legacy/backend_tests/buyer_discovery_local_harness.py"], root, {
    PYTHONPATH: "backend:.", PLATFORM_MAPPING_API_PORT: String(apiPort),
    PLATFORM_MAPPING_FRONTEND_PORT: String(shopfrontPort),
  });
}

async function main() {
  let harness;
  const vite = start(path.join(root, "MAPstore/webfront/apps/shopfront/node_modules/.bin/vite"),
    ["--host", "127.0.0.1", "--port", String(shopfrontPort)],
    path.join(root, "MAPstore/webfront/apps/shopfront"), { VITE_API_TARGET: api });
  const browser = await chromium.launch({ channel: "chrome", headless: true });
  const responses = [];
  try {
    harness = launchHarness();
    await waitForHttp(`${api}/healthz`);
    await waitForHttp(`${shopfront}/store/`);
    await seed(await readyRoot(harness));
    const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
    page.on("response", (response) => {
      if (response.url().includes("/v1/shop/products/") && response.url().includes("/reviews")) {
        responses.push({ kind: "product", status: response.status(), url: response.url() });
      }
      if (response.url().includes("/v1/shop/reviews")) {
        responses.push({ kind: "all", status: response.status(), url: response.url() });
      }
    });

    const publishedResponse = page.waitForResponse((response) => response.url().includes("/v1/shop/products/t09-product-00/reviews") && response.status() === 200);
    await page.goto(`${shopfront}/store/product/t09-product-00?shop=mapping-a`, { waitUntil: "domcontentloaded" });
    const publishedPayload = await (await publishedResponse).json();
    assert.equal(publishedPayload.reviews.length, 1, "published review is returned from the real review API");
    assert.equal(publishedPayload.summary.count, 1, "rating summary is backed by the published review count");
    await page.locator('[data-review-summary="published"]').waitFor();
    assert.equal(await page.locator('[data-review-summary="published"]').getAttribute("data-review-count"), "1");
    await page.screenshot({ path: `${evidenceDir}/published-review.png`, fullPage: true });

    const pendingResponse = page.waitForResponse((response) => response.url().includes("/v1/shop/products/t04-review-pending-only/reviews") && response.status() === 200);
    await page.goto(`${shopfront}/store/product/t04-review-pending-only?shop=mapping-a`, { waitUntil: "domcontentloaded" });
    const pendingPayload = await (await pendingResponse).json();
    assert.deepEqual(pendingPayload.reviews, [], "pending review is not exposed publicly");
    assert.equal(pendingPayload.summary.count, 0, "pending review does not contribute to the score summary");
    await page.locator('[data-review-state="empty"]').waitFor();
    assert.equal(await page.locator('[data-review-summary="published"]').count(), 0, "no evidence means no default high score");
    await page.screenshot({ path: `${evidenceDir}/pending-review-empty.png`, fullPage: true });

    stop(harness);
    await exited(harness);
    const failedAll = page.waitForResponse((response) => response.url().includes("/v1/shop/reviews") && response.status() >= 500);
    await page.goto(`${shopfront}/store/reviews`, { waitUntil: "domcontentloaded" });
    await failedAll;
    await page.locator('[data-review-state="error"]').waitFor({ timeout: 10000 });
    await page.screenshot({ path: `${evidenceDir}/review-api-failure.png`, fullPage: true });

    harness = launchHarness();
    await waitForHttp(`${api}/healthz`);
    await seed(await readyRoot(harness));
    const recoveredAll = page.waitForResponse((response) => response.url().includes("/v1/shop/reviews") && response.status() === 200);
    await page.locator('[data-review-state="error"] button').click();
    await recoveredAll;
    await page.waitForFunction(() => !document.querySelector('[data-review-state="error"]'), undefined, { timeout: 10000 });
    assert.ok(await page.locator(".card-surface").count() > 0, "recovery renders real published reviews");
    assert.doesNotMatch(await page.locator("body").innerText(), /DEMO|演示数据/i, "review recovery does not use demo data");
    await page.screenshot({ path: `${evidenceDir}/review-api-recovered.png`, fullPage: true });
    console.log(JSON.stringify({ ok: true, responses, screenshots: [
      `${evidenceDir}/published-review.png`, `${evidenceDir}/pending-review-empty.png`,
      `${evidenceDir}/review-api-failure.png`, `${evidenceDir}/review-api-recovered.png`,
    ] }, null, 2));
  } finally {
    stop(vite); stop(harness);
    await Promise.all([exited(vite), harness && exited(harness)]);
    fs.writeFileSync(`${evidenceDir}/api.log`, harness?.output?.join("") || "");
    fs.writeFileSync(`${evidenceDir}/shopfront.log`, vite.output.join(""));
    await browser.close();
  }
}

main().catch((error) => { console.error(error.stack || error); process.exitCode = 1; });
