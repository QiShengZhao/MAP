import assert from 'node:assert/strict';
import test from 'node:test';
import { createTestViteServer } from '../../../../test/vite-test-server.mjs';

const vite = await createTestViteServer({ root: process.cwd(), appType: 'custom' });
const { sanitizeAnalyticsPath, sanitizeAnalyticsReferrer, sendLegacyShopEvent, consentForAnalyticsEvent, shouldSendV1Signal } = await vite.ssrLoadModule('/src/lib/analytics.ts');
const { analyticsConsentStore } = await vite.ssrLoadModule('/src/state/analytics-consent.ts');
test.after(async () => { await vite.close(); });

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
