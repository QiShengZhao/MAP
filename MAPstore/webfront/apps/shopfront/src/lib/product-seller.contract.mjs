import assert from "node:assert/strict";
import { isStoreProduct } from "./product-seller.ts";

for (const shop of ["", undefined, "platform", "self"]) {
  assert.equal(isStoreProduct({}, shop), true);
  assert.equal(isStoreProduct({ seller: { store_slug: shop } }), true);
  assert.equal(isStoreProduct({ seller: { store_slug: "other" } }, shop), false, "explicit aliases must not disguise foreign products");
}
assert.equal(isStoreProduct({}, "other"), false);
assert.equal(isStoreProduct({ seller: { store_slug: "platform" } }, "other"), false);
console.log("Single store scope rejects foreign products and route overrides");
