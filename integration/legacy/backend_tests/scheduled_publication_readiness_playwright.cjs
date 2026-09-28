/* Desktop ERP acceptance for the real scheduled-publication readiness item.
 * Requires the companion isolated harness on 8297 and ERP Vite on 5297.
 * No route interception or API response fixtures are used. */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const { chromium } = require(process.env.MAP_PLAYWRIGHT_MODULE || "playwright");

const erp = process.env.SCHEDULED_READINESS_ERP || "http://127.0.0.1:5297";
const evidencePath = process.env.SCHEDULED_READINESS_EVIDENCE || "/tmp/map-scheduled-readiness-acceptance.json";
const password = "Str0ng!Passw0rd";
const evidence = { responses: [], assertions: [] };
fs.mkdirSync(require("node:path").dirname(evidencePath), { recursive: true });

function check(condition, message) {
  assert.ok(condition, message);
  evidence.assertions.push(message);
}

function track(page) {
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  page.on("console", message => {
    if (message.type() === "error" && !message.text().includes("404 (Not Found)")) errors.push(message.text());
  });
  page.on("response", response => {
    if (response.url().includes("/v1/erp/")) evidence.responses.push({
      method: response.request().method(), status: response.status(), url: response.url(),
    });
  });
  return errors;
}

async function login(page, email) {
  await page.goto(`${erp}/login`, { waitUntil: "networkidle" });
  await page.locator("input").nth(0).fill(email);
  await page.locator("input").nth(1).fill(password);
  await page.getByRole("button", { name: "登录", exact: true }).last().click();
  await page.waitForURL(url => !url.pathname.endsWith("/login"), { timeout: 15_000 });
}

async function readiness(page) {
  const response = page.waitForResponse(r => r.url().includes("/v1/erp/opening-readiness") && r.status() === 200);
  await page.goto(`${erp}/store?tab=profile`, { waitUntil: "networkidle" });
  const body = await (await response).json();
  return { body, checklist: page.getByRole("region", { name: "开店准备清单" }) };
}

function item(body, key) {
  const result = body.items.find(row => row.key === key);
  assert.ok(result, `response includes ${key}`);
  return result;
}

(async () => {
  const browser = await chromium.launch({ channel: "chrome", headless: true });
  try {
    const a = await browser.newContext();
    const b = await browser.newContext();
    const pageA = await a.newPage();
    const pageB = await b.newPage();
    const errors = [...track(pageA), ...track(pageB)];
    await login(pageA, "schedule-a@example.com");
    await pageA.goto(`${erp}/store/design`, { waitUntil: "networkidle" });
    await pageA.getByPlaceholder("如 acme-store").fill("scheduled-readiness-a");
    await pageA.getByPlaceholder("如 Acme Store").fill("Scheduled readiness A");
    await pageA.getByPlaceholder("如 home").fill("home");
    await pageA.getByPlaceholder("如 店铺首页").fill("Scheduled readiness acceptance");
    await pageA.getByRole("button", { name: "创建并开始装修", exact: true }).click();
    await pageA.getByRole("heading", { name: "店铺装修", exact: true }).waitFor();
    await pageA.getByRole("button", { name: "主视觉", exact: true }).click();
    await pageA.locator("input").first().fill("Published baseline");
    await pageA.getByRole("status").filter({ hasText: "草稿已保存" }).waitFor();
    await pageA.getByRole("button", { name: "发布", exact: true }).click();
    await pageA.getByText("已发布当前店铺版本。", { exact: true }).waitFor();
    const hero = pageA.locator('ol[aria-label="模块排序"] li').filter({ hasText: "主视觉" }).first();
    await hero.getByRole("button").first().click();
    await pageA.locator("input").first().fill("Scheduled, not published");
    await pageA.getByRole("status").filter({ hasText: "草稿已保存" }).waitFor();

    await pageA.getByRole("button", { name: "定时发布", exact: true }).first().click();
    const datetime = pageA.locator('input[type="datetime-local"]').first();
    const localTime = "2035-01-02T03:04";
    const scheduledResponse = pageA.waitForResponse(r => r.request().method() === "POST" && r.url().endsWith("/schedule") && r.status() === 200);
    await datetime.fill(localTime);
    await pageA.getByRole("button", { name: "确认排期", exact: true }).click();
    const schedule = await (await scheduledResponse).json();
    const publishAt = schedule.schedule?.publish_at || schedule.publish_at;
    check(typeof publishAt === "string", "real schedule response includes its persisted publish time");
    await pageA.getByText("已排期至", { exact: false }).waitFor();

    const aInitial = await readiness(pageA);
    const scheduled = item(aInitial.body, "scheduled_publication");
    const publication = item(aInitial.body, "publication");
    check(scheduled.status === "pending", "A sees its future schedule as a pending operational todo");
    check(scheduled.evidence.scheduled === 1 && scheduled.evidence.next_publish_at === publishAt,
      "A readiness response exposes the real count and exact persisted schedule time");
    check(scheduled.reason.includes("不会算作已发布"), "scheduled readiness explicitly preserves not-published semantics");
    check(publication.evidence.published_pages === 1,
      "scheduling the changed draft does not fabricate another published page");
    const scheduledCard = aInitial.checklist.locator("li").filter({ hasText: "待执行装修排期" });
    await scheduledCard.getByText("待处理", { exact: true }).waitFor();
    await scheduledCard.locator("details > summary").click();
    await scheduledCard.getByText(publishAt, { exact: false }).waitFor();
    const href = await scheduledCard.getByRole("link", { name: "打开配置入口" }).getAttribute("href");
    check(href === "/store/design", "A pending todo exposes the desktop design entry point");

    await login(pageB, "schedule-b@example.com");
    const bInitial = await readiness(pageB);
    const foreign = item(bInitial.body, "scheduled_publication");
    check(foreign.status === "ready" && foreign.evidence.scheduled === 0,
      "B receives no A schedule through the tenant-scoped readiness service");
    const bText = await pageB.locator("body").innerText();
    check(!bText.includes(publishAt), "B desktop checklist does not render A schedule time");

    await scheduledCard.getByRole("link", { name: "打开配置入口" }).click();
    await pageA.getByRole("region", { name: "发布排期" }).waitFor();
    pageA.once("dialog", dialog => dialog.accept());
    const cancelledResponse = pageA.waitForResponse(r => r.request().method() === "POST" && r.url().includes("/schedules/") && r.url().endsWith("/cancel") && r.status() === 200);
    await pageA.getByRole("region", { name: "发布排期" }).getByRole("button", { name: "取消排期", exact: true }).click();
    await cancelledResponse;
    const aAfterCancel = await readiness(pageA);
    const cancelled = item(aAfterCancel.body, "scheduled_publication");
    check(cancelled.status === "ready" && cancelled.evidence.scheduled === 0,
      "after real cancellation and refresh, A pending todo disappears");
    check(!(await aAfterCancel.checklist.innerText()).includes(publishAt),
      "A refreshed checklist no longer renders the cancelled schedule time");
    check(errors.length === 0, `no browser runtime errors: ${JSON.stringify(errors)}`);
    const failures = evidence.responses.filter(response => response.status >= 400);
    assert.deepEqual(failures, [], `unexpected real ERP responses: ${JSON.stringify(failures)}`);
    await pageA.screenshot({ path: evidencePath.replace(/\.json$/, ".png"), fullPage: true });
    console.log(JSON.stringify({ ok: true, ...evidence }, null, 2));
  } finally {
    fs.writeFileSync(evidencePath, JSON.stringify(evidence, null, 2));
    await browser.close();
  }
})().catch(error => { console.error(error.stack || error); process.exitCode = 1; });
