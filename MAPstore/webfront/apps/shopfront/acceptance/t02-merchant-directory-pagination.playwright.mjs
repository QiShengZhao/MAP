import assert from "node:assert/strict";
import { mkdirSync, writeFileSync } from "node:fs";
import { spawn } from "node:child_process";
import { createServer } from "node:net";
import { chromium } from "/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright/index.mjs";

const python = "/tmp/map-shop-delivery-20260910-venv/bin/python";
const repo = "/Users/feifei/MAP";
const shopfrontDir = `${repo}/MAPstore/webfront/apps/shopfront`;
const artifactDir = process.env.T02_MERCHANT_DIRECTORY_ARTIFACT_DIR || `/tmp/map-t02-merchant-directory-pagination-${Date.now()}`;
mkdirSync(artifactDir, { recursive: true });
const evidence = {
  checks: [],
  screenshots: [],
  processes: { dynamic_ports: true },
  boundary: "Real isolated Platform/Catalog SQLite service mesh with explicit merchant-directory seed; fixtures are not production data. No mocks, route.fulfill, deployment, payment, or ERP.",
};
const check = (name, passed, details = {}) => {
  const item = { name, passed: Boolean(passed), ...details };
  evidence.checks.push(item);
  assert.ok(passed, name);
};

function freePort() {
  return new Promise((resolve, reject) => {
    const server = createServer();
    server.once("error", reject);
    server.listen(0, "127.0.0.1", () => {
      const port = server.address().port;
      server.close(error => error ? reject(error) : resolve(port));
    });
  });
}

function runProcess(command, args, options) {
  const child = spawn(command, args, { ...options, detached: true, stdio: ["ignore", "pipe", "pipe"] });
  child.logs = [];
  for (const stream of [child.stdout, child.stderr]) stream.on("data", chunk => child.logs.push(String(chunk)));
  return child;
}

function stopProcess(child) {
  if (!child || child.exitCode !== null) return;
  try { process.kill(-child.pid, "SIGTERM"); } catch {}
}

async function waitForLine(child, pattern, timeoutMs = 30000) {
  const started = Date.now();
  while (Date.now() - started < timeoutMs) {
    const joined = child.logs.join("");
    if (pattern.test(joined)) return joined;
    if (child.exitCode !== null) throw new Error(`process exited before readiness: ${joined}`);
    await new Promise(resolve => setTimeout(resolve, 50));
  }
  throw new Error(`process readiness timeout: ${child.logs.join("")}`);
}

async function waitForHttp(url, timeoutMs = 30000) {
  const started = Date.now();
  while (Date.now() - started < timeoutMs) {
    try {
      const response = await fetch(url);
      if (response.status < 500) return response;
    } catch {}
    await new Promise(resolve => setTimeout(resolve, 100));
  }
  throw new Error(`HTTP readiness timeout: ${url}`);
}

function noOverflow(page) {
  return page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth && document.body.scrollWidth <= window.innerWidth);
}

async function checkViewport(browser, width, height) {
  const page = await browser.newPage({ viewport: { width, height } });
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  const base = `http://127.0.0.1:${process.env.T02_SHOPFRONT_PORT}/store/shops`;
  const initialResponse = page.waitForResponse(response => {
    const url = new URL(response.url());
    return url.pathname === "/v1/shop/shops" && url.searchParams.get("page") === "1";
  });
  await page.goto(base, { waitUntil: "domcontentloaded" });
  const response = await initialResponse;
  const body = await response.json();
  await page.locator(".merchant-directory-card").first().waitFor();
  check(`${width}px real directory API returns paginated merchant data`, response.status() === 200 && body.shops.length === 24 && body.total >= 48, { width, total: body.total, first_page_count: body.shops.length });
  check(`${width}px renders 24 real merchant cards on page 1`, await page.locator(".merchant-directory-card").count() === 24, { width });

  const buttons = await page.locator(".merchant-directory-pagination button").evaluateAll(nodes => nodes.map(node => {
    const box = node.getBoundingClientRect();
    return { text: node.textContent.trim(), width: box.width, height: box.height, disabled: node.disabled };
  }));
  check(`${width}px pagination buttons have bounding boxes >=44x44`, buttons.length === 2 && buttons.every(button => button.width >= 44 && button.height >= 44), { width, buttons });
  check(`${width}px page 1 exposes current-page live semantics and disabled previous`, (await page.locator('[aria-live="polite"]').innerText()).startsWith("1 /") && buttons[0].disabled, { width, status: await page.locator('[aria-live="polite"]').innerText() });
  check(`${width}px page 1 has no horizontal overflow`, await noOverflow(page), { width });

  const firstPageCard = await page.locator(".merchant-directory-card").first().innerText();
  const firstPageMerchantName = await page.locator(".merchant-directory-card h2").first().innerText();
  const next = page.locator(".merchant-directory-pagination button").nth(1);
  const page2Response = page.waitForResponse(response2 => {
    const url = new URL(response2.url());
    return url.pathname === "/v1/shop/shops" && url.searchParams.get("page") === "2";
  });
  await next.focus();
  await page.keyboard.press("Enter");
  await page.waitForURL(url => url.searchParams.get("page") === "2");
  const response2 = await page2Response;
  await page.waitForFunction(previous => document.querySelector(".merchant-directory-card")?.textContent !== previous, firstPageCard);
  const secondPageCard = await page.locator(".merchant-directory-card").first().innerText();
  check(`${width}px next pagination works from keyboard and URL advances`, response2.status() === 200 && new URL(page.url()).searchParams.get("page") === "2", { width, url: page.url() });
  check(`${width}px page 2 has current-page semantics and changed merchant data`, (await page.locator('[aria-live="polite"]').innerText()).startsWith("2 /") && firstPageCard !== secondPageCard, { width, status: await page.locator('[aria-live="polite"]').innerText(), first_page_card: firstPageCard, second_page_card: secondPageCard });
  check(`${width}px page 2 keeps pagination targets >=44x44 and no overflow`, (await page.locator(".merchant-directory-pagination button").evaluateAll(nodes => nodes.every(node => { const box = node.getBoundingClientRect(); return box.width >= 44 && box.height >= 44; }))) && await noOverflow(page), { width });

  const previous = page.locator(".merchant-directory-pagination button").first();
  const page1Response = page.waitForResponse(response1 => {
    const url = new URL(response1.url());
    return url.pathname === "/v1/shop/shops" && url.searchParams.get("page") === "1";
  });
  await previous.focus();
  await page.keyboard.press("Enter");
  await page.waitForURL(url => !url.searchParams.has("page"));
  const response1 = await page1Response;
  await page.waitForFunction(name => document.querySelector(".merchant-directory-card h2")?.textContent?.trim() === name, firstPageMerchantName);
  check(`${width}px previous pagination returns to page 1 by keyboard`, (await page.locator('[aria-live="polite"]').innerText()).startsWith("1 /") && (await page.locator(".merchant-directory-card h2").first().innerText()) === firstPageMerchantName, { width, url: page.url() });
  check(`${width}px page 1 remains horizontally contained after round trip`, await noOverflow(page), { width });
  const screenshot = `${artifactDir}/merchant-directory-${width}.png`;
  await page.screenshot({ path: screenshot, fullPage: true });
  evidence.screenshots.push(screenshot);
  check(`${width}px has no page runtime errors`, errors.length === 0, { width, errors });
  await page.close();
}

let harness;
let vite;
let browser;
try {
  const gatewayPort = await freePort();
  const shopfrontPort = await freePort();
  process.env.T02_SHOPFRONT_PORT = String(shopfrontPort);
  evidence.processes.gateway_port = gatewayPort;
  evidence.processes.shopfront_port = shopfrontPort;
  harness = runProcess(python, ["integration/legacy/backend_tests/merchant_behavior_local_harness.py"], {
    cwd: repo,
    env: { ...process.env, PYTHONPATH: "backend:.", MERCHANT_BEHAVIOR_PORT: String(gatewayPort), MERCHANT_DIRECTORY_SEED_COUNT: "48" },
  });
  await waitForLine(harness, /READY ERP=http:\/\/127\.0\.0\.1:/);
  vite = runProcess("npm", ["run", "dev", "--", "--host", "127.0.0.1", "--port", String(shopfrontPort)], {
    cwd: shopfrontDir,
    env: { ...process.env, VITE_API_TARGET: `http://127.0.0.1:${gatewayPort}` },
  });
  await waitForHttp(`http://127.0.0.1:${shopfrontPort}/store/shops`);
  browser = await chromium.launch({ channel: "chrome", headless: true });
  await checkViewport(browser, 1440, 1000);
  await checkViewport(browser, 390, 844);
  evidence.ok = true;
} catch (error) {
  evidence.ok = false;
  evidence.failure = error.stack || String(error);
  process.exitCode = 1;
} finally {
  await browser?.close();
  stopProcess(vite);
  stopProcess(harness);
  writeFileSync(`${artifactDir}/evidence.json`, JSON.stringify({ ...evidence, check_count: evidence.checks.length, passed_count: evidence.checks.filter(item => item.passed).length }, null, 2));
  console.log(JSON.stringify({ ...evidence, check_count: evidence.checks.length, passed_count: evidence.checks.filter(item => item.passed).length }, null, 2));
}
