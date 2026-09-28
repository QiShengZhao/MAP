/* Real isolated buyer behavior -> verified seller attribution -> ERP funnel.
 * Run only with merchant_behavior_local_harness.py on 8197, Shopfront Vite on
 * 5198, and ERP Vite on 5197. No mocked HTTP responses or payment providers.
 */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { execFileSync } = require('node:child_process');
const { chromium, request } = require(process.env.MAP_PLAYWRIGHT_MODULE || 'playwright');

const gateway = process.env.MERCHANT_BEHAVIOR_GATEWAY || 'http://127.0.0.1:8197';
const shopfront = process.env.MERCHANT_BEHAVIOR_SHOPFRONT || 'http://127.0.0.1:5198/store';
const erp = process.env.MERCHANT_BEHAVIOR_ERP || 'http://127.0.0.1:5197';
const shopOrigin = new URL(shopfront).origin;
const orderDb = process.env.MERCHANT_BEHAVIOR_ORDER_DB;
const output = '/tmp/map-merchant-behavior-acceptance';
const password = 'Str0ng!Passw0rd';
const shopA = 'behavior-shop-a';
const shopB = 'behavior-shop-b';
const productA = 'test-behavior-a-product-1';
const evidence = { checks: [], snapshots: [], boundary: 'Disposable A/B Catalog fixtures and isolated service mesh only; browser events never create or change money.' };

if (!orderDb || !/^\/tmp\/map-merchant-behavior-acceptance-[^/]+\/order\.db$/.test(orderDb)) {
  throw new Error('MERCHANT_BEHAVIOR_ORDER_DB must be this harness order.db');
}
fs.mkdirSync(output, { recursive: true });
const check = (name, passed) => { evidence.checks.push({ name, passed: Boolean(passed) }); assert(passed, name); };
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
const trackPath = '/v1/shop/track';
const consentPath = '/v1/shop/analytics-consent';
const count = (funnel, key) => {
  const stage = funnel.stages.find(item => item.key === key);
  assert(stage, `missing ${key} stage`);
  return stage.count;
};
const money = funnel => JSON.stringify(funnel.money);
const eventRow = key => JSON.parse(execFileSync(
  '/tmp/map-shop-delivery-20260910-venv/bin/python',
  ['-c', 'import json,sqlite3,sys; c=sqlite3.connect("file:"+sys.argv[1]+"?mode=ro",uri=True); r=c.execute("SELECT event,seller_tenant_id,source_version,event_version,consent FROM analytics_events WHERE idempotency_key=?",(sys.argv[2],)).fetchone(); print(json.dumps(r)); c.close()', orderDb, key],
  { encoding: 'utf8' },
).trim());

async function login(api, merchant) {
  const response = await api.post('/v1/auth/login', { data: { email: `behavior-${merchant}@example.com`, password } });
  assert.equal(response.status(), 200, await response.text());
  return response.json();
}
async function funnel(api, token) {
  const response = await api.get('/v1/erp/analytics/merchant-funnel?days=7', { headers: { Authorization: `Bearer ${token}` } });
  assert.equal(response.status(), 200, await response.text());
  return response.json();
}
async function choose(page, consent) {
  const dialog = page.getByRole('dialog', { name: '分析偏好' });
  if (!await dialog.isVisible()) await page.getByRole('button', { name: '分析偏好', exact: true }).click();
  const response = page.waitForResponse(r => new URL(r.url()).pathname === consentPath && r.request().method() === 'POST');
  await dialog.getByRole('button', { name: consent === 'granted' ? '同意分析' : '拒绝分析', exact: true }).click();
  const result = await response;
  assert.equal(result.status(), 200);
  return result.json();
}
const behaviorBody = (event, key, productId = productA, meta = {}) => ({
  event, consent: 'granted', session_id: 'merchant-behavior-real-session',
  path: `/store/product/${productId}?shop=${shopA}`, context: {}, meta,
  product_id: productId, idempotency_key: key,
});

(async () => {
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  const api = await request.newContext({ baseURL: gateway });
  const contexts = [];
  try {
    const a = await login(api, 'a');
    const b = await login(api, 'b');
    const beforeA = await funnel(api, a.access_token);
    const beforeB = await funnel(api, b.access_token);
    const moneyBefore = money(beforeA);
    check('two merchants have distinct authenticated ERP tenant authority', beforeA.tenant_id !== beforeB.tenant_id);

    const noConsent = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
    contexts.push(noConsent);
    const noConsentPage = await noConsent.newPage();
    const unconsentedTracks = [];
    noConsent.on('request', request => { if (new URL(request.url()).pathname === trackPath) unconsentedTracks.push(request); });
    await noConsentPage.goto(`${shopfront}/product/${productA}?shop=${shopA}`);
    await noConsentPage.getByRole('heading', { name: 'TEST behavior A product 1', exact: true }).waitFor();
    await pause(500);
    check('unconsented product detail is usable but sends no merchant event', unconsentedTracks.length === 0 && count(await funnel(api, a.access_token), 'product_view') === count(beforeA, 'product_view'));

    const buyer = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
    contexts.push(buyer);
    await buyer.addInitScript(() => localStorage.setItem('mapshop_lang', 'zh-CN'));
    const buyerPage = await buyer.newPage();
    await buyerPage.goto(`${shopfront}/shop/${shopA}`);
    await buyerPage.getByText('TEST behavior A product 1', { exact: true }).waitFor();
    check('shopping remains available before analytics choice', await buyerPage.getByText('TEST behavior A product 1', { exact: true }).count() === 1);
    const granted = await choose(buyerPage, 'granted');
    check('buyer explicitly grants the current analytics policy', granted.consent === 'granted' && granted.policy_version === 'shop-analytics-v1');
    const productView = buyerPage.waitForResponse(r => new URL(r.url()).pathname === trackPath && r.request().method() === 'POST' && r.request().postDataJSON().event === 'product_view');
    await buyerPage.goto(`${shopfront}/product/${productA}?shop=${shopA}`);
    await buyerPage.getByRole('heading', { name: 'TEST behavior A product 1', exact: true }).waitFor();
    const viewResponse = await productView;
    check('real product detail emits product_view with Catalog product only', viewResponse.status() === 204 && (() => {
      const body = viewResponse.request().postDataJSON();
      return body.event === 'product_view' && body.product_id === productA && !('shop' in body) && !('merchant' in body);
    })());
    const add = buyerPage.waitForResponse(r => new URL(r.url()).pathname === trackPath && r.request().method() === 'POST'
      && r.request().postDataJSON().event === 'add_to_cart');
    const addButton = buyerPage.getByRole('button', { name: /^(加入购物车|Add to cart)$/ });
    await addButton.waitFor({ state: 'visible' });
    check('real add-to-cart control is enabled', await addButton.isEnabled());
    await addButton.click();
    const addResponse = await add;
    check('real enabled add-to-cart emits add_to_cart', addResponse.status() === 204 && addResponse.request().postDataJSON().product_id === productA);
    const cartDrawer = buyerPage.locator('[role="dialog"][aria-labelledby="cart-drawer-title"]');
    await cartDrawer.getByRole('button', { name: /^(关闭|Close)$/ }).first().click();
    await cartDrawer.waitFor({ state: 'hidden' });

    const afterUIA = await funnel(api, a.access_token);
    const afterUIB = await funnel(api, b.access_token);
    evidence.snapshots.push({ beforeA, beforeB, afterUIA, afterUIB });
    check('A receives its real view and cart behavior', count(afterUIA, 'product_view') === count(beforeA, 'product_view') + 1 && count(afterUIA, 'add_to_cart') === count(beforeA, 'add_to_cart') + 1);
    check('merchant stages expose only catalog-verified event facts', ['product_view', 'add_to_cart'].every(key => {
      const stage = afterUIA.stages.find(item => item.key === key);
      return stage?.status === 'available' && stage.fact_source === 'analytics_events.catalog_verified' && stage.metric === 'events';
    }));
    check('B cannot see A browser behavior', count(afterUIB, 'product_view') === count(beforeB, 'product_view') && count(afterUIB, 'add_to_cart') === count(beforeB, 'add_to_cart'));
    check('buyer browser events do not change paid or refund money', money(afterUIA) === moneyBefore);

    const forgedKey = `merchant-behavior-forged-${Date.now()}`;
    const forged = await buyer.request.post(`${shopOrigin}${trackPath}`, { data: behaviorBody('product_view', forgedKey, productA, { seller_tenant_id: beforeB.tenant_id, merchant_tenant_id: beforeB.tenant_id }) });
    check('client seller hints cannot reroute a Catalog A product', forged.status() === 204 && eventRow(forgedKey)?.[1] === beforeA.tenant_id && eventRow(forgedKey)?.[2] === 'shopfront:merchant-consent-v2' && eventRow(forgedKey)?.[3] === 2 && eventRow(forgedKey)?.[4] === 'granted');
    const afterForgedA = await funnel(api, a.access_token);
    const afterForgedB = await funnel(api, b.access_token);
    check('forged seller hint increments A only', count(afterForgedA, 'product_view') === count(afterUIA, 'product_view') + 1 && count(afterForgedB, 'product_view') === count(afterUIB, 'product_view'));

    const idempotencyKey = `merchant-behavior-repeat-${Date.now()}`;
    const first = await buyer.request.post(`${shopOrigin}${trackPath}`, { data: behaviorBody('add_to_cart', idempotencyKey) });
    const once = await funnel(api, a.access_token);
    const repeated = await buyer.request.post(`${shopOrigin}${trackPath}`, { data: behaviorBody('add_to_cart', idempotencyKey) });
    const twice = await funnel(api, a.access_token);
    const conflict = await buyer.request.post(`${shopOrigin}${trackPath}`, { data: behaviorBody('product_view', idempotencyKey) });
    check('same idempotency key is exactly-once and changed payload conflicts', first.status() === 204 && repeated.status() === 204 && count(twice, 'add_to_cart') === count(once, 'add_to_cart') && conflict.status() === 409);

    for (const [kind, id] of [['inactive', 'test-behavior-a-inactive'], ['unknown', 'test-behavior-not-found'], ['non-operating shop', 'test-behavior-draft-product-1']]) {
      const prior = await funnel(api, a.access_token);
      const key = `merchant-behavior-${kind}-${Date.now()}`;
      const ignored = await buyer.request.post(`${shopOrigin}${trackPath}`, { data: behaviorBody('product_view', key, id) });
      const after = await funnel(api, a.access_token);
      check(`${kind} product has no merchant attribution or event row`, ignored.status() === 204 && eventRow(key) === null && count(after, 'product_view') === count(prior, 'product_view'));
    }
    const missingProductKey = `merchant-behavior-missing-product-${Date.now()}`;
    const missingProductBody = behaviorBody('product_view', missingProductKey);
    delete missingProductBody.product_id;
    const missingProduct = await buyer.request.post(`${shopOrigin}${trackPath}`, { data: missingProductBody });
    check('missing product identity is an untracked no-op', missingProduct.status() === 204 && eventRow(missingProductKey) === null);
    const nullProductKey = `merchant-behavior-null-product-${Date.now()}`;
    const nullProduct = await buyer.request.post(`${shopOrigin}${trackPath}`, { data: behaviorBody('product_view', nullProductKey, null) });
    check('null product identity is rejected without an event row', nullProduct.status() === 422 && eventRow(nullProductKey) === null);

    const consentCookie = (await buyer.cookies(shopfront)).find(cookie => cookie.name === 'shop_analytics_consent');
    assert(consentCookie?.httpOnly, 'missing HttpOnly consent cookie');
    await choose(buyerPage, 'denied');
    const revokedBefore = await funnel(api, a.access_token);
    const replay = await request.newContext({ baseURL: shopfront, extraHTTPHeaders: { Cookie: `${consentCookie.name}=${consentCookie.value}` } });
    try {
      const oldToken = await replay.post(trackPath, { data: behaviorBody('product_view', `merchant-behavior-revoked-${Date.now()}`) });
      const revokedAfter = await funnel(api, a.access_token);
      check('withdrawal rejects old token as a no-op with no merchant increment', oldToken.status() === 204 && count(revokedAfter, 'product_view') === count(revokedBefore, 'product_view'));
    } finally { await replay.dispose(); }

    const erpContext = await browser.newContext({ viewport: { width: 1440, height: 1100 } });
    contexts.push(erpContext);
    const erpPage = await erpContext.newPage();
    await erpPage.goto(`${erp}/login`);
    await erpPage.locator('input').nth(0).fill('behavior-a@example.com');
    await erpPage.locator('input').nth(1).fill(password);
    await erpPage.getByRole('button', { name: '登录', exact: true }).last().click();
    await erpPage.waitForURL(url => !url.pathname.endsWith('/login'));
    const finalFunnel = erpPage.waitForResponse(r => new URL(r.url()).pathname === '/v1/erp/analytics/merchant-funnel' && new URL(r.url()).searchParams.get('days') === '7');
    await erpPage.goto(`${erp}/stats?tab=overview`);
    const finalResponse = await finalFunnel;
    assert.equal(finalResponse.status(), 200);
    const displayed = await finalResponse.json();
    const panel = erpPage.getByRole('region', { name: '商家经营漏斗', exact: true });
    await panel.waitFor();
    const panelText = await panel.innerText();
    check('merchant desktop ERP UI displays the authenticated A count', displayed.tenant_id === beforeA.tenant_id && panelText.includes(String(count(displayed, 'product_view'))) && panelText.includes(String(count(displayed, 'add_to_cart'))));
    await erpPage.screenshot({ path: `${output}/merchant-a-behavior.png`, fullPage: true });
  } catch (error) {
    evidence.fatal = String(error.stack || error);
    process.exitCode = 1;
  } finally {
    for (const context of contexts) await context.close();
    await api.dispose();
    await browser.close();
    fs.writeFileSync(`${output}/evidence.json`, JSON.stringify(evidence, null, 2));
    console.log(JSON.stringify(evidence, null, 2));
  }
})().catch(error => { console.error(error.stack || error); process.exitCode = 1; });
