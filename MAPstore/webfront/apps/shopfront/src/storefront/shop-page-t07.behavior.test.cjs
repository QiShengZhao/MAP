const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const source = fs.readFileSync(path.join(__dirname, '..', 'pages', 'ShopPage.tsx'), 'utf8');

test('merchant storefront keeps category lookup and product lookup tenant-scoped', () => {
  assert.match(source, /const merchantSlug = \(shopQ\.data\?\.store_slug \|\| requestedShopSlug\)/);
  assert.match(source, /useStorefrontCategories\(merchantSlug, shopQ\.isSuccess && showDefaultCatalog\)/);
  assert.match(source, /const productParams[\s\S]*shop: merchantSlug/);
  assert.match(source, /useStorefrontProducts\(productParams, shopQ\.isSuccess && showDefaultCatalog\)/);
  assert.match(source, /data-shop-slug=\{merchantSlug\}/);
  assert.match(source, /data-shop-tenant=\{shop\.tenant_id\}/);
  assert.match(source, /resolveSelfOperatedBrand\(shop\)/);
  assert.match(source, /if \(publishedModules\.length\) next\.set\("catalog", "1"\)/);
});

test('published storefront owns the merchant page and prevents a contradictory default catalog', () => {
  assert.match(source, /usePublishedStorefront\(merchantSlug, country, lang, shopQ\.isSuccess\)/);
  assert.match(source, /<ConfiguredStorefront shop=\{shop\} page=\{storefrontPageQ\} \/>/);
  assert.match(source, /const showDefaultCatalog = catalogRequested \|\| storefrontPageQ\.isError \|\| \(storefrontPageQ\.isSuccess && publishedModules\.length === 0\)/);
  assert.match(source, /\{showDefaultCatalog && <>/);
  assert.match(source, /filter\(\(module\) => module\.visibility\?\.enabled !== false\)/);
  assert.match(source, /!showDefaultCatalog && <ConfiguredStorefront/);
  assert.match(source, /params\.get\("catalog"\) === "1"/);
  assert.ok(source.indexOf('className="merchant-store-search"') < source.indexOf('<ConfiguredStorefront'));
  assert.ok(source.indexOf('{showDefaultCatalog && <>') < source.indexOf('className="merchant-store-products"'));
});

test('merchant category controls are real-data-only and preserve the shop route', () => {
  assert.match(source, /categoriesQ\.isSuccess && categoriesQ\.data\.length > 0/);
  assert.match(source, /data-storefront-category-nav/);
  assert.match(source, /const categories = categoriesQ\.data \?\? \[\]/);
  assert.match(source, /updateFilter\("category", category\.id\)/);
  assert.match(source, /new URLSearchParams\(params\)[\s\S]*next\.set\(name, value\)[\s\S]*next\.delete\(name\)/);
  assert.match(source, /next\.delete\("page"\)/);
  assert.match(source, /setParams\(next\)/);
  assert.match(source, /categoriesQ\.isError/);
  assert.doesNotMatch(source, /mockCategories|route\.fulfill/);
});

test('in-store search retains merchant filters, while marketplace search carries just the query', () => {
  assert.match(source, /name="scope"[\s\S]*defaultValue="store"/);
  assert.match(source, /form\.get\("scope"\) === "market"[\s\S]*navigate\(q \? `\/search\?\$\{new URLSearchParams\(\{ q \}\)\}` : "\/shop"\)/);
  assert.match(source, /else \{\s*updateFilter\("q", q\)/);
});

test('empty and unavailable merchant states do not invent catalog content', () => {
  assert.match(source, /shopQ\.isError \|\| !shop/);
  assert.match(source, /products\?\.items \?\? \[\]/);
  assert.match(source, /t\("shop\.empty"\)/);
});
