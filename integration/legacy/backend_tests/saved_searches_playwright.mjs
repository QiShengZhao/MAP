import { chromium } from "/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright/index.mjs";
import fs from "node:fs/promises";
import { setTimeout as sleep } from "node:timers/promises";

const base = process.env.T09_SAVED_SEARCH_BASE || "http://127.0.0.1:5898";
const api = process.env.T09_SAVED_SEARCH_API || "http://127.0.0.1:8897";
const evidenceDir = process.env.T09_SAVED_SEARCH_EVIDENCE || `/private/tmp/map-t09-saved-search-${Date.now()}`;
const signal = process.env.T09_SAVED_SEARCH_SIGNAL || `${evidenceDir}/outage`;
await fs.mkdir(evidenceDir, { recursive: true });
const evidence = { checks: [], screenshots: [], errors: [], boundary_errors: [] };
const check = (name, pass, detail = "") => {
  evidence.checks.push({ name, pass, detail });
  if (!pass) throw new Error(`${name}: ${detail}`);
};
const login = async (page, email) => {
  await page.goto(`${base}/store/account`, { waitUntil: "domcontentloaded" });
  await page.locator("#account-email").fill(email);
  await page.locator("#account-password").fill("Str0ng!Passw0rd");
  const response = page.waitForResponse(item => item.url().includes("/v1/auth/login"));
  await page.locator("form").filter({ has: page.locator("#account-email") }).getByRole("button", { name: "登录", exact: true }).click();
  check("real buyer login", (await response).status() === 200, email);
};
const watch = page => {
  page.on("pageerror", error => evidence.errors.push(`runtime:${error.message}`));
  page.on("console", msg => { if (msg.type() === "error") evidence.errors.push(`console:${msg.text()}`); });
  page.on("response", response => { if (response.status() >= 400) evidence.boundary_errors.push(`${response.status()}:${response.url()}`); });
};
const waitForFile = async path => { for (let i = 0; i < 300; i += 1) { try { await fs.access(path); return; } catch {} await sleep(100); } throw new Error(`timed out waiting for ${path}`); };

const browser = await chromium.launch({ channel: "chrome", headless: true });
try {
  const context = await browser.newContext({ viewport: { width: 1440, height: 1100 } });
  const page = await context.newPage(); watch(page);
  await login(page, "mapping-a@example.com");
  const search = "/store/search?q=keyboard&category=t09-category&brand=Atlas&attribute_key=voltage&attribute_value=110V&currency=USD&in_stock=true&min_rating=4&min_price_cents=1000&max_price_cents=3000&country=US";
  await page.goto(`${base}${search}`, { waitUntil: "networkidle" });
  const saveButton = page.locator("button[aria-pressed]").first();
  const saveResponse = page.waitForResponse(response => response.url().includes("/v1/shop/saved-searches") && response.request().method() === "POST");
  await saveButton.click();
  check("real saved-search POST", (await saveResponse).status() === 200, "account persistence accepted");
  await page.locator('button[aria-pressed="true"]').first().waitFor({ timeout: 10000 });
  check("saved button becomes active", await saveButton.getAttribute("aria-pressed").then(value => value === "true"), "server result reflected in search page");
  await page.screenshot({ path: `${evidenceDir}/search-1440-saved.png`, fullPage: true }); evidence.screenshots.push("search-1440-saved.png");

  await page.reload({ waitUntil: "networkidle" });
  check("same-tab refresh restores saved state", await page.getByRole("button", { name: /移除搜索|Remove saved search/ }).count() === 1, "saved state came from the account API");
  const second = await browser.newPage({ viewport: { width: 1440, height: 1100 } }); watch(second);
  await login(second, "mapping-a@example.com");
  await second.goto(`${base}/store/`, { waitUntil: "networkidle" });
  const shelf = second.getByRole("region", { name: /已保存的搜索|Saved searches/ });
  await shelf.waitFor();
  check("new tab restores account search", (await shelf.innerText()).toLowerCase().includes("keyboard"), "same buyer sees the persisted search");
  const rename = shelf.getByRole("button", { name: /重命名|Rename/ }).first();
  await rename.click();
  const renameInput = shelf.getByRole("textbox", { name: /重命名|Rename/ });
  await renameInput.fill("Keyboard renamed");
  const renameResponse = second.waitForResponse(response => response.url().includes("/v1/shop/saved-searches/") && response.request().method() === "PATCH");
  await shelf.getByRole("button", { name: /保存|Save/ }).click();
  check("real rename request", (await renameResponse).status() === 200, "account label updated");
  await shelf.getByText("Keyboard renamed", { exact: true }).waitFor();
  const remove = shelf.getByRole("button", { name: /移除搜索|Remove saved search/ });
  const removeResponse = second.waitForResponse(response => response.url().includes("/v1/shop/saved-searches/") && response.request().method() === "DELETE");
  await remove.click();
  check("real delete request", (await removeResponse).status() === 200, "account search deleted");
  await second.reload({ waitUntil: "networkidle" });
  check("deleted search is not restored", !(await second.locator("body").innerText()).includes("Keyboard renamed"), "delete survives refresh");

  const other = await browser.newPage({ viewport: { width: 1440, height: 1100 } }); watch(other);
  await login(other, "mapping-b@example.com");
  await other.goto(`${base}/store/`, { waitUntil: "networkidle" });
  check("buyer ownership isolation", !(await other.locator("body").innerText()).includes("Keyboard renamed"), "second buyer receives no first buyer search");
  const anonymous = await browser.newPage({ viewport: { width: 1440, height: 1100 } }); watch(anonymous);
  await anonymous.goto(`${base}/store/`, { waitUntil: "networkidle" });
  check("anonymous is not shown account saves", await anonymous.getByRole("region", { name: /已保存的搜索|Saved searches/ }).count() === 0, "no token means no server saved-search result");

  await fs.writeFile(`${signal}.ready`, "ready\n");
  await waitForFile(`${signal}.release`);
  await page.goto(`${base}/store/`, { waitUntil: "domcontentloaded" });
  const outageShelf = page.getByRole("region", { name: /已保存的搜索|Saved searches/ });
  await outageShelf.getByRole("alert").waitFor({ timeout: 15000 });
  check("service failure does not show fake saved data", !(await outageShelf.innerText()).includes("Keyboard"), "account result remains an explicit error");
  await page.setViewportSize({ width: 390, height: 844 });
  check("Shopfront 390 has no horizontal overflow", await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1), "mobile buyer layout remains bounded");
  await page.screenshot({ path: `${evidenceDir}/search-390-outage.png`, fullPage: true }); evidence.screenshots.push("search-390-outage.png");
  check("no runtime errors", evidence.errors.filter(item => item.startsWith("runtime:")).length === 0, evidence.errors.join(" | "));
} catch (error) {
  evidence.errors.push(error instanceof Error ? error.stack : String(error));
  throw error;
} finally {
  await browser.close();
  await fs.writeFile(`${evidenceDir}/evidence.json`, JSON.stringify(evidence, null, 2));
}
console.log(`T09 saved searches: ${evidence.checks.filter(item => item.pass).length}/${evidence.checks.length} checks passed`);
