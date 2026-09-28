/* Desktop ERP acceptance against the isolated local harness and ERP Vite.
 * Buyer storefront mobile preview is a separate, unchanged editor feature. */
const assert = require('node:assert/strict');
const { chromium } = require(process.env.MAP_PLAYWRIGHT_MODULE || 'playwright');
const base = process.env.READINESS_UI_BASE || 'http://127.0.0.1:5194';
if (new URL(base).hostname !== '127.0.0.1') throw new Error('Local acceptance only');

async function assertPageFits(page, width) {
  const sizes = await page.evaluate(() => {
    const main = document.getElementById('erp-main');
    return { viewport: window.innerWidth, document: document.documentElement.scrollWidth,
      main: main.scrollWidth, mainClient: main.clientWidth };
  });
  assert.equal(sizes.viewport, width);
  assert(sizes.document <= sizes.viewport + 1, `document overflow: ${JSON.stringify(sizes)}`);
  assert(sizes.main <= sizes.mainClient + 1, `main overflow: ${JSON.stringify(sizes)}`);
}

(async () => {
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 1100 } });
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.goto(`${base}/login`);
    await page.locator('input').nth(0).fill('storefront-merchant@example.com');
    await page.locator('input').nth(1).fill('Str0ng!Passw0rd');
    await page.getByRole('button', { name: '登录', exact: true }).last().click();
    await page.waitForURL(url => !url.pathname.endsWith('/login'));
    const loaded = page.waitForResponse(r => r.url().includes('/v1/erp/opening-readiness'));
    await page.goto(`${base}/store?tab=profile`);
    const response = await loaded;
    assert.equal(response.status(), 200);
    const body = await response.json();
    assert.equal(body.items.find(x => x.key === 'aftersales').status, 'pending');
    const checklist = page.getByRole('region', { name: '开店准备清单' });
    await checklist.getByText('只读当前租户事实，不计算完成率，也不代替完整交易验收。').waitFor();
    assert.equal(await checklist.locator('li').count(), 6);
    await checklist.getByLabel('目的地国家（两位代码）').fill('US');
    await checklist.getByLabel('商品 ID', { exact: true }).fill('missing-product');
    const checked = page.waitForResponse(r => r.url().includes('/opening-readiness?') && r.url().includes('missing-product'));
    await checklist.getByRole('button', { name: '核对指定范围' }).click();
    assert.equal((await checked).status(), 200);
    await checklist.getByText('商品不存在或不属于当前租户。').waitFor();
    const links = await checklist.locator('a').evaluateAll(nodes => nodes.map(n => n.getAttribute('href')));
    assert(links.includes('/store/design') && links.includes('/logistics?tab=carriers'));
    await assertPageFits(page, 1440);
    await page.screenshot({ path: '/tmp/map-opening-readiness-desktop-1440.png' });
    assert.equal(await page.getByRole('complementary', { name: 'ERP 主导航' }).isVisible(), true);
    // Network failure, not a fabricated API payload: stale facts must disappear.
    await page.route('**/v1/erp/opening-readiness**', route => route.abort('failed'));
    await checklist.getByRole('button', { name: '刷新事实' }).click();
    await checklist.getByRole('alert').waitFor();
    assert.equal(await checklist.locator('li').count(), 0);
    await page.unroute('**/v1/erp/opening-readiness**');
    await page.goto(`${base}/store?tab=profile`);
    const setup = page.getByRole('region', { name: '售后政策配置' });
    await setup.getByLabel('政策站点代码').fill('returns-site');
    await setup.getByLabel('政策站点名称').fill('Acceptance policy site');
    await setup.getByLabel('售后政策页面标题').fill('Acceptance returns policy');
    await setup.getByRole('button', { name: '创建售后政策草稿' }).scrollIntoViewIfNeeded();
    await assertPageFits(page, 1440);
    const createBox = await setup.getByRole('button', { name: '创建售后政策草稿' }).boundingBox();
    assert(createBox && createBox.x >= 0 && createBox.x + createBox.width <= 1441);
    await page.screenshot({ path: '/tmp/map-opening-policy-form-desktop-1440.png' });
    await setup.getByRole('button', { name: '创建售后政策草稿' }).click();
    await setup.getByRole('link', { name: '打开装修编辑器配置政策' }).scrollIntoViewIfNeeded();
    await assertPageFits(page, 1440);
    await setup.getByRole('link', { name: '打开装修编辑器配置政策' }).click();
    await page.getByRole('heading', { name: '店铺装修', exact: true }).waitFor();
    await page.getByRole('button', { name: '富文本', exact: true }).click();
    await page.getByLabel('正文', { exact: true }).fill('Acceptance merchant returns policy');
    await page.waitForFunction(() => document.querySelector('[role="status"]')?.textContent?.includes('草稿已保存'));
    const published = page.waitForResponse(r => r.url().endsWith('/publish') && r.request().method() === 'POST');
    await page.getByRole('button', { name: '发布', exact: true }).click();
    assert.equal((await published).status(), 200);
    const finalRead = page.waitForResponse(r => r.url().includes('/v1/erp/opening-readiness'));
    await page.goto(`${base}/store?tab=profile`);
    const finalPolicy = (await (await finalRead).json()).items.find(x => x.key === 'aftersales');
    assert.equal(finalPolicy.status, 'ready');
    await page.getByRole('heading', { name: '已发布售后政策' }).waitFor();
    await assertPageFits(page, 1440);
    assert.equal(await page.getByRole('complementary', { name: 'ERP 主导航' }).isVisible(), true);
    await page.screenshot({ path: '/tmp/map-opening-policy-desktop-1440.png' });
    assert.deepEqual(errors, []);
    console.log('PASS desktop 1440 ERP gateway login/readiness, scoped check, failed refresh, links, real policy create/save/publish/readback');
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
