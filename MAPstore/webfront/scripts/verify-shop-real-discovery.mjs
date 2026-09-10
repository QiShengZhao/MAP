import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { mkdir, writeFile } from 'node:fs/promises';

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.MAP_PLAYWRIGHT_MODULE || 'playwright');
const base = process.env.SHOP_UI_BASE || 'http://127.0.0.1:5188/store/';
assert(['127.0.0.1', 'localhost'].includes(new URL(base).hostname), 'Run against a local frontend');
const output = process.env.SHOP_UI_EVIDENCE || '/tmp/map-shop-real-discovery';
await mkdir(output, { recursive: true });
const browser = await chromium.launch({ headless: true, channel: 'chrome' });
const page = await browser.newPage();
await page.addInitScript(() => {
  const language = new URL(location.href).searchParams.get('lang');
  if (language) localStorage.setItem('mapshop_lang', language);
});
const errors = [], responses = [];
const diagnostics = [];
page.on('console', message => { if (message.type() === 'error') diagnostics.push(message.text()); });
page.on('requestfailed', request => diagnostics.push(`${request.url()}: ${request.failure()?.errorText}`));
page.on('pageerror', error => errors.push(error.message));
page.on('response', response => {
  if (new URL(response.url()).pathname.startsWith('/v1/shop/') || response.status() >= 400) {
    responses.push({ url: response.url(), status: response.status() });
  }
});
// Read-only acceptance: do not create analytics events, sessions or business records.
// GET responses are never intercepted or replaced with fixtures.
await page.route('**/v1/**', route => ['GET', 'HEAD', 'OPTIONS'].includes(route.request().method())
  ? route.continue() : route.abort('blockedbyclient'));
try {
  for (const [name, width, height, language] of [
    ['desktop', 1440, 1000, 'zh-CN'],
    ['mobile', 390, 844, 'zh-CN'],
    ['rtl', 390, 844, 'ar'],
  ]) {
    await page.setViewportSize({ width, height });
    await page.goto(`${base}?lang=${language}`, { waitUntil: 'networkidle', timeout: 60000 });
    await page.locator('#marketplace-title').waitFor();
    await page.waitForFunction(expected => document.documentElement.lang === expected, language);
    assert.equal(await page.locator('html').getAttribute('dir'), language === 'ar' ? 'rtl' : 'ltr');
    const artwork = await page.locator('.marketplace-intro-art').evaluate(img => ({ loaded: img.complete && img.naturalWidth > 0, src: img.currentSrc }));
    assert(artwork.loaded, `${name}: generated asset failed to load`);
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth), `${name}: horizontal overflow`);
    assert.equal(await page.locator('.marketplace-discovery-links a').count(), 3);
    await page.screenshot({ path: `${output}/${name}.png`, fullPage: true });
  }
  assert.deepEqual(errors, []);
  assert(responses.some(r => r.url.includes('/marketplace/products') && r.status === 200), 'No successful real marketplace catalog response');
  await writeFile(`${output}/results.json`, JSON.stringify({ mode: 'real GET APIs, mutations blocked, no fixtures', responses, errors, passed: true }, null, 2));
  console.log(`PASS: generated asset, real catalog API, desktop/mobile/RTL overflow and runtime checks. Evidence: ${output}`);
} finally {
  await page.screenshot({ path: `${output}/last-state.png`, fullPage: true });
  await writeFile(`${output}/last-state.txt`, `${page.url()}\n${await page.locator('body').innerText()}`);
  await writeFile(`${output}/network.json`, JSON.stringify({ responses, errors, diagnostics }, null, 2));
  await browser.close();
}
