import test from "node:test";
import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import { createTestViteServer } from "../../../../test/vite-test-server.mjs";

test("catalog, wishlist and purchase APIs cannot select another seller", async t => {
  const vite = await createTestViteServer({ root: fileURLToPath(new URL("../..", import.meta.url)), appType: "custom" });
  const original = globalThis.fetch;
  t.after(async () => { globalThis.fetch = original; await vite.close(); });
  const { shopApi, ShopApiError } = await vite.ssrLoadModule("/src/api/client.ts");
  let data = { products: [], product_ids: [], user_id: "buyer", categories: [], ok: true };
  const requests = [];
  globalThis.fetch = async (path, options) => {
    const url = new URL(path, "https://store.invalid");
    requests.push({ path: url.pathname, shop: url.searchParams.get("shop"), body: JSON.parse(options.body ?? "{}") });
    return Response.json(data);
  };
  await shopApi.getMarketplaceProducts({ q: "shoe" });
  await shopApi.getCategories();
  await shopApi.getProducts();
  await shopApi.getCartProduct("abc");
  await shopApi.getWishlist();
  await shopApi.getWishlistProducts(["abc"]);
  await shopApi.addToWishlist("abc");
  await shopApi.removeFromWishlist("abc");
  await shopApi.getShippingQuote("US", "abc:1");
  await shopApi.getPaymentMethods("US", "USD");
  assert.equal(requests.length, 10);
  for (const r of requests) assert.equal(r.shop, "platform", r.path);
  await shopApi.createOrder({ items: [] }, "test");
  assert.equal(requests.at(-1).body.shop, "platform");
  const before = requests.length;
  for (const call of [
    () => shopApi.getMarketplaceProducts({ shop: "another" }),
    () => shopApi.getProduct("same", "other"),
    () => shopApi.getShippingQuote("US", "abc:1", "other"),
    () => shopApi.getPaymentMethods("US", "USD", "other"),
    () => shopApi.createOrder({ shop: "other", items: [] }, "invalid"),
  ]) await assert.rejects(async () => call(), ShopApiError);
  assert.equal(requests.length, before);
  const other = { id: "b", seller: { store_slug: "another" } };
  data = { products: [other], total: 1 };
  await assert.rejects(shopApi.getMarketplaceProducts(), ShopApiError);
  assert.deepEqual(await shopApi.getWishlistProducts(["b"]), []);
  data = { products: [], suggestions: [other] };
  await assert.rejects(shopApi.getMarketplaceProducts({ q: "none" }), ShopApiError);
  data = other;
  await assert.rejects(shopApi.getCartProduct("b"), ShopApiError);
});
