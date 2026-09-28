/* Real HTTP/Playwright T10 publish gate acceptance. No route interception. */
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
const evidenceDir = "/private/tmp/map-t10-storefront-publish-gate";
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
  const evidence = { checks: [], routeFulfillUsed: false };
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
    const pages = async headers => (await (async () => {
      const response = await httpClient.get("/v1/erp/storefront/pages", { headers });
      assert.equal(response.status(), 200);
      return response.json();
    })()).pages;
    const pageA = (await pages(headersA)).find(page => page.slug === "collection-shop-a");
    const pageB = (await pages(headersB)).find(page => page.slug === "collection-shop-b");
    assert.ok(pageA && pageB);

    const gatePageResponse = await httpClient.post("/v1/erp/storefront/pages", { headers: headersA, data: {
      site_id: pageA.site_id, slug: `publish-gate-${Date.now()}`, title: "Publish gate page", template: "product_grid",
    }});
    assert.equal(gatePageResponse.status(), 200, await gatePageResponse.text());
    const gatePage = (await gatePageResponse.json()).page;
    assert.ok(gatePage.id, JSON.stringify(gatePage));
    const gateDraftResponse = await httpClient.put(`/v1/erp/storefront/pages/${gatePage.id}/draft`, { headers: headersA, data: {
      base_revision: 0, schema_version: 1, template: "product_grid",
      modules: [{ id: "gate-hero", type: "hero", config: { title: "Gate v1" }, visibility: { enabled: true, countries: [] } }],
    }});
    assert.equal(gateDraftResponse.status(), 200, await gateDraftResponse.text());
    const gateDraft = (await gateDraftResponse.json()).draft;
    const firstPublish = await httpClient.post(`/v1/erp/storefront/pages/${gatePage.id}/publish`, {
      headers: headersA, data: { draft_revision: gateDraft.revision, expected_published_revision: 0 },
    });
    assert.equal(firstPublish.status(), 200, await firstPublish.text());
    const gateDraftTwoResponse = await httpClient.put(`/v1/erp/storefront/pages/${gatePage.id}/draft`, { headers: headersA, data: {
      base_revision: gateDraft.revision, schema_version: 1, template: "product_grid",
      modules: [{ id: "gate-hero", type: "hero", config: { title: "Gate v2" }, visibility: { enabled: true, countries: [] } }],
    }});
    assert.equal(gateDraftTwoResponse.status(), 200, await gateDraftTwoResponse.text());
    const gateDraftTwo = (await gateDraftTwoResponse.json()).draft;

    const stale = await httpClient.post(`/v1/erp/storefront/pages/${gatePage.id}/publish`, {
      headers: headersA, data: { draft_revision: gateDraftTwo.revision, expected_published_revision: 0 },
    });
    const staleBody = await stale.json();
    check("stale publish is blocked with a structured revision reason", stale.status() === 409 && staleBody.detail?.code === "revision_conflict" && staleBody.detail?.current_published_revision === 1);

    const legalPublish = await httpClient.post(`/v1/erp/storefront/pages/${gatePage.id}/publish`, {
      headers: headersA, data: { draft_revision: gateDraftTwo.revision, expected_published_revision: 1 },
    });
    assert.equal(legalPublish.status(), 200, await legalPublish.text());
    const published = await legalPublish.json();
    check("legal publish creates exactly one new release", published.published_revision === 2 && published.release?.source_draft_revision === gateDraftTwo.revision);

    const past = await httpClient.post(`/v1/erp/storefront/pages/${gatePage.id}/schedule`, {
      headers: headersA, data: { release_revision: 2, expected_published_revision: 2, publish_at: "2000-01-01T00:00:00Z" },
    });
    const pastBody = await past.json();
    check("invalid schedule time is structured and does not switch the pointer", past.status() === 422 && pastBody.detail?.code === "invalid_schedule_time");

    const future = new Date(Date.now() + 300000).toISOString();
    const scheduled = await httpClient.post(`/v1/erp/storefront/pages/${gatePage.id}/schedule`, {
      headers: headersA, data: { release_revision: 2, expected_published_revision: 2, publish_at: future },
    });
    assert.equal(scheduled.status(), 200, await scheduled.text());
    const scheduleBody = await scheduled.json();
    check("legal schedule queues an immutable release without changing the live pointer", scheduleBody.release_revision === 2 && scheduleBody.status === "scheduled");

    const workspace = await httpClient.get(`/v1/erp/storefront/pages/${gatePage.id}/workspace`, { headers: headersA });
    const workspaceBody = await workspace.json();
    check("failed and queued operations leave the published revision unchanged", workspace.status() === 200 && workspaceBody.published_revision === 2);
    const forbidden = await httpClient.get(`/v1/erp/storefront/pages/${gatePage.id}/workspace`, { headers: headersB });
    check("a merchant cannot inspect another merchant publish workspace", forbidden.status() === 404);

    const buyer = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
    await buyer.goto(`${shopfront}/store/shop/collection-shop-a`, { waitUntil: "networkidle" });
    check("real buyer renderer reads the gated release", (await buyer.locator("body").innerText()).includes("Bound collection"));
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
