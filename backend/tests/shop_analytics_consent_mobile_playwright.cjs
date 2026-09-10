/* Real loopback services only; no response mocks or production operations. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { chromium } = require(process.env.MAP_PLAYWRIGHT_MODULE || 'playwright');
const base = 'http://127.0.0.1:5198/store/shop/policy-shop-a';
const output = '/tmp/map-shop-analytics-consent-mobile';
const evidence = { viewport: { width: 390, height: 844 }, checks: [] };
const check = (name, passed) => { evidence.checks.push({ name, passed: !!passed }); assert(passed, name); };
const consentResponse = (method) => response => new URL(response.url()).pathname === '/v1/shop/analytics-consent' && response.request().method() === method;
(async () => {
  fs.mkdirSync(output, { recursive: true });
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  try {
    const context = await browser.newContext({ viewport: evidence.viewport, isMobile: true, hasTouch: true });
    await context.addInitScript(() => localStorage.setItem('mapshop_lang', 'zh-CN'));
    const page = await context.newPage();
    const initial = page.waitForResponse(consentResponse('GET'));
    await page.goto(base);
    check('mobile visitor starts unknown', (await (await initial).json()).consent === 'unknown');
    await page.getByText('TEST grid fixture 1', { exact: true }).first().waitFor();
    const dialog = page.getByRole('dialog', { name: '分析偏好' });
    const allow = dialog.getByRole('button', { name: '同意分析', exact: true });
    const deny = dialog.getByRole('button', { name: '拒绝分析', exact: true });
    await allow.waitFor();
    const allowBox = await allow.boundingBox();
    const denyBox = await deny.boundingBox();
    check('both choices visible within mobile viewport', [allowBox, denyBox].every(b => b && b.x >= 0 && b.y >= 0 && b.x + b.width <= 390 && b.y + b.height <= 844));
    check('no mobile horizontal overflow', await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
    await page.screenshot({ path: `${output}/mobile-choice.png`, fullPage: true });
    const granting = page.waitForResponse(consentResponse('POST'));
    await allow.click();
    check('mobile grant persisted by real server', (await (await granting).json()).consent === 'granted');
    const restored = page.waitForResponse(consentResponse('GET'));
    await page.reload();
    check('mobile reload reads granted server receipt', (await (await restored).json()).consent === 'granted');
    await page.getByRole('button', { name: '分析偏好', exact: true }).click();
    const withdrawing = page.waitForResponse(consentResponse('POST'));
    await deny.click();
    check('mobile withdrawal persisted by real server', (await (await withdrawing).json()).consent === 'denied');
    await page.getByText('TEST grid fixture 1', { exact: true }).first().waitFor();
    check('mobile withdrawal clears analytics session', await page.evaluate(() => !localStorage.getItem('mapshop.analytics.sid')));
    await page.screenshot({ path: `${output}/mobile-withdrawn.png`, fullPage: true });
  } catch (error) {
    evidence.fatal = String(error.stack || error); process.exitCode = 1;
  } finally {
    await browser.close();
    fs.writeFileSync(`${output}/evidence.json`, JSON.stringify(evidence, null, 2));
    console.log(JSON.stringify(evidence, null, 2));
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
