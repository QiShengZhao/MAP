import { chromium } from "/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright/index.mjs";
import fs from "node:fs/promises";

const apiBase = process.env.T11_API_BASE || "http://127.0.0.1:8897";
const erpBase = process.env.T11_ERP_BASE || "http://127.0.0.1:5899";
const shopBase = process.env.T11_SHOP_BASE || "http://127.0.0.1:5898";
const evidenceDir = process.env.T11_EVIDENCE_DIR || "/private/tmp/map-t11-identity-links";
await fs.mkdir(evidenceDir, { recursive: true });

const evidence = { checks: [], screenshots: [], errors: [] };
const check = (name, pass, detail = "") => {
  evidence.checks.push({ name, pass, detail });
  if (!pass) throw new Error(`${name}: ${detail}`);
};

const browser = await chromium.launch({ channel: "chrome", headless: true });
try {
  const context = await browser.newContext({ viewport: { width: 1440, height: 1100 } });
  const page = await context.newPage();
  page.on("console", msg => { if (msg.type() === "error") evidence.errors.push(`console:${msg.text()}`); });
  page.on("response", response => {
    if (response.status() >= 400) evidence.errors.push(`http:${response.status()}:${response.url()}`);
  });
  page.on("pageerror", err => evidence.errors.push(`runtime:${err.message}`));

  await page.goto(`${erpBase}/login`, { waitUntil: "domcontentloaded" });
  await page.locator("#erp-email").fill("mapping-admin@example.com");
  await page.locator("#erp-password").fill("Str0ng!Passw0rd");
  const loginResponse = page.waitForResponse(response => response.url().includes("/v1/auth/login"));
  await page.getByRole("button", { name: "登录", exact: true }).last().click();
  check("real ERP login", (await loginResponse).status() === 200, "platform admin login accepted");
  await page.waitForURL(url => !url.pathname.endsWith("/login"), { timeout: 15000 });
  await page.waitForFunction(() => !document.body.innerText.includes("正在核验账号身份"), { timeout: 15000 });
  await page.goto(`${erpBase}/stock?tab=identity-links`, { waitUntil: "networkidle" });
  const featureSelect = page.locator('select[aria-label="更多工作区功能"]');
  if (await featureSelect.count()) await featureSelect.selectOption("identity-links");
  const panel = page.getByRole("region", { name: "同款归并治理" });
  console.log(`ERP route=${page.url()}\n${(await page.locator("body").innerText()).slice(0, 2400)}`);
  await panel.waitFor();
  check("ERP desktop governance panel", await panel.isVisible(), "platform ERP panel is visible at 1440px");
  check("exact variant is shown", (await panel.textContent())?.includes("offer-variant-1") ?? false, "variant identity is displayed");
  check("legacy link is not silently treated as governed", (await panel.textContent())?.includes("legacy approval · 未完成证据化归并") ?? false, "legacy state is explicit");
  await page.screenshot({ path: `${evidenceDir}/erp-1440-before.png`, fullPage: true });
  evidence.screenshots.push("erp-1440-before.png");

  await panel.getByLabel("目标平台主档").selectOption("offer-master-1");
  await panel.getByLabel("同款依据").selectOption("platform_binding");
  await panel.getByLabel("可审计证据 JSON").fill(JSON.stringify({ binding_id: "t11-browser-binding", target_master_id: "offer-master-1", review_note: "T11 platform ERP browser review" }, null, 2));
  await panel.getByLabel("归并操作原因").fill("平台复核：人工绑定同款依据");
  const mergeResponse = page.waitForResponse(response => response.url().includes("/identity-links/merge") && response.request().method() === "POST");
  await panel.getByRole("button", { name: /确认归并/ }).click();
  check("real merge request", (await mergeResponse).status() === 200, "platform curator merge accepted by the real API");
  const offerSelect = panel.locator("select").first();
  await page.waitForFunction(element => element?.selectedOptions?.[0]?.textContent?.includes("v2"), await offerSelect.elementHandle());
  check("version increments after merge", await offerSelect.locator("option:checked").textContent().then(text => text?.includes("v2") ?? false), "optimistic version is rendered");
  await panel.getByRole("button", { name: "查看归并历史" }).click();
  await panel.getByText("归并治理历史", { exact: true }).waitFor();
  check("dedicated governance history", (await panel.textContent())?.includes("平台复核：人工绑定同款依据") ?? false, "merge reason is visible without reusing Offer approval history");
  await page.screenshot({ path: `${evidenceDir}/erp-1440-merged.png`, fullPage: true });
  evidence.screenshots.push("erp-1440-merged.png");

  const shopResponse = await context.request.get(`${apiBase}/v1/shop/marketplace/product-offers/offer-product-1?shop=mapping-a&variant_id=offer-variant-1`);
  check("real Shopfront comparable-offers API", shopResponse.status() === 200, `status=${shopResponse.status()}`);
  const comparable = await shopResponse.json();
  const variants = [...new Set((comparable.offers ?? []).map(row => row.variant_id).filter(Boolean))];
  check("comparable offers keep exact SKU", variants.length <= 1 && (!variants.length || variants[0] === "offer-variant-1"), JSON.stringify(variants));

  await page.setViewportSize({ width: 390, height: 844 });
  check("ERP scope remains desktop-only", !(await page.locator('body').getAttribute("data-mobile-erp")), "no mobile ERP mode is introduced");
  await page.screenshot({ path: `${evidenceDir}/erp-390-boundary.png`, fullPage: true });
  evidence.screenshots.push("erp-390-boundary.png");
  const expectedBoundaryErrors = evidence.errors.filter(item => item.includes("http:403:") || item.includes("http:404:") || item.includes("status of 403") || item.includes("status of 404"));
  const unexpectedErrors = evidence.errors.filter(item => !expectedBoundaryErrors.includes(item));
  check("no unexpected browser errors", unexpectedErrors.length === 0, `expected boundary responses: ${expectedBoundaryErrors.join(" | ")}; unexpected: ${unexpectedErrors.join(" | ")}`);
} catch (error) {
  evidence.errors.push(error instanceof Error ? error.stack : String(error));
  throw error;
} finally {
  await browser.close();
  await fs.writeFile(`${evidenceDir}/evidence.json`, JSON.stringify(evidence, null, 2));
}

console.log(`T11 identity-link Playwright: ${evidence.checks.filter(item => item.pass).length}/${evidence.checks.length} checks passed`);
