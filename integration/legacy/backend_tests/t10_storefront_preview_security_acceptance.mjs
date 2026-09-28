/* Real HTTP/Playwright T10 preview security acceptance. */
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium, request } from "/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright/index.mjs";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const python = "/tmp/map-shop-delivery-20260910-venv/bin/python";
const api = "http://127.0.0.1:8201";
const shopfront = "http://127.0.0.1:5924";
const evidenceDir = "/private/tmp/map-t10-storefront-preview-security";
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
      const req = http.get(url, response => {
        response.resume();
        if (response.statusCode && response.statusCode < 500) return resolve();
        response.once("end", () => setTimeout(poll, 100));
      });
      req.on("error", () => setTimeout(poll, 100));
      req.setTimeout(1000, () => { req.destroy(); setTimeout(poll, 100); });
    };
    poll();
  });
}
async function ready(child) {
  const started = Date.now();
  while (Date.now() - started < 30000) {
    if (child.output.join("").includes("READY BACKEND=")) return;
    if (child.exitCode !== null) throw new Error(`harness exited: ${child.output.join("")}`);
    await new Promise(resolve => setTimeout(resolve, 100));
  }
  throw new Error(`harness not ready: ${child.output.join("")}`);
}

async function main() {
  let harness;
  let vite;
  const evidence = { checks: [], requests: [], routeFulfillUsed: false };
  const check = (name, value) => { evidence.checks.push({ name, passed: value }); assert.ok(value, name); };
  const browser = await chromium.launch({ channel: "chrome", headless: true });
  const httpClient = await request.newContext({ baseURL: api });
  try {
    harness = start(python, ["integration/legacy/backend_tests/shopfront_collection_local_harness.py"], root, { PYTHONPATH: "backend:." });
    vite = start(path.join(root, "MAPstore/webfront/apps/shopfront/node_modules/.bin/vite"),
      ["--host", "127.0.0.1", "--port", "5924"], path.join(root, "MAPstore/webfront/apps/shopfront"), { VITE_API_TARGET: api });
    await waitForHttp(`${api}/healthz`);
    await ready(harness);
    await waitForHttp(`${shopfront}/store/`);

    const login = async suffix => {
      const response = await httpClient.post("/v1/auth/login", { data: {
        email: `collection-${suffix}@example.com`, password: "Str0ng!Passw0rd",
      }});
      assert.equal(response.status(), 200);
      return { Authorization: `Bearer ${(await response.json()).access_token}` };
    };
    const headersA = await login("a");
    const headersB = await login("b");
    const pages = async headers => {
      const response = await httpClient.get("/v1/erp/storefront/pages", { headers });
      assert.equal(response.status(), 200);
      return (await response.json()).pages;
    };
    const pageA = (await pages(headersA)).find(page => page.slug === "collection-shop-a");
    const pageB = (await pages(headersB)).find(page => page.slug === "collection-shop-b");
    assert.ok(pageA && pageB);

    const create = async (headers, page) => {
      const response = await httpClient.post(`/v1/erp/storefront/pages/${page.id}/preview`, {
        headers, data: { draft_revision: page.draft_revision, ttl_seconds: 60 },
      });
      assert.equal(response.status(), 200, await response.text());
      return await response.json();
    };
    const previewA = await create(headersA, pageA);
    const previewB = await create(headersB, pageB);
    check("preview creation returns an opaque token and source revision", previewA.token.length >= 40 && previewA.source_revision === pageA.draft_revision);

    const read = async (token, query = "") => {
      const response = await httpClient.get(`/v1/shop/storefront/previews/${token}${query}`);
      evidence.requests.push({ url: `/v1/shop/storefront/previews/${token}${query}`, status: response.status() });
      return response;
    };
    const correct = await read(previewA.token, `?shop=collection-shop-a&version=${previewA.source_revision}`);
    const correctBody = await correct.json();
    check("valid preview is tenant/version bound and returns its frozen snapshot", correct.status() === 200 && correctBody.tenant_id !== "tenant-b" && correctBody.source_revision === previewA.source_revision);
    check("preview JSON is explicitly private and uncached", correct.headers()["cache-control"] === "no-store, private");

    const wrongShop = await read(previewA.token, "?shop=collection-shop-b");
    const wrongVersion = await read(previewA.token, `?shop=collection-shop-a&version=${previewA.source_revision + 99}`);
    const crossShop = await read(previewB.token, "?shop=collection-shop-a");
    check("shop tampering and cross-merchant token use are rejected", wrongShop.status() === 404 && crossShop.status() === 404);
    check("version tampering is rejected", wrongVersion.status() === 404);

    const guessed = await read("not-a-real-preview-token-value-1234567890");
    check("anonymous guessed tokens reveal no snapshot", guessed.status() === 404);
    const post = await httpClient.post(`/v1/shop/storefront/previews/${previewA.token}`, { data: {} });
    check("public preview endpoint is read-only", post.status() === 405);

    const frame = await httpClient.get(`/v1/shop/storefront/previews/${previewA.token}/frame?shop=collection-shop-a&version=${previewA.source_revision}`);
    const frameHtml = await frame.text();
    check("valid preview uses the real Shopfront renderer shell", frame.status() === 200 && frame.headers()["content-type"].includes("text/html") && frameHtml.includes("window.__MAP_STOREFRONT_PREVIEW__"));
    check("preview frame is private and uncached", frame.headers()["cache-control"] === "no-store, private");
    const badFrame = await httpClient.get(`/v1/shop/storefront/previews/${previewA.token}/frame?shop=collection-shop-b`);
    check("frame binding cannot be bypassed", badFrame.status() === 404);

    const revoke = await httpClient.delete(`/v1/erp/storefront/pages/${pageA.id}/previews/${previewA.preview_id}`, { headers: headersA });
    assert.equal(revoke.status(), 200, await revoke.text());
    const revoked = await read(previewA.token);
    const revokedFrame = await httpClient.get(`/v1/shop/storefront/previews/${previewA.token}/frame`);
    check("revocation immediately invalidates JSON and renderer access", revoked.status() === 404 && revokedFrame.status() === 404);
    const otherStillWorks = await read(previewB.token, "?shop=collection-shop-b");
    check("revoking one merchant preview leaves the other merchant isolated and usable", otherStillWorks.status() === 200);

    const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
    await page.goto(`${shopfront}/store/shop/collection-shop-a`, { waitUntil: "networkidle" });
    check("desktop Shopfront remains a real browser surface", (await page.locator("body").innerText()).includes("Bound collection"));
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto(`${shopfront}/store/shop/collection-shop-b`, { waitUntil: "networkidle" });
    check("390px buyer surface remains available without adding mobile ERP", (await page.locator("body").innerText()).includes("Foreign collection"));
    await page.screenshot({ path: `${evidenceDir}/shopfront-390.png`, fullPage: true });
    fs.writeFileSync(`${evidenceDir}/evidence.json`, JSON.stringify({ ok: true, ...evidence }, null, 2));
    console.log(JSON.stringify({ ok: true, ...evidence }, null, 2));
  } finally {
    await httpClient.dispose();
    stop(vite); stop(harness);
    await Promise.all([vite && exited(vite), harness && exited(harness)]);
    fs.writeFileSync(`${evidenceDir}/api.log`, harness?.output?.join("") || "");
    fs.writeFileSync(`${evidenceDir}/shopfront.log`, vite?.output?.join("") || "");
    await browser.close();
  }
}

main().catch(error => { console.error(error.stack || error); process.exitCode = 1; });
