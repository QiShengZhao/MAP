import assert from 'node:assert/strict';
import fs from 'node:fs';
import ts from 'typescript';
const read = relative => fs.readFileSync(new URL(relative, import.meta.url), 'utf8');
const { outputText } = ts.transpileModule(read('../navigation.tsx'), { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } });
const { ERP_NAVIGATION, ERP_LEGACY_ROUTE_COMPAT, canAccessErpPermission, searchErpNavigation, canAccessErpRoute, canAccessWorkspaceTab, ERP_WORKSPACE_TABS, erpSearchEntries } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`);
assert.equal(ERP_NAVIGATION.filter(item => item.route.startsWith('/commerce/')).length, 0);
assert.equal(new Set(ERP_NAVIGATION.map(item => item.route)).size, ERP_NAVIGATION.length);
for (const path of ['/stock', '/orders', '/marketing', '/store']) assert(ERP_NAVIGATION.some(item => item.route === path));
for (const role of ['owner', 'admin', 'member', 'viewer']) {
 assert.equal(canAccessErpPermission('platform.commerce', role), false);
 assert.equal(canAccessErpPermission('platform.commerce', role, true), true);
 assert.equal(searchErpNavigation('/commerce/', ERP_NAVIGATION).length, 0);
}
const expected = { products: '/stock?tab=products&from=legacy-self-products', categories: '/stock?tab=categories', orders: '/orders?tab=platform', coupons: '/marketing?tab=platform-coupons', content: '/store?tab=content', blog: '/store?tab=articles' };
for (const [name,target] of Object.entries(expected)) assert.equal(ERP_LEGACY_ROUTE_COMPAT[`/commerce/${name}`],target);
for (const name of ['CommerceProductsPage', 'CommerceCouponsPage', 'WebsitePage']) assert(!fs.existsSync(new URL(`../pages/${name}.tsx`, import.meta.url)));
console.log('ERP consolidation: canonical navigation, six legacy destinations, role policy and retired duplicate pages verified');

assert.equal(ERP_NAVIGATION.length, 12);
assert.equal(ERP_LEGACY_ROUTE_COMPAT['/trade-documents'], '/logistics?tab=documents');
assert.equal(ERP_LEGACY_ROUTE_COMPAT['/migration'], '/stock?tab=migration');
assert(canAccessErpRoute('/tools', 'viewer'));
for (const tab of ERP_WORKSPACE_TABS['/tools']) assert.equal(canAccessWorkspaceTab('/tools', tab, 'viewer'), tab.key === 'catalog');
assert(!canAccessErpRoute('/stock', 'viewer'));
assert(canAccessErpRoute('/stock', 'viewer', true));
assert(erpSearchEntries('owner').some(item => item.route === '/logistics?tab=documents'));
assert(!erpSearchEntries('viewer').some(item => item.route.includes('integrations') || item.permission === 'platform.commerce'));
assert.equal(searchErpNavigation('贸易单据', erpSearchEntries('owner')).filter(item => item.route.endsWith('tab=documents')).length, 1);
console.log('12 workspaces, nested search, compatibility paths and viewer/platform tab permissions verified');
assert.equal(searchErpNavigation('库存管理', erpSearchEntries('owner'))[0].route, '/stock?tab=inventory');
assert.equal(searchErpNavigation('发货', erpSearchEntries('owner'))[0].route, '/logistics');
assert.equal(searchErpNavigation('商品审核', erpSearchEntries('owner')).length, 0);
assert.equal(searchErpNavigation('商品审核', erpSearchEntries('member', true))[0].route, '/stock?tab=review');
