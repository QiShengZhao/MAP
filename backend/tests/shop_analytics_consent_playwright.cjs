/* Prepared acceptance, not a passing result. Run only after both owners confirm readiness.
 * Vite must proxy /v1 to the isolated Platform gateway on 8197, never directly to Order.
 * Required DB paths/table names come from the backend owner; no guessed receipt schema.
 * No API response mocks, production data, or payments. Abort is network fault injection.
 */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { execFileSync } = require('node:child_process');
const { chromium, request } = require(process.env.MAP_PLAYWRIGHT_MODULE || 'playwright');
const base = process.env.CONSENT_UI_BASE || 'http://127.0.0.1:5198/store';
const origin = new URL(base).origin;
assert(['127.0.0.1', 'localhost'].includes(new URL(base).hostname), 'Local acceptance only');
const endpoint = '/v1/shop/analytics-consent';
const output = '/tmp/map-shop-analytics-consent-acceptance';
const evidence = { checks: [], boundary: 'Isolated real services via Vite and Platform gateway; no production or payments.' };
const check = (name, value) => { evidence.checks.push({ name, passed: Boolean(value) }); assert(value, name); };
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
function count(kind) {
  const database = process.env[`CONSENT_${kind}_DB`];
  const table = process.env[`CONSENT_${kind}_TABLE`];
  assert(database && table, `Backend owner must supply CONSENT_${kind}_DB/TABLE`);
  assert(/^\/((private\/)?tmp)\/map-consent-acceptance-[^/]+\/[^/]+\.db$/.test(database), 'Only this harness database is allowed');
  assert(/^[a-z_][a-z0-9_]*$/.test(table), 'Exact SQL table identifier required');
  return Number(execFileSync('/tmp/map-shop-delivery-20260910-venv/bin/python', ['-c',
    'import sqlite3,sys; c=sqlite3.connect("file:"+sys.argv[1]+"?mode=ro",uri=True); print(c.execute("SELECT COUNT(*) FROM "+sys.argv[2]).fetchone()[0]); c.close()', database, table], { encoding: 'utf8' }).trim());
}
async function absentSession(page) {
  return page.evaluate(() => !localStorage.getItem('mapshop.analytics.sid') && !sessionStorage.getItem('sf_funnel_attr'));
}
const isConsent = response => new URL(response.url()).pathname === endpoint;
async function choose(page, consent) {
  const dialog = page.getByRole('dialog', { name: '分析偏好' });
  if (!await dialog.isVisible()) await page.getByRole('button', { name: '分析偏好', exact: true }).click();
  const response = page.waitForResponse(r => isConsent(r) && r.request().method() === 'POST');
  await dialog.getByRole('button', { name: consent === 'granted' ? '同意分析' : '拒绝分析', exact: true }).click();
  const result = await response;
  assert.equal(result.status(), 200);
  const body = await result.json();
  assert.equal(body.consent, consent); assert.equal(body.policy_version, 'shop-analytics-v1');
  assert.equal((await result.request().allHeaders()).origin, origin, 'Actual browser Origin reaches public proxy');
  return result;
}
async function shop(page) {
  await page.goto(`${base}/shop/policy-shop-a`);
  await page.getByText('TEST grid fixture 1', { exact: true }).first().waitFor();
}
(async () => {
  fs.mkdirSync(output, { recursive: true });
  // Fail before launching when the authoritative owner contracts are not supplied.
  const initialReceipts = count('RECEIPT');
  const initialEvents = count('EVENT');
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  const contexts = [];
  async function fresh() {
    const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
    contexts.push(context);
    await context.addInitScript(() => localStorage.setItem('mapshop_lang', 'zh-CN'));
    return context;
  }
  try {
    const context = await fresh();
    const page = await context.newPage();
    const tracks = [];
    context.on('request', r => { if (/\/track\/?$/.test(new URL(r.url()).pathname)) tracks.push(r); });
    const initial = page.waitForResponse(isConsent);
    await shop(page);
    const unknown = await (await initial).json();
    check('fresh visitor unknown and exact policy version', unknown.consent === 'unknown' && unknown.policy_version === 'shop-analytics-v1');
    await pause(800);
    check('unknown shopping available without optional tracking or analytics session storage', tracks.length === 0 && await absentSession(page));
    check('unknown produces no analytical event row', count('EVENT') === initialEvents);
    await page.screenshot({ path: `${output}/unknown-shopping.png`, fullPage: true });

    const grant = await choose(page, 'granted');
    const setCookie = (await grant.allHeaders())['set-cookie'];
    check('grant Set-Cookie survives gateway and Vite and is HttpOnly', Boolean(setCookie && /httponly/i.test(setCookie)));
    const cookieName = setCookie.split('=')[0];
    const cookie = (await context.cookies(origin)).find(c => c.name === cookieName);
    check('browser stores HttpOnly receipt cookie, inaccessible to document.cookie', cookie?.httpOnly && !(await page.evaluate(() => document.cookie)).split(';').some(c => c.trim().startsWith(`${cookieName}=`)));
    check('explicit grant writes actual receipt', count('RECEIPT') > initialReceipts);
    await shop(page);
    for (let i = 0; i < 40 && count('EVENT') === initialEvents; i++) await pause(100);
    check('granted navigation sends real track and writes event', tracks.length > 0 && count('EVENT') > initialEvents);
    const replayBody = tracks.at(-1).postDataJSON();
    const tab = await context.newPage();
    await shop(tab);
    await choose(page, 'denied');
    await pause(500);
    check('cross-tab withdrawal clears active analytics session', await tab.evaluate(() => !localStorage.getItem('mapshop.analytics.sid')));
    const stopped = tracks.length;
    const rowsAtWithdrawal = count('EVENT');
    await shop(tab); await shop(page); await pause(800);
    check('withdrawn tabs remain shopping-capable without new track or rows', tracks.length === stopped && count('EVENT') === rowsAtWithdrawal);
    const replay = await request.newContext({ baseURL: origin, extraHTTPHeaders: { Origin: origin, Cookie: `${cookie.name}=${cookie.value}` } });
    try {
      const denied = await replay.post('/v1/shop/track', { data: { ...replayBody, idempotency_key: `revoked-${Date.now()}` } });
      check('old granted cookie suppressed after withdrawal through public gateway', denied.status() === 204);
      check('revoked replay creates no event row', count('EVENT') === rowsAtWithdrawal);
    } finally { await replay.dispose(); }

    const beforeForeign = count('RECEIPT');
    const foreign = await context.request.post(`${origin}${endpoint}`, { headers: { Origin: 'https://foreign.invalid' }, data: { consent: 'granted' } });
    check('foreign Origin POST rejected without receipt write', foreign.status() === 403 && count('RECEIPT') === beforeForeign);
    const saved = await context.request.get(`${origin}${endpoint}`);
    check('foreign POST does not alter denied preference', (await saved.json()).consent === 'denied');

    const deniedContext = await fresh();
    const deniedPage = await deniedContext.newPage();
    const deniedTracks = [];
    deniedContext.on('request', r => { if (/\/track\/?$/.test(new URL(r.url()).pathname)) deniedTracks.push(r); });
    await shop(deniedPage); await choose(deniedPage, 'denied'); await shop(deniedPage); await pause(500);
    check('initial explicit refusal preserves shopping and has no session or tracking', deniedTracks.length === 0 && await absentSession(deniedPage));

    const failedContext = await fresh();
    const failedPage = await failedContext.newPage();
    const failedTracks = [];
    failedContext.on('request', r => { if (/\/track\/?$/.test(new URL(r.url()).pathname)) failedTracks.push(r); });
    await failedPage.route(`**${endpoint}`, route => route.abort('connectionfailed'));
    await shop(failedPage);
    const dialog = failedPage.getByRole('dialog', { name: '分析偏好' });
    await dialog.getByRole('alert').waitFor();
    check('GET failure is visibly fail-closed and shopping remains available', failedTracks.length === 0 && await absentSession(failedPage));
    const failedRequest = failedPage.waitForEvent('requestfailed', r => new URL(r.url()).pathname === endpoint && r.method() === 'POST');
    await dialog.getByRole('button', { name: '同意分析', exact: true }).click();
    await failedRequest; await dialog.getByRole('alert').waitFor(); await pause(500);
    check('grant request failure cannot enable tracking or session', failedTracks.length === 0 && await absentSession(failedPage));
    await failedPage.screenshot({ path: `${output}/failure-shopping.png`, fullPage: true });
  } catch (error) {
    evidence.fatal = String(error.stack || error); process.exitCode = 1;
  } finally {
    for (const context of contexts) await context.close();
    await browser.close();
    fs.writeFileSync(`${output}/evidence.json`, JSON.stringify(evidence, null, 2));
    console.log(JSON.stringify(evidence, null, 2));
  }
})().catch(error => { console.error(error.message); process.exitCode = 1; });
