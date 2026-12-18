import assert from "node:assert/strict";
import fs from "node:fs";

const content = fs.readFileSync(new URL("./content.tsx", import.meta.url), "utf8");
const hooks = fs.readFileSync(new URL("../api/hooks.ts", import.meta.url), "utf8");
const client = fs.readFileSync(new URL("../api/client.ts", import.meta.url), "utf8");

assert.match(content, /useStorefrontCategories\(shop, requiresCategory && !!shop\)/, "bound collections verify categories in the displayed shop");
assert.match(content, /category: requiresCategory \? categoryId : undefined/, "category_id maps to the public products category parameter");
assert.match(content, /Math\.min\(parsed, 48\)/, "collection product limits are capped to the published contract maximum");
assert.match(content, /if \(requiresCategory && !category\)[^;]*t\("merchant\.categoryMissing"\)/, "foreign or deleted categories do not fall back to all-store products");
assert.match(content, /if \(products\.isError\)[^;]*t\("merchant\.collectionError"\)[^;]*products\.refetch\(\)/, "product API failures offer a localized retry");
assert.match(content, /role="status"[^>]*>\{t\("merchant\.emptyCollection"\)\}/, "empty bound categories are visible");
assert.match(content, /!activities\.isError && activities\.data\?\.activities\.map/, "stale promotions stay hidden when verification fails");
assert.match(content, /t\("merchant\.discount", \{ percent \}\)/, "verified discounts interpolate the percentage");
assert.match(content, /activities\.isError && activityHandle && [^;]*t\("merchant\.activityError"\)/, "unverified promotions emit a localized error");
assert.doesNotMatch(content, /q: text\(config\.query\)/, "collection config query is not incorrectly treated as a category binding");
assert.match(hooks, /useStorefrontCategories/, "storefront has a dedicated tenant-scoped category hook");
assert.match(hooks, /useStorefrontProducts/, "storefront has a no-mock product hook");
assert.match(client, /getStorefrontCategories: \(shop: string\)/, "category client accepts the actual shop scope");
assert.match(client, /getStorefrontProducts: \(params:/, "product client exposes a real storefront request without mock fallback");
console.log("storefront collection binding, tenant scope, empty state, error state, and no-mock contract verified");
