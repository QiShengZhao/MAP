import test from "node:test";
import assert from "node:assert/strict";
import { singleStoreRedirect } from "./single-store.ts";

test("published journal bookmarks are canonicalized only for the default store", () => {
  const redirect = path => singleStoreRedirect(new URL(path, "https://shop.invalid"));
  assert.equal(redirect("/shop/self/journal?page=2"), "/journal?page=2");
  assert.equal(redirect("/shop/platform/journal/article%3Fx#related"), "/journal/article%3Fx#related");
  assert.equal(redirect("/shop/other/journal/article%3Fx#related"), "/shop");
  assert.equal(redirect("/journal/article%3Fx#related"), null);
});
