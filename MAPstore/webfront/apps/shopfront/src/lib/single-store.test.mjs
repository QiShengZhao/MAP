import test from "node:test";
import assert from "node:assert/strict";
import { singleStoreRedirect, isStoreShop } from "./single-store.ts";

const redirect = href => singleStoreRedirect(new URL(href, "https://shop.invalid"));

test("old directories, foreign shops and product links go to the single catalog", () => {
  for (const path of ["/shops", "/shops?p=3", "/shop/vendor", "/shop/vendor/journal/post",
    "/shop/vendor/policy/returns", "/product/shared?shop=other", "/product/shared?shop=self&shop=other",
    "/product/shared?shop=other&shop=platform", "/checkout?shop=other", "/shop/platform?shop=other"]) {
    assert.equal(redirect(path), "/shop", path);
  }
  for (const value of ["other", {}, false, "  ", "self-02"]) assert.equal(isStoreShop(value), false);
});

test("default-store product links retain variants and anchors", () => {
  assert.equal(redirect("/product/s?shop=platform&variant=x%2Fy#buy"), "/product/s?variant=x%2Fy#buy");
  assert.equal(redirect("/product/s?shop=self"), "/product/s");
  assert.equal(redirect("/product/s?variant=x#buy"), null);
  assert.equal(redirect("/shop?sort=rating"), null);
  assert.equal(redirect("/orders/older"), null);
  assert.equal(redirect("/shop/platform?category=clothing"), "/shop?category=clothing");
  assert.equal(redirect("/shop/platform/policy/returns"), "/returns");
});
