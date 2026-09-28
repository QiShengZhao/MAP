/* Real local ERP publication and buyer DOM acceptance; isolated TEST Product rows, no mock APIs. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { chromium, request } = require(process.env.MAP_PLAYWRIGHT_MODULE || 'playwright');
const root = '/tmp/map-shop-modules-acceptance';
const shop = 'policy-shop-a';
const base = 'http://127.0.0.1:5198/store';
const imagePath = '/store/images/marketplace/global-discovery-v1.jpg';
const evidence = { checks: [], boundaries: ['Four real Catalog TEST fixture products in merchant A; merchant B remains empty. No production inventory or mocked API responses.'], snapshots: [] };
fs.mkdirSync(root, { recursive: true });
const check = (name, passed) => evidence.checks.push({ name, passed });

(async () => {
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  const api = await request.newContext({ baseURL: 'http://127.0.0.1:8197' });
  try {
    const login = await api.post('/v1/auth/login', { data: { email: 'policy-a@example.com', password: 'Str0ng!Passw0rd' } });
    assert.equal(login.status(), 200);
    const headers = { Authorization: `Bearer ${(await login.json()).access_token}` };
    async function call(method, path, data) {
      const response = await api[method](`/v1/erp/storefront${path}`, { headers, data });
      assert.equal(response.status(), 200, `${path}: ${await response.text()}`);
      return response.json();
    }
    const { site } = await call('post', '/sites', { code: 'modules', name: 'Isolated module acceptance' });
    const { page } = await call('post', '/pages', { site_id: site.id, slug: shop, title: 'Module acceptance', template: 'brand' });
    const workspace = await call('get', `/pages/${page.id}/workspace`);
    const module = (id, type, config, countries = [], enabled = true) => ({ id, type, config, visibility: { enabled, countries } });
    const modules = [
      module('hero', 'hero', { title: 'Acceptance configured hero', subtitle: 'Configured subtitle from the real ERP release.', image_url: imagePath, cta_url: `/shop/${shop}/journal` }),
      module('text', 'rich_text', { text: 'Configured rich text from the real ERP release.' }),
      module('grid', 'grid', { title: 'Acceptance three-column collection', columns: 3 }),
      module('us', 'rich_text', { text: 'US-only configured module' }, ['US']),
      module('cn', 'rich_text', { text: 'CN-only configured module' }, ['CN']),
      module('hidden', 'rich_text', { text: 'HIDDEN module must not render' }, [], false),
    ];
    const saved = await call('put', `/pages/${page.id}/draft`, { base_revision: workspace.draft.revision, schema_version: 1, template: 'brand', modules });
    const published = await call('post', `/pages/${page.id}/publish`, { draft_revision: saved.draft.revision, expected_published_revision: workspace.published_revision });
    check('real ERP save and publish', published.published_revision > 0);
    for (const width of [1440, 390]) for (const country of ['US', 'CN']) {
      const context = await browser.newContext({ viewport: { width, height: width === 390 ? 844 : 1100 } });
      await context.addInitScript(country => {
        localStorage.setItem('mapshop_lang', 'zh-CN');
        localStorage.setItem('mapshop_shopping_v1', JSON.stringify({ version: 1, country, recent: [], searches: [] }));
      }, country);
      const buyer = await context.newPage();
      const errors = [];
      buyer.on('pageerror', error => errors.push(error.message));
      const snapshotResponse = buyer.waitForResponse(r => new URL(r.url()).pathname === `/v1/shop/storefront/pages/${shop}`);
      const imageResponse = buyer.waitForResponse(r => new URL(r.url()).pathname === imagePath);
      const productsResponse = buyer.waitForResponse(r => new URL(r.url()).pathname === '/v1/shop/products' && new URL(r.url()).searchParams.get('shop') === shop);
      await buyer.goto(`${base}/shop/${shop}`);
      const response = await snapshotResponse;
      const snapshot = await response.json();
      evidence.snapshots.push({ width, country, url: response.url(), status: response.status(), snapshot });
      const prefix = `${width}px ${country}`;
      check(`${prefix} country/lang sent to published API`, response.status() === 200 && new URL(response.url()).searchParams.get('country') === country && new URL(response.url()).searchParams.get('lang') === 'zh-CN');
      await buyer.getByText('Configured subtitle from the real ERP release.', { exact: true }).waitFor();
      await buyer.getByText('Configured rich text from the real ERP release.', { exact: true }).waitFor();
      const img = buyer.locator(`img[src="${imagePath}"]`);
      await img.waitFor();
      await img.evaluate(el => el.decode());
      check(`${prefix} configured image actually loaded`, (await imageResponse).status() === 200 && await img.evaluate(el => el.complete && el.naturalWidth > 0 && el.naturalHeight > 0));
      await buyer.getByText(`${country}-only configured module`, { exact: true }).waitFor();
      check(`${prefix} scoped visibility`, await buyer.getByText(`${country === 'US' ? 'CN' : 'US'}-only configured module`, { exact: true }).count() === 0 && await buyer.getByText('HIDDEN module must not render', { exact: true }).count() === 0);
      const productResponse = await productsResponse;
      const products = await productResponse.json();
      const gridSection = buyer.locator('section').filter({ has: buyer.getByRole('heading', { name: 'Acceptance three-column collection', exact: true }) });
      const grid = gridSection.locator('div.grid');
      await grid.waitFor();
      const cards = await grid.locator(':scope > *').count();
      const renderedNames = await grid.innerText();
      check(`${prefix} grid config and four actual API product cards`, snapshot.modules.find(m => m.id === 'grid')?.config.columns === 3
        && productResponse.status() === 200 && products.products?.length === 4 && cards === 4
        && products.products.every(p => p.id.startsWith('test-grid-product-') && renderedNames.includes(p.name)));
      const layout = await grid.evaluate(el => ({ columns: getComputedStyle(el).gridTemplateColumns.split(/\s+/).filter(Boolean),
        width: el.clientWidth, scrollWidth: el.scrollWidth, cards: Array.from(el.children).map(child => ({ x: child.getBoundingClientRect().x, y: child.getBoundingClientRect().y })) }));
      evidence.snapshots.at(-1).layout = layout;
      check(`${prefix} computed grid columns and placement`, layout.columns.length === (width === 1440 ? 3 : 2)
        && layout.scrollWidth <= layout.width + 1
        && (width !== 1440 || (Math.abs(layout.cards[0].y - layout.cards[2].y) < 1 && layout.cards[3].y > layout.cards[0].y)));
      check(`${prefix} document width`, await buyer.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1));
      await buyer.screenshot({ path: `${root}/modules-${width}-${country}.png`, fullPage: true });
      const hero = buyer.locator('section').filter({ has: buyer.getByRole('heading', { name: 'Acceptance configured hero', exact: true }) });
      const cta = hero.locator(`a[href="/store/shop/${shop}/journal"]`);
      await cta.click();
      await buyer.waitForURL(url => url.pathname === `/store/shop/${shop}/journal`);
      check(`${prefix} CTA internal route and no runtime exception`, errors.length === 0);
      await context.close();
    }
    // Preserve empty-state coverage using a separate real merchant, not an
    // empty synthetic response or a filter pretending inventory is absent.
    const emptyLogin = await api.post('/v1/auth/login', { data: { email: 'policy-b@example.com', password: 'Str0ng!Passw0rd' } });
    assert.equal(emptyLogin.status(), 200);
    headers.Authorization = `Bearer ${(await emptyLogin.json()).access_token}`;
    const emptySite = (await call('post', '/sites', { code: 'empty-modules', name: 'TEST empty merchant' })).site;
    const emptyPage = (await call('post', '/pages', { site_id: emptySite.id, slug: 'policy-shop-b', title: 'TEST empty collection', template: 'brand' })).page;
    const emptyWorkspace = await call('get', `/pages/${emptyPage.id}/workspace`);
    const emptyDraft = await call('put', `/pages/${emptyPage.id}/draft`, { base_revision: emptyWorkspace.draft.revision,
      schema_version: 1, template: 'brand', modules: [module('empty-grid', 'grid', { title: 'TEST empty collection', columns: 3 })] });
    await call('post', `/pages/${emptyPage.id}/publish`, { draft_revision: emptyDraft.draft.revision, expected_published_revision: emptyWorkspace.published_revision });
    for (const width of [1440, 390]) {
      const context = await browser.newContext({ viewport: { width, height: 1000 } });
      const buyer = await context.newPage();
      const response = buyer.waitForResponse(r => new URL(r.url()).pathname === '/v1/shop/products' && new URL(r.url()).searchParams.get('shop') === 'policy-shop-b');
      await buyer.goto(`${base}/shop/policy-shop-b`);
      const productsResponse = await response;
      const data = await productsResponse.json();
      const emptyGrid = buyer.locator('section').filter({ has: buyer.getByRole('heading', { name: 'TEST empty collection', exact: true }) });
      await emptyGrid.getByRole('status').waitFor();
      check(`${width}px separate merchant genuine empty collection`, productsResponse.status() === 200 && data.products.length === 0
        && (await emptyGrid.innerText()).includes('No products are currently available') && await emptyGrid.locator('div.grid').count() === 0);
      await buyer.screenshot({ path: `${root}/empty-merchant-${width}.png`, fullPage: true });
      await context.close();
    }
    console.log(JSON.stringify({ checks: evidence.checks, boundaries: evidence.boundaries }, null, 2));
    if (evidence.checks.some(c => !c.passed)) process.exitCode = 1;
  } catch (error) {
    evidence.fatal = String(error.stack || error); console.error(evidence.fatal); process.exitCode = 1;
  } finally {
    fs.writeFileSync(`${root}/evidence.json`, JSON.stringify(evidence, null, 2));
    await api.dispose(); await browser.close();
  }
})();
