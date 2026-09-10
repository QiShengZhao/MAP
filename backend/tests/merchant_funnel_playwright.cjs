/* Real isolated Order fixtures -> ERP auth tenant -> Order RPC -> desktop UI. */
const fs = require('node:fs');
const assert = require('node:assert/strict');
const { chromium } = require(process.env.MAP_PLAYWRIGHT_MODULE || 'playwright');
const base = 'http://127.0.0.1:5197';
const root = '/tmp/map-merchant-funnel-acceptance';
fs.mkdirSync(root, { recursive: true });
const evidence = { checks: [], snapshots: [] };
const check = (name, passed) => evidence.checks.push({ name, passed });
const amounts = rows => Object.fromEntries(rows.map(r => [r.currency, r.amount_cents]));

(async () => {
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  try {
    for (const merchant of ['a', 'b']) {
      const context = await browser.newContext({ viewport: { width: 1440, height: 1100 } });
      const page = await context.newPage();
      await page.goto(`${base}/login`);
      await page.locator('input').nth(0).fill(`funnel-${merchant}@example.com`);
      await page.locator('input').nth(1).fill('Str0ng!Passw0rd');
      await page.getByRole('button', { name: '登录', exact: true }).last().click();
      await page.waitForURL(url => !url.pathname.endsWith('/login'));
      const waitFunnel = days => page.waitForResponse(r => new URL(r.url()).pathname === '/v1/erp/analytics/merchant-funnel' && new URL(r.url()).searchParams.get('days') === String(days));
      const first = waitFunnel(7);
      await page.goto(`${base}/stats?tab=overview`);
      const response = await first;
      assert.equal(response.status(), 200, await response.text());
      const data = await response.json();
      evidence.snapshots.push({ merchant, days: 7, data });
      const panel = page.getByRole('region', { name: '商家经营漏斗', exact: true });
      await panel.getByText('GMV（支付确认）', { exact: true }).waitFor();
      const expected = merchant === 'a' ? { EUR: 2700, USD: 1250 } : { USD: 9900 };
      check(`${merchant} 7d seller-isolated paid-at GMV by currency`, JSON.stringify(amounts(data.money.gmv_by_currency)) === JSON.stringify(expected));
      check(`${merchant} verified refund currency amounts`, JSON.stringify(amounts(data.money.refunds_by_currency)) === JSON.stringify(merchant === 'a' ? { EUR: 100, USD: 250 } : { USD: 900 }));
      check(`${merchant} pending/missing paid_at/test orders excluded from paid`, data.stages.find(s => s.key === 'paid').count === (merchant === 'a' ? 2 : 1));
      check(`${merchant} browser stages unknown rather than zero`, data.stages.filter(s => ['product_view','add_to_cart','begin_checkout','payment_redirect'].includes(s.key)).every(s => s.count === null && s.status === 'unavailable') && (await panel.innerText()).includes('当前不可归因'));
      const panelText = await panel.innerText();
      check(`${merchant} separate currency UI`, merchant === 'a' ? panelText.includes('USD 12.50') && panelText.includes('EUR 27.00') && !panelText.includes('99.00') : panelText.includes('USD 99.00') && !panelText.includes('EUR 27.00'));
      await panel.screenshot({ path: `${root}/merchant-${merchant}-7d.png` });
      const next = waitFunnel(30);
      await page.getByRole('button', { name: '30 天', exact: true }).click();
      const nextResponse = await next;
      assert.equal(nextResponse.status(), 200);
      const thirty = await nextResponse.json();
      evidence.snapshots.push({ merchant, days: 30, data: thirty });
      check(`${merchant} window switch uses paid/verified timestamps`, thirty.window.days === 30 && amounts(thirty.money.gmv_by_currency).USD === (merchant === 'a' ? 1750 : 9900) && amounts(thirty.money.refunds_by_currency).USD === (merchant === 'a' ? 300 : 900));
      if (merchant === 'a') {
        // Re-enter a successfully cached 7-day window while its real refresh
        // transport is offline. Do not reload the whole page and erase cache.
        // ERP query defaults keep successful data fresh for 10 seconds.
        // Let that real interval expire; do not manipulate query internals.
        await page.waitForTimeout(10500);
        await page.route('**/v1/erp/analytics/merchant-funnel?*', route => route.abort('connectionfailed'));
        const failedRefresh = page.waitForEvent('requestfailed', request => request.url().includes('/analytics/merchant-funnel?'));
        await page.getByRole('button', { name: '7 天', exact: true }).click();
        await failedRefresh;
        await panel.getByRole('alert').waitFor({ timeout: 20000 });
        const failedText = await panel.innerText();
        evidence.failureText = failedText;
        check('failed cached refresh hides all old money', !failedText.includes('USD 12.50') && !failedText.includes('EUR 27.00') && !failedText.includes('USD 2.50'));
        await panel.screenshot({ path: `${root}/merchant-a-offline-refresh.png` });
        await page.unroute('**/v1/erp/analytics/merchant-funnel?*');
        await page.route('**/v1/erp/analytics/merchant-funnel?*', async route => {
          await new Promise(resolve => setTimeout(resolve, 700));
          await route.continue();
        });
        const recovery = waitFunnel(7);
        await panel.getByRole('button', { name: /重试/ }).click();
        check('retry loading hides previous amounts', !(await panel.innerText()).includes('USD 12.50') && !(await panel.innerText()).includes('EUR 27.00'));
        const recoveredResponse = await recovery;
        assert.equal(recoveredResponse.status(), 200);
        const recovered = await recoveredResponse.json();
        await panel.getByText('GMV（支付确认）', { exact: true }).waitFor();
        const restoredText = await panel.innerText();
        check('retry restores actual A GMV/refunds without B data', recovered.tenant_id === data.tenant_id
          && amounts(recovered.money.gmv_by_currency).USD === 1250 && amounts(recovered.money.gmv_by_currency).EUR === 2700
          && restoredText.includes('USD 12.50') && restoredText.includes('EUR 27.00') && restoredText.includes('USD 2.50')
          && !restoredText.includes('USD 99.00') && await panel.getByRole('alert').count() === 0);
        await panel.screenshot({ path: `${root}/merchant-a-retry-recovered.png` });
      }
      await context.close();
    }
    check('A/B API snapshots have different authorized tenants', evidence.snapshots[0].data.tenant_id !== evidence.snapshots[2].data.tenant_id);
    console.log(JSON.stringify(evidence.checks, null, 2));
    if (evidence.checks.some(c => !c.passed)) process.exitCode = 1;
  } catch (error) {
    evidence.fatal = String(error.stack || error); console.error(evidence.fatal); process.exitCode = 1;
  } finally {
    fs.writeFileSync(`${root}/evidence.json`, JSON.stringify(evidence, null, 2));
    await browser.close();
  }
})();
