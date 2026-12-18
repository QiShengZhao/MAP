import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

test("the public home can only use the default store's published modules, with a real catalog fallback", () => {
  const app = readFileSync(new URL("../App.tsx", import.meta.url), "utf8");
  const modules = readFileSync(new URL("./content.tsx", import.meta.url), "utf8");
  assert.match(app, /usePublishedStorefront\(STORE_SLUG, country, lang, configured\)/);
  assert.match(app, /theme\.data\.site !== null/);
  assert.match(app, /page\.isError.*modules\.some.*\n\s+return <HomePage/);
  assert.match(app, /singleStoreRedirect\(location\)/);
  assert.doesNotMatch(app, /MerchantsPage|MerchantShopPage|path="\/shops|path="\/shop\//);
  assert.match(modules, /!isStoreShop\(page\.shop_slug\)/);
  assert.match(modules, /<StorefrontModules modules=\{modules\} shop=\{STORE_SLUG\}/);
  assert.match(modules, /data-storefront-preview=.*shop=\{preview.data.shop_slug/);
});
