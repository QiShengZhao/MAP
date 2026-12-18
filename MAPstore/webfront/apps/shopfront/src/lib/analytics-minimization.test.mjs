import assert from 'node:assert/strict';
import test from 'node:test';
import { createTestViteServer } from '../../../../test/vite-test-server.mjs';

const vite = await createTestViteServer({ root: process.cwd(), appType: 'custom' });
const { sanitizeAnalyticsPath, sanitizeAnalyticsReferrer, sendLegacyShopEvent, consentForAnalyticsEvent, shouldSendV1Signal, trackShopEvent, sendShopfrontSignal, analyticsSessionId } = await vite.ssrLoadModule('/src/lib/analytics.ts');
const { analyticsConsentStore } = await vite.ssrLoadModule('/src/state/analytics-consent.ts');
test.after(async () => { await vite.close(); });

test('store signals need current consent and never send search text, even with consent', async () => {
  const saved = { window: globalThis.window, localStorage: globalThis.localStorage, fetch: globalThis.fetch };
  const sent = [];
  let consent = 'unknown';
  try {
    globalThis.window = { location: { pathname: '/store/search', href: 'https://shop.example/store/search?q=secret' } };
    globalThis.localStorage = { getItem: () => 'test-session', removeItem() {} };
    globalThis.fetch = async (_url, options = {}) => {
      if (options.method) sent.push(JSON.parse(options.body));
      return { ok: true, json: async () => ({ consent, policy_version: 'shop-analytics-v1' }) };
    };
    await analyticsConsentStore.refresh();
    assert.equal(analyticsSessionId(), '');
    trackShopEvent('search');
    assert.equal(sent.length, 0);
    consent = 'granted';
    await analyticsConsentStore.refresh();
    trackShopEvent('search', { results_count: 0, query: 'secret' });
    trackShopEvent('search_click', { product_id: 'p', query: 'secret' });
    trackShopEvent('page_view', { placement: 'cart_drawer' });
    sendShopfrontSignal('product_view', { product_id: 'p', context: { placement: 'other' } });
    assert.equal(sent.length, 4);
    assert.deepEqual(sent[0].meta, { results_count: 0 });
    assert.equal(sent[1].product_id, 'p');
    assert.equal(sent[2].meta.placement, 'cart_drawer');
    for (const body of sent) {
      assert.equal(body.context.placement, 'platform');
      assert.equal(body.consent, 'granted');
      assert.ok(body.idempotency_key);
      assert.doesNotMatch(JSON.stringify(body), /secret/);
    }
    consent = 'denied';
    await analyticsConsentStore.refresh();
    trackShopEvent('search');
    assert.equal(sent.length, 4);
  } finally { Object.assign(globalThis, saved); }
});

test('paths omit search parameters and fragments', () => {
  assert.equal(sanitizeAnalyticsPath('https://shop.example/search?q=private&token=secret#address'), '/search');
  assert.equal(sanitizeAnalyticsPath('/checkout?email=private@example.com'), '/checkout');
});
test('referrers omit credentials, query and hash', () => {
  assert.equal(sanitizeAnalyticsReferrer('https://user:secret@example.com/article?q=private#token'), 'https://example.com/article');
  assert.equal(sanitizeAnalyticsReferrer('javascript:alert(1)'), '');
  assert.equal(sanitizeAnalyticsReferrer('not a URL'), '');
});
test('legacy sender sanitizes the actual outbound envelope, including cached attribution', async () => {
  const originalWindow = globalThis.window;
  const originalStorage = globalThis.localStorage;
  const originalFetch = globalThis.fetch;
  let sent;
  try {
    globalThis.window = { location: { href: 'https://shop.example/search?q=private#secret' } };
    globalThis.localStorage = { getItem: () => 'test-session' };
    globalThis.fetch = (_url, options = {}) => {
      if (!options.method) return Promise.resolve({ ok: true, json: async () => ({ consent: 'granted', policy_version: 'shop-analytics-v1' }) });
      sent = JSON.parse(options.body); return Promise.resolve({ ok: true });
    };
    await analyticsConsentStore.refresh();
    sendLegacyShopEvent('product_view', { product_id: 'product-a', query: 'private', email: 'private@example.com' }, {
      path: '/search?q=private', referrer: 'https://origin.example/read?token=secret#private',
      event: 'paid', meta: { query: 'injected' },
    });
    assert.equal(sent.event, 'product_view');
    assert.equal(sent.path, '/search');
    assert.equal(sent.referrer, 'https://origin.example/read');
    assert.deepEqual(sent.meta, { product_id: 'product-a' });
    assert.equal(JSON.stringify(sent).includes('private'), false);
    assert.equal(JSON.stringify(sent).includes('secret'), false);
  } finally {
    if (originalWindow === undefined) delete globalThis.window; else globalThis.window = originalWindow;
    if (originalStorage === undefined) delete globalThis.localStorage; else globalThis.localStorage = originalStorage;
    globalThis.fetch = originalFetch;
  }
});
test('minimization does not grant or bypass analytics consent', async () => {
  const originalFetch = globalThis.fetch;
  globalThis.fetch = () => Promise.reject(new Error('offline'));
  await analyticsConsentStore.refresh();
  assert.equal(consentForAnalyticsEvent('search'), 'unknown');
  assert.equal(shouldSendV1Signal('search', 'unknown'), false);
  assert.equal(shouldSendV1Signal('search', 'denied'), false);
  globalThis.fetch = originalFetch;
});
