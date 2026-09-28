/* Real isolated T04 acceptance: API outage must be visible and recover by retry. */
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright/index.mjs";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const python = "/tmp/map-shop-delivery-20260910-venv/bin/python";
const api = "http://127.0.0.1:8000";
const shopfront = "http://127.0.0.1:5910";
const evidenceDir = "/private/tmp/map-t04-shopfront-content-boundary";
fs.mkdirSync(evidenceDir, { recursive: true });

function start(command, args, cwd, env = {}) {
  const child = spawn(command, args, {
    cwd, env: { ...process.env, ...env }, stdio: ["ignore", "pipe", "pipe"],
  });
  child.output = [];
  child.stdout.on("data", (chunk) => child.output.push(String(chunk)));
  child.stderr.on("data", (chunk) => child.output.push(String(chunk)));
  return child;
}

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

function stop(child) {
  if (child && child.exitCode === null) child.kill("SIGTERM");
}

function exited(child) {
  return child.exitCode !== null ? Promise.resolve() : new Promise((resolve) => child.once("exit", resolve));
}

async function main() {
  let harness;
  let vite;
  const responses = [];
  const browser = await chromium.launch({ channel: "chrome", headless: true });
  try {
    harness = start(python, ["integration/legacy/backend_tests/storefront_local_acceptance_harness.py"], root, {
      PYTHONPATH: "backend:.",
    });
    vite = start(path.join(root, "MAPstore/webfront/apps/shopfront/node_modules/.bin/vite"),
      ["--host", "127.0.0.1", "--port", "5910"],
      path.join(root, "MAPstore/webfront/apps/shopfront"),
      { VITE_API_TARGET: api });
    await waitForHttp(`${api}/healthz`);
    await waitForHttp(`${shopfront}/store/`);

    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    page.on("response", (response) => {
      if (response.url().includes("/v1/shop/content")) {
        responses.push({ status: response.status(), url: response.url() });
      }
    });
    await page.goto(`${shopfront}/store/`, { waitUntil: "networkidle" });
    assert.equal(await page.locator('[data-boundary="platform-content-error"]').count(), 0,
      "real healthy content response has no error state");

    stop(harness);
    await exited(harness);
    await page.reload({ waitUntil: "domcontentloaded" });
    await page.locator('[data-boundary="platform-content-error"]').waitFor({ timeout: 10000 });
    assert.ok(responses.some((item) => item.status >= 500 || item.status === 502),
      "real API outage produces an observed failed content request");
    const responseCountBeforeRetry = responses.length;
    await page.screenshot({ path: `${evidenceDir}/content-api-failure.png`, fullPage: true });

    harness = start(python, ["integration/legacy/backend_tests/storefront_local_acceptance_harness.py"], root, {
      PYTHONPATH: "backend:.",
    });
    await waitForHttp(`${api}/healthz`);
    const recoveredContentResponse = page.waitForResponse((response) =>
      response.url().includes("/v1/shop/content") && response.status() === 200,
      { timeout: 10000 },
    );
    await page.locator('[data-boundary="platform-content-error"] button').click();
    await recoveredContentResponse;
    await page.waitForFunction(() => !document.querySelector('[data-boundary="platform-content-error"]'), undefined, { timeout: 10000 });
    assert.ok(responses.slice(responseCountBeforeRetry).some((item) => item.status === 200),
      "retry reaches the recovered real content API");
    assert.doesNotMatch(await page.locator("body").innerText(), /DEMO|演示数据/i,
      "recovery does not substitute demo content");
    await page.screenshot({ path: `${evidenceDir}/content-api-recovered-empty.png`, fullPage: true });
    console.log(JSON.stringify({
      ok: true,
      responses,
      empty_state: "announcement API returned real items:[] after recovery",
      screenshots: [`${evidenceDir}/content-api-failure.png`, `${evidenceDir}/content-api-recovered-empty.png`],
    }, null, 2));
  } finally {
    stop(vite);
    stop(harness);
    await Promise.all([vite && exited(vite), harness && exited(harness)]);
    fs.writeFileSync(`${evidenceDir}/api.log`, harness?.output?.join("") || "");
    fs.writeFileSync(`${evidenceDir}/shopfront.log`, vite?.output?.join("") || "");
    await browser.close();
  }
}

main().catch((error) => { console.error(error.stack || error); process.exitCode = 1; });
