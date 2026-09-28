/* Real T10 ERP history/restore acceptance. No route interception or fake API responses. */
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import fs from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium, request } from "/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright/index.mjs";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const api = "http://127.0.0.1:8201";
const erp = "http://127.0.0.1:5931";
const shopfront = "http://127.0.0.1:5932";
const evidenceDir = process.env.T10_RELEASE_HISTORY_EVIDENCE || `/private/tmp/map-t10-release-history-${Date.now()}`;
await fs.mkdir(evidenceDir, { recursive: true });
const children = [];
const start = (command, args, cwd, env = {}) => {
  const child = spawn(command, args, { cwd, env: { ...process.env, ...env }, stdio: ["ignore", "pipe", "pipe"] });
  child.output = [];
  child.stdout.on("data", chunk => child.output.push(String(chunk)));
  child.stderr.on("data", chunk => child.output.push(String(chunk)));
  children.push(child);
  return child;
};
const stop = async () => { for (const child of children.reverse()) if (child.exitCode === null) child.kill("SIGTERM"); };
const waitFor = async url => {
  const started = Date.now();
  while (Date.now() - started < 30000) {
    try { const response = await fetch(url); if (response.status < 500) return; } catch {}
    await new Promise(resolve => setTimeout(resolve, 150));
  }
  throw new Error(`timed out waiting for ${url}`);
};
const check = (checks, name, value) => { checks.push({ name, passed: value }); assert.ok(value, name); };

async function main() {
  const checks = [];
  const errors = [];
  const client = await request.newContext({ baseURL: api });
  const browser = await chromium.launch({ channel: "chrome", headless: false });
  let harness;
  try {
    harness = start(path.join(root, ".venv-test/bin/python"), ["integration/legacy/backend_tests/shopfront_collection_local_harness.py"], root, { PYTHONPATH: "backend:." });
    start(path.join(root, "MAPstore/webfront/apps/erp/node_modules/.bin/vite"), ["--host", "127.0.0.1", "--port", "5931", "--strictPort"], path.join(root, "MAPstore/webfront/apps/erp"), { VITE_API_TARGET: api });
    start(path.join(root, "MAPstore/webfront/apps/shopfront/node_modules/.bin/vite"), ["--host", "127.0.0.1", "--port", "5932", "--strictPort"], path.join(root, "MAPstore/webfront/apps/shopfront"), { VITE_API_TARGET: api });
    await waitFor(`${api}/healthz`); await waitFor(`${erp}/erp/`); await waitFor(`${shopfront}/store/`);
    while (!harness.output.join("").includes("READY BACKEND=")) {
      if (harness.exitCode !== null) throw new Error(`harness exited: ${harness.output.join("")}`);
      await new Promise(resolve => setTimeout(resolve, 100));
    }
    const login = async () => {
      const response = await client.post("/v1/auth/login", { data: { email: "collection-a@example.com", password: "Str0ng!Passw0rd" } });
      assert.equal(response.status(), 200);
      return { Authorization: `Bearer ${(await response.json()).access_token}` };
    };
    const headers = await login();
    const pages = await (await client.get("/v1/erp/storefront/pages", { headers })).json();
    const page = pages.pages.find(item => item.slug === "collection-shop-a");
    assert.ok(page);
    const workspace = await (await client.get(`/v1/erp/storefront/pages/${page.id}/workspace`, { headers })).json();
    const draftResponse = await client.put(`/v1/erp/storefront/pages/${page.id}/draft`, { headers, data: {
      base_revision: workspace.draft.revision, schema_version: workspace.draft.schema_version, template: workspace.draft.template,
      modules: workspace.draft.modules.filter(module => module.id !== "retired_collection").map(module => module.id === "bound_collection" ? { ...module, config: { ...module.config, title: "Release history v2" } } : module),
    }});
    assert.equal(draftResponse.status(), 200, await draftResponse.text());
    const draft = (await draftResponse.json()).draft;
    const published = await client.post(`/v1/erp/storefront/pages/${page.id}/publish`, { headers, data: { draft_revision: draft.revision, expected_published_revision: workspace.published_revision } });
    assert.equal(published.status(), 200, await published.text());

    const context = await browser.newContext({ viewport: { width: 1440, height: 1100 } });
    const erpPage = await context.newPage();
    let expectedRestoreConflict = false;
    erpPage.on("response", response => { if (response.status() === 409 && response.url().includes("/restore")) expectedRestoreConflict = true; else if (response.status() >= 400 && !response.url().includes("/favicon")) errors.push(`http:${response.status()} ${response.url()}`); });
    erpPage.on("pageerror", error => errors.push(`runtime:${error.message}`));
    await erpPage.goto(`${erp}/login`, { waitUntil: "domcontentloaded" });
    await erpPage.locator("#erp-email").fill("collection-a@example.com");
    await erpPage.locator("#erp-password").fill("Str0ng!Passw0rd");
    const loginResponse = erpPage.waitForResponse(response => response.url().includes("/v1/auth/login"));
    await erpPage.getByRole("button", { name: "登录", exact: true }).last().click();
    check(checks, "real ERP login", (await loginResponse).status() === 200);
    await erpPage.waitForURL(url => !url.pathname.endsWith("/login"));
    await erpPage.goto(`${erp}/store/design`, { waitUntil: "networkidle" });
    await erpPage.getByText(/发布历史（当前线上版本 2）/).waitFor();
    const body = () => erpPage.locator("body").innerText();
    check(checks, "ERP desktop shows real release history", (await body()).includes("修订 1") && (await body()).includes("修订 2"));
    await erpPage.getByLabel("目标版本").selectOption("1");
    await erpPage.getByText("比较基线为版本 2").waitFor();
    check(checks, "ERP compares target release with current live revision", await erpPage.getByLabel("比较基线").inputValue() === "2");
    await erpPage.screenshot({ path: path.join(evidenceDir, "erp-1440-history-diff.png"), fullPage: true });

    const workspaceTwo = await (await client.get(`/v1/erp/storefront/pages/${page.id}/workspace`, { headers })).json();
    const draftThreeResponse = await client.put(`/v1/erp/storefront/pages/${page.id}/draft`, { headers, data: {
      base_revision: workspaceTwo.draft.revision, schema_version: workspaceTwo.draft.schema_version, template: workspaceTwo.draft.template,
      modules: workspaceTwo.draft.modules.filter(module => module.id !== "retired_collection").map(module => module.id === "bound_collection" ? { ...module, config: { ...module.config, title: "Release history v3" } } : module),
    }});
    const draftThree = (await draftThreeResponse.json()).draft;
    const third = await client.post(`/v1/erp/storefront/pages/${page.id}/publish`, { headers, data: { draft_revision: draftThree.revision, expected_published_revision: workspaceTwo.published_revision } });
    assert.equal(third.status(), 200, await third.text());
    await erpPage.getByTestId("storefront-release-1").getByRole("button", { name: "恢复" }).click();
    await erpPage.getByTestId("storefront-restore-conflict").waitFor();
    check(checks, "stale restore shows recoverable 409 without claiming success", expectedRestoreConflict && (await erpPage.getByTestId("storefront-restore-conflict").innerText()).includes("恢复未执行"));
    const liveAfterConflict = await (await client.get("/v1/shop/storefront/pages/collection-shop-a?shop=collection-shop-a")).json();
    check(checks, "stale restore leaves the newer live pointer untouched", liveAfterConflict.variant_id === "3" && liveAfterConflict.modules.some(module => module.config?.title === "Release history v3"));
    await erpPage.getByRole("button", { name: "使用最新线上版本重试恢复" }).click();
    await erpPage.getByText("已从选定发布版本恢复。").waitFor();
    check(checks, "ERP retry restores selected old release as a new revision", (await body()).includes("当前线上版本 4"));

    const buyer = await context.newPage();
    buyer.on("response", response => { if (response.status() >= 400 && !response.url().includes("/favicon")) errors.push(`http:${response.status()} ${response.url()}`); });
    buyer.on("pageerror", error => errors.push(`runtime:${error.message}`));
    await buyer.goto(`${shopfront}/store/shop/collection-shop-a`, { waitUntil: "networkidle" });
    check(checks, "Shopfront desktop immediately renders complete old snapshot", (await buyer.locator("body").innerText()).includes("Bound collection") && !(await buyer.locator("body").innerText()).includes("Release history v3"));
    await buyer.setViewportSize({ width: 390, height: 844 });
    await buyer.reload({ waitUntil: "networkidle" });
    check(checks, "Shopfront 390px immediately renders restored snapshot", (await buyer.locator("body").innerText()).includes("Bound collection"));
    await buyer.screenshot({ path: path.join(evidenceDir, "shopfront-390-restored.png"), fullPage: true });
    if (errors.length) console.error(JSON.stringify({ browserErrors: errors }, null, 2));
    check(checks, "ERP/Shopfront browser runtime has no unexpected errors", errors.length === 0);
    await fs.writeFile(path.join(evidenceDir, "evidence.json"), JSON.stringify({ ok: true, checks, errors, routeFulfillUsed: false }, null, 2));
    console.log(JSON.stringify({ ok: true, checks, errors, routeFulfillUsed: false }, null, 2));
    await context.close();
  } finally {
    await client.dispose(); await browser.close(); await stop();
    await fs.writeFile(path.join(evidenceDir, "process-logs.json"), JSON.stringify(children.map(child => child.output?.join("") || ""), null, 2));
  }
}

main().catch(error => { console.error(error.stack || error); process.exitCode = 1; });
