const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const source = fs.readFileSync(path.join(__dirname, '..', 'pages', 'ShopPage.tsx'), 'utf8');

test('merchant storefront keeps category lookup and product lookup tenant-scoped', () => {
  assert.match(source, /const merchantSlug = \(shopQ\.data\?\.store_slug \|\| requestedShopSlug\)/);
  assert.match(source, /useStorefrontCategories\(merchantSlug, shopQ\.isSuccess\)/);
  assert.match(source, /const productParams[\s\S]*shop: merchantSlug/);
  assert.match(source, /useStorefrontProducts\(productParams, shopQ\.isSuccess\)/);
  assert.match(source, /data-shop-slug=\{merchantSlug\}/);
  assert.match(source, /data-shop-tenant=\{shop\.tenant_id\}/);
});

test('published storefront owns the merchant page and prevents a contradictory default catalog', () => {
  assert.match(source, /usePublishedStorefront\(merchantSlug, country, lang, shopQ\.isSuccess\)/);
  assert.match(source, /<ConfiguredStorefront shop=\{shop\} page=\{storefrontPageQ\} \/>/);
  assert.match(source, /const showDefaultCatalog = storefrontPageQ\.isError \|\| \(storefrontPageQ\.isSuccess && publishedModules\.length === 0\)/);
  assert.match(source, /\{showDefaultCatalog && <div data-shop-slug=\{merchantSlug\}/);
});

test('merchant category controls are real-data-only and preserve the shop route', () => {
  assert.match(source, /categoriesQ\.isSuccess && categoriesQ\.data\.length > 0/);
  assert.match(source, /data-storefront-category-nav/);
  assert.match(source, /next\.set\("category", category\.id\)/);
  assert.match(source, /next\.delete\("page"\)/);
  assert.match(source, /categoriesQ\.isError/);
  assert.doesNotMatch(source, /mockCategories|route\.fulfill/);
});

test('empty and unavailable merchant states do not invent catalog content', () => {
  assert.match(source, /shopQ\.isError \|\| !shop/);
  assert.match(source, /products\?\.items \?\? \[\]/);
  assert.match(source, /t\("shop\.empty"\)/);
});
