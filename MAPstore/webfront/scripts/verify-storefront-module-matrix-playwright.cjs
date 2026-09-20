const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require(process.env.MAP_PLAYWRIGHT_MODULE || "/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright");

const erpBase = process.env.T05_ERP_BASE || "http://127.0.0.1:5475";
const shopBase = process.env.T05_SHOP_BASE || "http://127.0.0.1:5498/store/";
const evidenceDir = process.env.T05_EVIDENCE_DIR || "/private/tmp/map-t05-module-matrix-evidence";
fs.mkdirSync(evidenceDir, { recursive: true });
const matrix = JSON.parse(fs.readFileSync(path.resolve(__dirname, "../../../docs/storefront-module-support-matrix.json"), "utf8"));

(async () => {
  const browser = await chromium.launch({ channel: "chrome", headless: true });
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
  const erp = await context.newPage();
  const shop = await context.newPage();
  const errors = [];
  for (const page of [erp, shop]) page.on("pageerror", (error) => errors.push(error.message));
  await erp.goto(`${erpBase}/login`, { waitUntil: "networkidle" });
  await erp.locator("input").nth(0).fill(process.env.T05_EMAIL || "storefront-merchant@example.com");
  await erp.locator("input").nth(1).fill(process.env.T05_PASSWORD || "Str0ng!Passw0rd");
  await erp.getByRole("button", { name: "登录", exact: true }).last().click();
  await erp.waitForURL((url) => !url.pathname.endsWith("/login"), { timeout: 15000 });
  await erp.goto(`${erpBase}/store/design`, { waitUntil: "networkidle" });
  const pageId = await erp.locator('select[aria-label="选择店铺页面"] option').first().getAttribute("value");
  assert.ok(pageId, "real ERP must expose a storefront page");
  const workspace = await erp.evaluate(async (id) => {
    const session = JSON.parse(localStorage.getItem("map.erp.session") || "{}");
    const response = await fetch(`/v1/erp/storefront/pages/${encodeURIComponent(id)}/workspace`, { headers: { authorization: `Bearer ${session.accessToken || ""}` } });
    if (!response.ok) throw new Error(`workspace API ${response.status}`);
    return response.json();
  }, pageId);
  const registryTypes = Object.keys(workspace.module_registry || {});
  assert.deepEqual(registryTypes.sort(), matrix.modules.map((item) => item.type).sort());
  assert.equal(await erp.locator("body").evaluate((node) => node.scrollWidth <= window.innerWidth), true);
  await erp.screenshot({ path: path.join(evidenceDir, "erp-1440.png"), fullPage: true });
  for (const viewport of [{ width: 1440, height: 1000 }, { width: 390, height: 844 }]) {
    await shop.setViewportSize(viewport);
    await shop.goto(shopBase, { waitUntil: "networkidle" });
    assert.equal(await shop.locator("body").evaluate((node) => node.scrollWidth <= window.innerWidth), true);
    await shop.screenshot({ path: path.join(evidenceDir, `shop-${viewport.width}.png`), fullPage: true });
  }
  assert.deepEqual(errors, []);
  await browser.close();
  console.log(JSON.stringify({ passed: 6, evidenceDir, pageId }, null, 2));
})().catch((error) => { console.error(error.stack || error); process.exitCode = 1; });
