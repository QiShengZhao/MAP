import test from "node:test";
import assert from "node:assert/strict";
import { recommendProducts } from "./recommendations.ts";

const product = (id, category_id = "audio", extra = {}) => ({
  id, category_id, seller: { store_slug: "platform" }, currency: "USD",
  in_stock: true, price_cents: 3000, ...extra,
});
const categories = [{ id: "audio", parent_id: "tech" }, { id: "video", parent_id: "tech" }, { id: "tech" }];
const ids = (...args) => recommendProducts(...args).map(p => p.id);

test("rank category matches by recent interest, then price distance, with related departments last", () => {
  const recent = [product("seen"), product("read", "books")];
  const catalog = [product("video", "video"), product("unrelated", "other"), product("novel", "books"),
    product("premium", "audio", { price_cents: 8000 }), product("same"), product("root", "tech")];
  assert.deepEqual(ids(recent, catalog, categories, []), ["same", "premium", "novel", "video", "root"]);
  assert.deepEqual(ids([], catalog, categories, []), []);
  assert.equal(ids([...recent, product("another", "books")], catalog, categories, [])[0], "novel");
  assert.equal(catalog[0].id, "video");
});

test("exclude other sellers, ambiguous ownership, duplicates, unavailable, mixed currencies, cart and history", () => {
  const foreign = { seller: { store_slug: "different" } };
  const candidates = [product("seen"), product("inCart"), product("ok"), product("ok"),
    product("ambiguous", "audio", { seller: undefined }), product("foreign", "audio", foreign),
    product("empty", "audio", { stock: 0 }), product("unknown", "audio", { in_stock: undefined }),
    product("off", "audio", { in_stock: false }), product("eur", "audio", { currency: "EUR" })];
  assert.deepEqual(ids([product("seen")], candidates, categories, ["inCart"]), ["ok"]);
  assert.deepEqual(ids([product("outside", "audio", foreign)], candidates, categories, []), []);
  assert.deepEqual(ids([product("seen", "")], candidates, categories, []), []);
  assert.equal(ids([product("seen")], Array.from({length: 10}, (_, i) => product(String(i))), [], []).length, 6);
});
