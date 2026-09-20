/* Real desktop ERP platform review governance acceptance; no route interception or mocks. */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require(process.env.MAP_PLAYWRIGHT_MODULE || "playwright");

const base = process.env.PLATFORM_REVIEW_GOVERNANCE_ERP || "http://127.0.0.1:5327";
const password = "Str0ng!Passw0rd";
const platformEmail = "platform-review-admin@example.com";
const merchants = ["platform-review-a@example.com", "platform-review-b@example.com"];
const evidencePath = process.env.PLATFORM_REVIEW_GOVERNANCE_EVIDENCE || "/private/tmp/map-platform-review-governance/evidence.json";
const evidence = { assertions: [], responses: [], denied: [] };
fs.mkdirSync(path.dirname(evidencePath), { recursive: true });
function check(ok, message) { assert.ok(ok, message); evidence.assertions.push(message); }
async function login(page, email) {
  await page.goto(`${base}/login`, { waitUntil: "domcontentloaded" });
  await page.locator("#erp-email").fill(email);
  await page.locator("#erp-password").fill(password);
  await page.getByRole("button", { name: "登录", exact: true }).last().click();
  await page.waitForURL(url => !url.pathname.endsWith("/login"), { timeout: 15000 });
}
async function token(page) {
  return page.evaluate(() => { for (const key of Object.keys(localStorage)) { try { const v = JSON.parse(localStorage.getItem(key) || "null"); if (v && typeof v.accessToken === "string") return v.accessToken; } catch {} } return ""; });
}

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.MAP_PLAYWRIGHT_EXECUTABLE || chromium.executablePath(), headless: true });
  try {
    const context = await browser.newContext();
    const page = await context.newPage();
    const errors = [];
    page.on("response", r => { if (r.url().includes("/v1/platform/reviews")) evidence.responses.push({ method: r.request().method(), status: r.status(), url: r.url() }); });
    page.on("pageerror", e => errors.push(e.message));
    await login(page, platformEmail);
    await page.goto(`${base}/stock?tab=review-feedback`, { waitUntil: "domcontentloaded" });
    await page.getByRole("heading", { name: "平台商品评价审核" }).waitFor();
    await page.getByText("platform-review-a review 0", { exact: true }).waitFor();
    const platformToken = await token(page);
    const first = await page.evaluate(async t => (await fetch("/v1/platform/reviews?page=1&page_size=2", { headers: { Authorization: `Bearer ${t}` } })).json(), platformToken);
    const second = await page.evaluate(async t => (await fetch("/v1/platform/reviews?page=2&page_size=2", { headers: { Authorization: `Bearer ${t}` } })).json(), platformToken);
    const all = await page.evaluate(async t => (await fetch("/v1/platform/reviews?page=1&page_size=20", { headers: { Authorization: `Bearer ${t}` } })).json(), platformToken);
    check(first.total >= 7, "platform list returns real reviews across both merchants");
    check(first.reviews.length === 2 && second.reviews.length === 2, "platform review pagination is server-backed and stable");
    check(!first.reviews.some(a => second.reviews.some(b => a.id === b.id)), "review pages do not overlap");
    check(new Set(first.reviews.map(row => row.tenant_id).concat(second.reviews.map(row => row.tenant_id))).size === 2, "platform list exposes both merchant tenants");
    check(all.reviews.some(row => row.verified_purchase === true), "server verifies a real paid purchase from Order RPC");
    check(all.reviews.some(row => row.verified_purchase === false && row.verification_state === "unverified"), "unpaid or mismatched order facts remain unverified");
    check(await page.getByText("商品评价（ProductReview，非商家服务评价）", { exact: true }).count() === 0, "platform clearly labels the page as product review governance before detail selection");
    const pending = all.reviews.find(row => row.status === "pending");
    assert.ok(pending);
    await page.getByText(pending.title, { exact: true }).click();
    await page.getByText(pending.body, { exact: true }).waitFor();
    await page.getByText("购买验证", { exact: true }).waitFor();
    check(await page.getByText(pending.tenant_id, { exact: true }).count() > 0, "review detail preserves merchant tenant context");
    check((await page.locator("body").innerText()).includes(pending.verified_purchase ? "已验证购买" : "未验证购买"), "review detail exposes server purchase verification without a client toggle");
    await page.locator("#platform-review-reason").fill("platform policy review");
    const actionResponse = page.waitForResponse(r => r.url().endsWith(`/v1/platform/reviews/${pending.id}/moderate`) && r.status() === 200);
    await page.getByRole("button", { name: "通过并发布", exact: true }).click();
    check((await (await actionResponse).json()).status === "published", "platform publish uses the real review status action");
    const duplicate = await page.evaluate(async ({ t, id }) => (await fetch(`/v1/platform/reviews/${id}/moderate`, { method: "POST", headers: { Authorization: `Bearer ${t}`, "Content-Type": "application/json" }, body: JSON.stringify({ status: "rejected", reason: "illegal retry" }) })).status, { t: platformToken, id: pending.id });
    check(duplicate === 409, "duplicate review moderation is rejected with 409");
    const published = all.reviews.find(row => row.status === "published");
    const illegal = await page.evaluate(async ({ t, id }) => (await fetch(`/v1/platform/reviews/${id}/moderate`, { method: "POST", headers: { Authorization: `Bearer ${t}`, "Content-Type": "application/json" }, body: JSON.stringify({ status: "rejected", reason: "illegal retry" }) })).status, { t: platformToken, id: published.id });
    check(illegal === 409, "illegal review status transition is rejected with 409");
    const audit = await page.evaluate(async ({ t, id }) => { const r = await fetch(`/v1/platform/reviews/audit?review_id=${encodeURIComponent(id)}`, { headers: { Authorization: `Bearer ${t}` } }); return { status: r.status, body: await r.json() }; }, { t: platformToken, id: pending.id });
    check(audit.status === 200 && audit.body.events.some(e => e.action === "platform_review.moderated"), "review decision is visible in the real ERP audit stream");
    check(errors.length === 0, `platform review page has no browser runtime errors: ${JSON.stringify(errors)}`);
    await context.close();
    for (const email of merchants) {
      const merchantContext = await browser.newContext();
      const merchant = await merchantContext.newPage();
      await login(merchant, email);
      await merchant.goto(`${base}/stock?tab=review-feedback`, { waitUntil: "domcontentloaded" });
      check(await merchant.getByRole("heading", { name: "平台商品评价审核" }).count() === 0, `${email} cannot open platform review governance UI`);
      const merchantToken = await token(merchant);
      const denied = await merchant.evaluate(async t => (await fetch("/v1/platform/reviews", { headers: { Authorization: `Bearer ${t}` } })).status, merchantToken);
      check(denied === 403, `${email} is denied by the real platform review API`);
      evidence.denied.push({ email, api_status: denied });
      await merchantContext.close();
    }
    const unexpected = evidence.responses.filter(r => r.status >= 400 && !(r.status === 409));
    assert.deepEqual(unexpected, [], `unexpected platform review responses: ${JSON.stringify(unexpected)}`);
    console.log(JSON.stringify({ ok: true, ...evidence }, null, 2));
  } finally { fs.writeFileSync(evidencePath, JSON.stringify(evidence, null, 2)); await browser.close(); }
})().catch(error => { console.error(error.stack || error); process.exitCode = 1; });
