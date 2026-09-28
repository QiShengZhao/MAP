/* Real HTTP/Playwright T10 acceptance for publish, concurrent reads and restore. */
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
const evidenceDir = "/private/tmp/map-t10-storefront-read-consistency";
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
  const evidence = { checks: [], publicReads: [], routeFulfillUsed: false };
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

    const login = async (suffix) => {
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

    const publicRead = async slug => {
      const response = await httpClient.get(`/v1/shop/storefront/pages/${slug}?shop=${slug}`);
      const body = await response.json();
      const record = { status: response.status(), slug, revision: body.variant_id, title: body.modules?.[0]?.config?.title,
        cacheControl: response.headers()["cache-control"] };
      evidence.publicReads.push(record);
      assert.equal(response.status(), 200);
      return { response, body };
    };
    const initialA = await publicRead("collection-shop-a");
    const initialB = await publicRead("collection-shop-b");
    check("both merchants read their own complete published release", initialA.body.variant_id === "1" && initialA.body.modules.some(module => module.config?.title === "Bound collection") && initialB.body.variant_id === "1" && initialB.body.modules.some(module => module.config?.title === "Foreign collection"));
    check("public storefront reads are explicitly not cached", initialA.response.headers()["cache-control"] === "no-store, private" && initialA.response.headers()["x-storefront-revision"] === "1");

    const workspaceResponse = await httpClient.get(`/v1/erp/storefront/pages/${pageA.id}/workspace`, { headers: headersA });
    assert.equal(workspaceResponse.status(), 200);
    const workspace = await workspaceResponse.json();
    const secondModules = workspace.draft.modules.filter(module => module.id !== "retired_collection").map(module => module.id === "bound_collection"
      ? { ...module, config: { ...module.config, title: "Bound collection v2" } } : module);
    const saved = await httpClient.put(`/v1/erp/storefront/pages/${pageA.id}/draft`, { headers: headersA, data: {
      base_revision: workspace.draft.revision, schema_version: workspace.draft.schema_version,
      template: workspace.draft.template, modules: secondModules,
    }});
    assert.equal(saved.status(), 200);
    const draft = (await saved.json()).draft;
    const categoryResponse = await httpClient.get("/v1/shop/categories?shop=collection-shop-a");
    assert.equal(categoryResponse.status(), 200);
    const categoryPayload = await categoryResponse.json();
    const categoryIds = [];
    const collectCategories = nodes => (nodes || []).forEach(node => {
      categoryIds.push(String(node.id)); collectCategories(node.children);
    });
    collectCategories(categoryPayload.categories);
    const boundCategoryId = secondModules.find(module => module.type === "collection")?.config?.category_id;
    assert.ok(categoryIds.includes(String(boundCategoryId)), JSON.stringify({ boundCategoryId, categoryIds, workspace: workspace.draft }));
    const published = await httpClient.post(`/v1/erp/storefront/pages/${pageA.id}/publish`, { headers: headersA, data: {
      draft_revision: draft.revision, expected_published_revision: workspace.published_revision,
    }});
    assert.equal(published.status(), 200, await published.text());
    const second = await publicRead("collection-shop-a");
    check("publish switches the buyer to a complete new release", second.body.variant_id === "2" && second.body.modules.some(module => module.config?.title === "Bound collection v2"));

    const concurrent = await Promise.all([
      ...Array.from({ length: 20 }, () => publicRead("collection-shop-a")),
      ...Array.from({ length: 10 }, () => publicRead("collection-shop-b")),
    ]);
    check("concurrent buyer reads never return a half-version", concurrent.every(({ body }) => {
      const title = body.modules?.[0]?.config?.title;
      return (body.variant_id === "2" && title === "Bound collection v2") || (body.variant_id === "1" && title === "Foreign collection");
    }));

    const restored = await httpClient.post(`/v1/erp/storefront/pages/${pageA.id}/restore`, { headers: headersA, data: {
      release_revision: 1, expected_published_revision: 2,
    }});
    assert.equal(restored.status(), 200);
    const afterRestore = await publicRead("collection-shop-a");
    check("restore creates a new pointer revision and immediately reads the selected old snapshot", afterRestore.body.variant_id === "3" && afterRestore.body.modules.some(module => module.config?.title === "Bound collection"));
    check("restore keeps the other merchant release unchanged", (await publicRead("collection-shop-b")).body.variant_id === "1");

    const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
    const browserReads = [];
    page.on("response", response => { if (response.url().includes("/v1/shop/storefront/pages/")) browserReads.push(response.status()); });
    await page.goto(`${shopfront}/store/shop/collection-shop-a`, { waitUntil: "networkidle" });
    check("real browser renders the restored release", (await page.locator("body").innerText()).includes("Bound collection"));
    await page.screenshot({ path: `${evidenceDir}/restored-buyer.png`, fullPage: true });
    fs.writeFileSync(`${evidenceDir}/evidence.json`, JSON.stringify({ ok: true, ...evidence, browserReads }, null, 2));
    console.log(JSON.stringify({ ok: true, ...evidence, browserReads }, null, 2));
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
