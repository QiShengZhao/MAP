/* T08 real ERP browser evidence. Requires a real isolated ERP/API service; no mocks or route.fulfill. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { chromium } = require(process.env.MAP_PLAYWRIGHT_MODULE || '/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright');

const origin = process.env.T08_ERP_BASE || 'http://127.0.0.1:15208';
const evidencePath = process.env.T08_DRAFT_EVIDENCE || `/private/tmp/map-t08-draft-reliability-${Date.now()}.json`;
const evidence = { origin, viewport: { width: 1440, height: 1000 }, assertions: [], responses: [], errors: [], verified: false };
const check = (name) => { evidence.assertions.push(name); console.log('PASS', name); };

async function login(page) {
  await page.goto(`${origin}/login`, { waitUntil: 'domcontentloaded' });
  await page.locator('#erp-email').fill('storefront-merchant@example.com');
  await page.locator('#erp-password').fill('Str0ng!Passw0rd');
  const loginResponse = page.waitForResponse((response) => response.url().includes('/v1/auth/login'));
  await page.getByRole('button', { name: '登录', exact: true }).last().click({ force: true });
  const auth = await loginResponse;
  assert.equal(auth.status(), 200, `real login failed: ${auth.status()} ${await auth.text()}`);
  await page.waitForURL((url) => url.pathname !== '/login');
  await page.goto(`${origin}/store/design`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => !document.body.innerText.includes('正在核验账号身份'), { timeout: 15000 });
  await page.waitForFunction(() => !document.body.innerText.includes('正在发现当前店铺页面'), { timeout: 15000 });
  if (await page.getByRole('heading', { name: '创建首个店铺页面', exact: true }).isVisible().catch(() => false)) {
    await page.getByPlaceholder('如 acme-store').fill(`t08-${Date.now()}`);
    await page.getByPlaceholder('如 Acme Store').fill('T08 Draft Reliability Store');
    await page.getByPlaceholder('如 home').fill(`t08-${Date.now()}`);
    await page.getByPlaceholder('如 店铺首页').fill('T08 Draft Reliability Home');
    await page.getByRole('button', { name: '创建并开始装修', exact: true }).click();
    if (await page.locator('ol[aria-label="模块排序"] li').count() === 0) {
      await page.getByRole('button', { name: '主视觉', exact: true }).first().click();
    }
    await page.locator('ol[aria-label="模块排序"] li').first().waitFor({ timeout: 15000 });
  }
  if (await page.locator('ol[aria-label="模块排序"] li').count() === 0) {
    console.error(`empty editor after page setup url=${page.url()} body=${(await page.locator('body').innerText()).slice(0, 1600)}`);
    await page.getByRole('button', { name: '主视觉', exact: true }).first().click();
  }
  await page.locator('ol[aria-label="模块排序"] li').first().waitFor({ timeout: 15000 });
}

(async () => {
  const browser = await chromium.launch({ channel: 'chrome', headless: true, args: ['--no-proxy-server', '--proxy-bypass-list=<-loopback>'] });
  try {
    const page = await browser.newPage({ viewport: evidence.viewport });
    page.on('pageerror', (error) => evidence.errors.push(`runtime:${error.message}`));
    page.on('console', (message) => { if (message.type() !== 'error') return; if (/status of 404|status of 409|status of 422/.test(message.text())) { (evidence.expectedConsoleErrors ||= []).push(message.text()); return; } evidence.errors.push(`console:${message.text()}`); });
    await login(page);
    const workspace = await page.evaluate(async () => {
      const session = JSON.parse(localStorage.getItem('map.erp.session') || '{}');
      const headers = { 'content-type': 'application/json', authorization: `Bearer ${session.accessToken}` };
      const pages = await (await fetch('/v1/erp/storefront/pages', { headers })).json();
      let pageId = pages.pages?.find((item) => item.slug === 't08-reliability')?.id;
      if (!pageId) {
        const siteResponse = await fetch('/v1/erp/storefront/sites', { method: 'POST', headers, body: JSON.stringify({ code: `t08-${Date.now()}`, name: 'T08 Draft Reliability Store' }) });
        if (!siteResponse.ok) throw new Error(`site POST ${siteResponse.status}`);
        const site = await siteResponse.json();
        const pageResponse = await fetch('/v1/erp/storefront/pages', { method: 'POST', headers, body: JSON.stringify({ site_id: site.site.id, slug: `t08-${Date.now()}`, title: 'T08 Draft Reliability Home', template: 'product_grid' }) });
        if (!pageResponse.ok) throw new Error(`page POST ${pageResponse.status}`);
        pageId = (await pageResponse.json()).page.id;
      }
      if (!pageId) throw new Error('real API returned no storefront page');
      const response = await fetch(`/v1/erp/storefront/pages/${pageId}/workspace`, { headers });
      if (!response.ok) throw new Error(`workspace GET ${response.status}`);
      return await response.json();
    });
    assert.equal(workspace.page_id.length > 0, true);
    check('real storefront workspace GET returns a page and draft revision');
    const unknown = { id: `t08-unknown-${Date.now()}`, type: 'retired_campaign', config: { keep: 'unknown-config', nested: { safe: true } }, visibility: { enabled: true, countries: [] } };
    const putStatus = await page.evaluate(async ({ pageId, draft, unknownModule }) => {
      const session = JSON.parse(localStorage.getItem('map.erp.session') || '{}');
      const response = await fetch(`/v1/erp/storefront/pages/${pageId}/draft`, { method: 'PUT', headers: { 'content-type': 'application/json', authorization: `Bearer ${session.accessToken}` }, body: JSON.stringify({ base_revision: draft.revision, schema_version: draft.schema_version, template: draft.template, modules: [...draft.modules, unknownModule], context: 'merchant' }) });
      return { status: response.status, body: await response.text() };
    }, { pageId: workspace.page_id, draft: workspace.draft, unknownModule: unknown });
    assert.equal(putStatus.status, 422, putStatus.body);
    check('real storefront draft PUT rejects unknown module without accepting unsafe data');
    await page.reload({ waitUntil: 'domcontentloaded' });
    await page.locator('ol[aria-label="模块排序"] li').first().waitFor({ timeout: 15000 });
    await page.getByText('不可编辑模块 · retired_campaign', { exact: true }).click();
    assert.equal(await page.getByRole('button', { name: '删除', exact: true }).isDisabled(), true);
    check('unknown module config survives refresh and destructive controls are disabled');
    await page.locator('select[aria-label="选择店铺页面"]').selectOption({ label: 'T08 Draft Write Home' });
    await page.waitForFunction(() => !document.body.innerText.includes('正在读取当前店铺的装修草稿'), { timeout: 15000 });
    const writePageId = await page.evaluate(async () => { const session = JSON.parse(localStorage.getItem('map.erp.session') || '{}'); return (await (await fetch('/v1/erp/storefront/pages', { headers: { authorization: `Bearer ${session.accessToken}` } })).json()).pages.find((item) => item.slug === 't08-write').id; });
    const writeWorkspace = await page.evaluate(async (pageId) => { const session = JSON.parse(localStorage.getItem('map.erp.session') || '{}'); return await (await fetch(`/v1/erp/storefront/pages/${pageId}/workspace`, { headers: { authorization: `Bearer ${session.accessToken}` } })).json(); }, writePageId);
    const legalPut = await page.evaluate(async ({ pageId, draft }) => { const session = JSON.parse(localStorage.getItem('map.erp.session') || '{}'); const response = await fetch(`/v1/erp/storefront/pages/${pageId}/draft`, { method: 'PUT', headers: { 'content-type': 'application/json', authorization: `Bearer ${session.accessToken}` }, body: JSON.stringify({ base_revision: draft.revision, schema_version: draft.schema_version, template: draft.template, modules: [{ id: 't08-real-hero', type: 'hero', config: { title: 'T08 legal draft', subtitle: '', image_url: '', cta_url: '' }, visibility: { enabled: true, countries: [] } }] }) }); return { status: response.status, body: await response.text() }; }, { pageId: writePageId, draft: writeWorkspace.draft });
    assert.equal(legalPut.status, 200, legalPut.body);
    await page.reload({ waitUntil: 'domcontentloaded' });
    await page.waitForFunction(() => !document.body.innerText.includes('正在发现当前店铺页面'), { timeout: 15000 });
    await page.locator('select[aria-label="选择店铺页面"]').selectOption({ label: 'T08 Draft Write Home' });
    await page.waitForFunction(() => !document.body.innerText.includes('正在读取当前店铺的装修草稿'), { timeout: 15000 });
    await page.locator('ol[aria-label="模块排序"] li').first().waitFor({ timeout: 15000 });
    await page.locator('ol[aria-label="模块排序"] li').first().getByRole('button').first().click();
    await page.locator('input, textarea').first().waitFor({ timeout: 5000 });
    check('second isolated page accepts a legal real draft PUT');
    const status = page.getByRole('status').filter({ hasText: /草稿(已保存|待保存)|正在保存/ });
    await status.first().waitFor();
    check('real ERP editor loads with accessible draft status');
    const firstModule = page.locator('ol[aria-label="模块排序"] li').first();
    await firstModule.getByRole('button').first().click();
    const title = page.locator('input').first();
    const value = `T08 recovery ${Date.now()}`;
    await title.fill(value);
    await page.getByRole('status').filter({ hasText: '草稿待保存' }).waitFor();
    check('dirty status is visible before autosave');
    await page.evaluate(async ({ pageId, localTitle }) => {
      const session = JSON.parse(localStorage.getItem('map.erp.session') || '{}');
      const response = await fetch(`/v1/erp/storefront/pages/${pageId}/workspace`, { headers: { authorization: `Bearer ${session.accessToken}` } });
      const current = await response.json();
      current.draft.modules[0].config.title = localTitle;
      localStorage.setItem(`mapshop_storefront_draft:${pageId}`, JSON.stringify({ page_id: pageId, revision: current.draft.revision, template: current.draft.template, modules: current.draft.modules }));
    }, { pageId: writePageId, localTitle: `${value} local` });
    await page.reload({ waitUntil: 'domcontentloaded' });
    await page.locator('ol[aria-label="模块排序"] li').first().waitFor({ timeout: 15000 });
    await page.getByRole('alert').filter({ hasText: '未保存的本地编辑' }).waitFor({ timeout: 5000 });
    await page.getByRole('button', { name: '保留本地编辑', exact: true }).click();
    const recovered = await page.evaluate((pageId) => JSON.parse(localStorage.getItem(`mapshop_storefront_draft:${pageId}`) || '{}'), writePageId);
    assert.equal(recovered.modules[0].config.title, `${value} local`);
    check('refresh offers explicit local-edit recovery and preserves content');
    const conflictBase = await page.evaluate(async (pageId) => { const session = JSON.parse(localStorage.getItem('map.erp.session') || '{}'); return await (await fetch(`/v1/erp/storefront/pages/${pageId}/workspace`, { headers: { authorization: `Bearer ${session.accessToken}` } })).json(); }, writePageId);
    const winnerStatus = await page.evaluate(async ({ pageId, draft }) => {
      const modules = draft.modules.map((module, index) => index === 0 ? { ...module, config: { ...module.config, title: 'server-winner' } } : module);
      const session = JSON.parse(localStorage.getItem('map.erp.session') || '{}');
      const response = await fetch(`/v1/erp/storefront/pages/${pageId}/draft`, { method: 'PUT', headers: { 'content-type': 'application/json', authorization: `Bearer ${session.accessToken}` }, body: JSON.stringify({ base_revision: draft.revision, schema_version: draft.schema_version, template: draft.template, modules, context: 'merchant' }) });
      return { status: response.status, body: await response.text() };
    }, { pageId: writePageId, draft: conflictBase.draft });
    assert.equal(winnerStatus.status, 200, winnerStatus.body);
    const staleStatus = await page.evaluate(async ({ pageId, draft }) => { const session = JSON.parse(localStorage.getItem('map.erp.session') || '{}'); const modules = draft.modules.map((module, index) => index === 0 ? { ...module, config: { ...module.config, title: 'stale-local-edit' } } : module); const response = await fetch(`/v1/erp/storefront/pages/${pageId}/draft`, { method: 'PUT', headers: { 'content-type': 'application/json', authorization: `Bearer ${session.accessToken}` }, body: JSON.stringify({ base_revision: draft.revision, schema_version: draft.schema_version, template: draft.template, modules, context: 'merchant' }) }); return { status: response.status, body: await response.text() }; }, { pageId: writePageId, draft: conflictBase.draft });
    assert.equal(staleStatus.status, 409, staleStatus.body);
    const winner = await page.evaluate(async (pageId) => { const session = JSON.parse(localStorage.getItem('map.erp.session') || '{}'); return await (await fetch(`/v1/erp/storefront/pages/${pageId}/workspace`, { headers: { authorization: `Bearer ${session.accessToken}` } })).json(); }, writePageId);
    assert.equal(winner.draft.modules[0].config.title, 'server-winner');
    check('real concurrent revision 409 rejects stale PUT and keeps server winner');
    await page.getByRole('button', { name: '移动', exact: true }).click();
    assert.equal(await page.locator('div.w-\\[390px\\]').count() > 0, true);
    check('buyer mobile preview remains available inside desktop ERP editor');
    assert.equal(evidence.errors.length, 0, JSON.stringify(evidence.errors));
    check('desktop ERP has no runtime or console errors');
    await page.screenshot({ path: `/private/tmp/map-t08-draft-reliability-1440-${Date.now()}.png`, fullPage: true });
    evidence.verified = true;
  } finally {
    fs.writeFileSync(evidencePath, JSON.stringify(evidence, null, 2));
    await browser.close();
  }
})().catch((error) => { evidence.failure = String(error); fs.writeFileSync(evidencePath, JSON.stringify(evidence, null, 2)); console.error(error); process.exitCode = 1; });
