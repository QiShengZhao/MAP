/* Real browser checkout intent plus isolated Order proof verification.
 * The proof fixture is service-layer evidence only: it never represents an
 * external payment-provider session, redirect, callback, or paid order.
 */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { execFileSync } = require('node:child_process');
const { chromium, request } = require(process.env.MAP_PLAYWRIGHT_MODULE || 'playwright');

const gateway = process.env.MERCHANT_CHECKOUT_GATEWAY || 'http://127.0.0.1:8197';
const shopfront = process.env.MERCHANT_CHECKOUT_SHOPFRONT || 'http://127.0.0.1:5198/store';
const erp = process.env.MERCHANT_CHECKOUT_ERP || 'http://127.0.0.1:5197';
const fixtureRoot = process.env.MERCHANT_CHECKOUT_FIXTURE_ROOT;
const orderDb = process.env.MERCHANT_CHECKOUT_ORDER_DB;
const output = '/tmp/map-merchant-checkout-acceptance';
const password = 'Str0ng!Passw0rd';
const shopA = 'checkout-shop-a';
const shopB = 'checkout-shop-b';
const productA = 'test-checkout-a-product-1';
const productB = 'test-checkout-b-product-1';
const publicOrigin = new URL(shopfront).origin;
const trackUrl = new URL('/v1/shop/track', publicOrigin).toString();
const evidence = {
  checks: [],
  snapshots: [],
  boundary: [
    'Browser evidence covers consent-gated checkout intent through the public Vite and Platform gateway.',
    'Order proof rows are isolated service-layer fixtures with inert sandbox.invalid URLs.',
    'No external provider checkout, payment callback, or paid status is claimed without an explicitly authorized sandbox provider.',
  ],
};

if (!fixtureRoot || !/^\/tmp\/map-merchant-checkout-acceptance-[^/]+$/.test(fixtureRoot)) {
  throw new Error('MERCHANT_CHECKOUT_FIXTURE_ROOT must be this harness directory');
}
if (!orderDb || !/^\/tmp\/map-merchant-checkout-acceptance-[^/]+\/order\.db$/.test(orderDb)) {
  throw new Error('MERCHANT_CHECKOUT_ORDER_DB must be this harness order.db');
}
const proofs = JSON.parse(fs.readFileSync(`${fixtureRoot}/checkout-proofs.json`, 'utf8'));
fs.mkdirSync(output, { recursive: true });
const check = (name, passed) => { evidence.checks.push({ name, passed: Boolean(passed) }); assert(passed, name); };
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
const stage = (funnel, key) => {
  const found = funnel.stages.find(row => row.key === key);
  assert(found, `missing funnel stage ${key}`);
  return found;
};
const rowForKey = key => JSON.parse(execFileSync(
  '/tmp/map-shop-delivery-20260910-venv/bin/python',
  ['-c', 'import json,sqlite3,sys; c=sqlite3.connect("file:"+sys.argv[1]+"?mode=ro",uri=True); r=c.execute("SELECT event,seller_tenant_id,source_version,event_version,consent,meta FROM analytics_events WHERE idempotency_key=?",(sys.argv[2],)).fetchone(); out=None if r is None else {"event":r[0],"seller":r[1],"version":r[2],"event_version":r[3],"consent":r[4],"contains_redirect_token":"analytics_redirect_token" in (r[5] or {})}; print(json.dumps(out)); c.close()', orderDb, key],
  { encoding: 'utf8' },
).trim());
const eventBody = request => {
  try { return request.postDataJSON(); } catch { return {}; }
};
const isTrack = (response, event) => new URL(response.url()).pathname === '/v1/shop/track'
  && response.request().method() === 'POST' && eventBody(response.request()).event === event;

async function login(api, merchant) {
  const response = await api.post('/v1/auth/login', { data: { email: `checkout-${merchant}@example.com`, password } });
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
  const response = page.waitForResponse(r => new URL(r.url()).pathname === '/v1/shop/analytics-consent' && r.request().method() === 'POST');
  await dialog.getByRole('button', { name: consent === 'granted' ? '同意分析' : '拒绝分析', exact: true }).click();
  const result = await response;
  assert.equal(result.status(), 200);
  return result.json();
}
async function openActualCheckoutGroup(page) {
  const checkout = page.locator('[aria-labelledby="cart-drawer-title"]').getByRole('button', { name: '结算这一组', exact: true });
  await checkout.waitFor({ state: 'visible' });
  const arrived = page.waitForURL(/\/store\/checkout\?group=.+/);
  await checkout.click();
  await arrived;
  assert(new URL(page.url()).searchParams.get('group'), 'cart did not select an actual checkout group');
}
const beginBody = (key, ids) => ({
  event: 'begin_checkout', product_ids: ids, idempotency_key: key,
  consent: 'granted', session_id: 'merchant-checkout-acceptance', path: '/store/checkout',
  context: {}, meta: { seller: 'forged seller must not be trusted' },
});
const redirectBody = proof => ({
  event: 'payment_redirect', order_id: proof.order_id,
  analytics_redirect_token: proof.analytics_redirect_token,
  idempotency_key: proof.analytics_redirect_idempotency_key,
  consent: 'granted', session_id: 'merchant-checkout-acceptance', path: '/store/checkout',
  context: {}, meta: {},
});

(async () => {
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  const api = await request.newContext({ baseURL: gateway });
  const contexts = [];
  try {
    const merchantA = await login(api, 'a');
    const merchantB = await login(api, 'b');
    const beforeA = await funnel(api, merchantA.access_token);
    const beforeB = await funnel(api, merchantB.access_token);
    const moneyBefore = JSON.stringify(beforeA.money);
    check('A and B use distinct authenticated merchant scopes', beforeA.tenant_id !== beforeB.tenant_id);

    const anonymous = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
    contexts.push(anonymous);
    const anonymousPage = await anonymous.newPage();
    const anonymousTracks = [];
    anonymous.on('request', item => { if (new URL(item.url()).pathname === '/v1/shop/track') anonymousTracks.push(item); });
    await anonymousPage.goto(`${shopfront}/product/${productA}?shop=${shopA}`);
    await anonymousPage.getByRole('heading', { name: 'TEST checkout A product 1', exact: true }).waitFor();
    await anonymousPage.getByRole('button', { name: /^(加入购物车|Add to cart)$/ }).click();
    await openActualCheckoutGroup(anonymousPage);
    await anonymousPage.getByRole('heading').first().waitFor();
    await pause(700);
    check('unconsented buyer can review checkout but sends no begin_checkout', !anonymousTracks.some(item => eventBody(item).event === 'begin_checkout') && stage(await funnel(api, merchantA.access_token), 'begin_checkout').count === stage(beforeA, 'begin_checkout').count);

    const buyer = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
    contexts.push(buyer);
    await buyer.addInitScript(() => localStorage.setItem('mapshop_lang', 'zh-CN'));
    const page = await buyer.newPage();
    await page.goto(`${shopfront}/product/${productA}?shop=${shopA}`);
    await page.getByRole('heading', { name: 'TEST checkout A product 1', exact: true }).waitFor();
    await choose(page, 'granted');
    await page.getByRole('button', { name: /^(加入购物车|Add to cart)$/ }).click();
    const browserBegin = page.waitForResponse(response => isTrack(response, 'begin_checkout'));
    await openActualCheckoutGroup(page);
    const beginResponse = await browserBegin;
    const browserBeginBody = eventBody(beginResponse.request());
    check('real reviewed selected group emits one consented begin_checkout through public origin', beginResponse.status() === 204
      && Array.isArray(browserBeginBody.product_ids) && browserBeginBody.product_ids.length === 1
      && browserBeginBody.product_ids[0] === productA && !('shop' in browserBeginBody) && !('seller' in browserBeginBody));

    const afterBrowserA = await funnel(api, merchantA.access_token);
    const afterBrowserB = await funnel(api, merchantB.access_token);
    evidence.snapshots.push({ beforeA, beforeB, afterBrowserA, afterBrowserB });
    check('browser begin_checkout is merchant A only and marked catalog-verified', stage(afterBrowserA, 'begin_checkout').count === stage(beforeA, 'begin_checkout').count + 1
      && stage(afterBrowserB, 'begin_checkout').count === stage(beforeB, 'begin_checkout').count
      && stage(afterBrowserA, 'begin_checkout').status === 'available'
      && stage(afterBrowserA, 'begin_checkout').fact_source === 'analytics_events.catalog_verified_checkout');
    check('checkout intent cannot alter GMV or refunds', JSON.stringify(afterBrowserA.money) === moneyBefore);

    const mixedKey = `merchant-checkout-mixed-${Date.now()}`;
    const mixed = await buyer.request.post(trackUrl, { data: beginBody(mixedKey, [productA, productB]) });
    const afterMixed = await funnel(api, merchantA.access_token);
    check('mixed merchant checkout is a no-op with no row', mixed.status() === 204 && rowForKey(mixedKey) === null && stage(afterMixed, 'begin_checkout').count === stage(afterBrowserA, 'begin_checkout').count);
    const emptyKey = `merchant-checkout-empty-${Date.now()}`;
    const empty = await buyer.request.post(trackUrl, { data: beginBody(emptyKey, []) });
    check('empty checkout is a no-op with no row', empty.status() === 204 && rowForKey(emptyKey) === null);

    const repeatKey = `merchant-checkout-repeat-${Date.now()}`;
    const firstBegin = await buyer.request.post(trackUrl, { data: beginBody(repeatKey, [productA]) });
    const once = await funnel(api, merchantA.access_token);
    const replayBegin = await buyer.request.post(trackUrl, { data: beginBody(repeatKey, [productA]) });
    const twice = await funnel(api, merchantA.access_token);
    const conflictBegin = await buyer.request.post(trackUrl, { data: beginBody(repeatKey, [productA, 'test-checkout-a-product-2']) });
    check('begin_checkout replay is exact-once and changed same-merchant product set conflicts', firstBegin.status() === 204 && replayBegin.status() === 204
      && stage(twice, 'begin_checkout').count === stage(once, 'begin_checkout').count && conflictBegin.status() === 409);

    const beforeExpired = await funnel(api, merchantA.access_token);
    assert.equal(rowForKey(proofs.expired.analytics_redirect_idempotency_key), null);
    const expiredRedirect = await buyer.request.post(trackUrl, { data: redirectBody(proofs.expired) });
    const afterExpired = await funnel(api, merchantA.access_token);
    check('expired redirect proof is no-op and creates no row', expiredRedirect.status() === 204
      && rowForKey(proofs.expired.analytics_redirect_idempotency_key) === null
      && stage(afterExpired, 'payment_redirect').count === stage(beforeExpired, 'payment_redirect').count);

    const acceptedRedirect = await buyer.request.post(trackUrl, { data: redirectBody(proofs.a) });
    const replayRedirect = await buyer.request.post(trackUrl, { data: redirectBody(proofs.a) });
    const afterRedirectA = await funnel(api, merchantA.access_token);
    check('current proof is accepted once for its Order merchant', acceptedRedirect.status() === 204 && replayRedirect.status() === 204
      && stage(afterRedirectA, 'payment_redirect').count === stage(afterBrowserA, 'payment_redirect').count + 1
      && stage(afterRedirectA, 'payment_redirect').fact_source === 'analytics_events.order_redirect_proof');
    const redirectRow = rowForKey(proofs.a.analytics_redirect_idempotency_key);
    check('redirect proof is not persisted in analytics metadata', redirectRow?.event === 'payment_redirect'
      && redirectRow.seller === afterRedirectA.tenant_id && redirectRow.version === 'shopfront:merchant-consent-v2'
      && redirectRow.event_version === 2 && redirectRow.consent === 'granted' && !redirectRow.contains_redirect_token);

    const invalidCases = [
      ['forged', { ...redirectBody(proofs.a), analytics_redirect_token: `${proofs.a.analytics_redirect_token.slice(0, -1)}x`, idempotency_key: `merchant-checkout-forged-${Date.now()}` }],
      ['wrong-order', { ...redirectBody(proofs.a), order_id: proofs.b.order_id, idempotency_key: `merchant-checkout-wrong-order-${Date.now()}` }],
      ['missing-proof', { event: 'payment_redirect', order_id: proofs.a.order_id, idempotency_key: `merchant-checkout-missing-proof-${Date.now()}`, consent: 'granted', session_id: 'merchant-checkout-acceptance', path: '/store/checkout', context: {}, meta: {} }],
    ];
    for (const [kind, body] of invalidCases) {
      const prior = await funnel(api, merchantA.access_token);
      const response = await buyer.request.post(trackUrl, { data: body });
      const after = await funnel(api, merchantA.access_token);
      check(`${kind} redirect proof is no-op and creates no row`, response.status() === 204 && rowForKey(body.idempotency_key) === null
        && stage(after, 'payment_redirect').count === stage(prior, 'payment_redirect').count);
    }
    await choose(page, 'denied');
    const deniedProofBefore = await funnel(api, merchantB.access_token);
    const deniedProof = await buyer.request.post(trackUrl, { data: redirectBody(proofs.b) });
    const deniedProofAfter = await funnel(api, merchantB.access_token);
    check('withdrawn consent blocks an otherwise valid redirect proof', deniedProof.status() === 204
      && rowForKey(proofs.b.analytics_redirect_idempotency_key) === null
      && stage(deniedProofAfter, 'payment_redirect').count === stage(deniedProofBefore, 'payment_redirect').count);

    // This panel confirms Order's merchant aggregation, not a payment result.
    const erpContext = await browser.newContext({ viewport: { width: 1440, height: 1100 } });
    contexts.push(erpContext);
    const erpPage = await erpContext.newPage();
    await erpPage.goto(`${erp}/login`);
    await erpPage.locator('input').nth(0).fill('checkout-a@example.com');
    await erpPage.locator('input').nth(1).fill(password);
    await erpPage.getByRole('button', { name: '登录', exact: true }).last().click();
    await erpPage.waitForURL(url => !url.pathname.endsWith('/login'));
    const uiFunnel = erpPage.waitForResponse(response => new URL(response.url()).pathname === '/v1/erp/analytics/merchant-funnel');
    await erpPage.goto(`${erp}/stats?tab=overview`);
    const displayed = await (await uiFunnel).json();
    const panel = erpPage.getByRole('region', { name: '商家经营漏斗', exact: true });
    await panel.waitFor();
    const panelText = await panel.innerText();
    check('desktop ERP exposes authenticated A checkout stages, not payment completion', displayed.tenant_id === afterRedirectA.tenant_id
      && panelText.includes(String(stage(displayed, 'begin_checkout').count))
      && panelText.includes(String(stage(displayed, 'payment_redirect').count))
      && JSON.stringify(displayed.money) === moneyBefore);
    await erpPage.screenshot({ path: `${output}/merchant-a-checkout-stages.png`, fullPage: true });

    evidence.externalProvider = {
      actualCheckoutProvider: 'not exercised',
      reason: 'No explicitly authorized sandbox payment provider was supplied to this isolated harness.',
    };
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
