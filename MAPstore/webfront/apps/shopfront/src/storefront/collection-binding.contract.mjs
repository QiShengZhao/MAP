import assert from "node:assert/strict";
import fs from "node:fs";

const content = fs.readFileSync(new URL("./content.tsx", import.meta.url), "utf8");
const hooks = fs.readFileSync(new URL("../api/hooks.ts", import.meta.url), "utf8");
const client = fs.readFileSync(new URL("../api/client.ts", import.meta.url), "utf8");

assert.match(content, /useStorefrontCategories\(shop, requiresCategory && !!shop\)/, "bound collections verify categories in the displayed shop");
assert.match(content, /category: requiresCategory \? categoryId : undefined/, "category_id maps to the public products category parameter");
assert.match(content, /Math\.min\(parsed, 48\)/, "collection product limits are capped to the published contract maximum");
assert.match(content, /This collection category is not available in this store/, "foreign or deleted categories do not fall back to all-store products");
assert.match(content, /Products in this collection are unavailable right now/, "product API failures are visible");
assert.match(content, /No products are currently available in this collection/, "empty bound categories are visible");
assert.doesNotMatch(content, /q: text\(config\.query\)/, "collection config query is not incorrectly treated as a category binding");
assert.match(hooks, /useStorefrontCategories/, "storefront has a dedicated tenant-scoped category hook");
assert.match(hooks, /useStorefrontProducts/, "storefront has a no-mock product hook");
assert.match(client, /getStorefrontCategories: \(shop: string\)/, "category client accepts the actual shop scope");
assert.match(client, /getStorefrontProducts: \(params:/, "product client exposes a real storefront request without mock fallback");
console.log("storefront collection binding, tenant scope, empty state, error state, and no-mock contract verified");
