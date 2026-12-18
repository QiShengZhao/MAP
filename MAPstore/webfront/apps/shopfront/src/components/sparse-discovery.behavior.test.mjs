import assert from "node:assert/strict";
import test from "node:test";
import { readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("..", import.meta.url));

test("sparse discovery states stay truthful and actionable", async () => {
  const [home, shop, styles, en, zh] = await Promise.all([
    readFile(`${root}/components/home.tsx`, "utf8"),
    readFile(`${root}/pages/shop.tsx`, "utf8"),
    readFile(`${root}/styles/marketplace.css`, "utf8"),
    readFile(`${root}/i18n/en.ts`, "utf8"),
    readFile(`${root}/i18n/zh-CN.ts`, "utf8"),
  ]);
  assert.match(home, /data-shelf-density/);
  assert.match(home, /marketplace-products--sparse/);
  assert.match(home, /marketplace-sparse-layout/);
  assert.match(home, /data-shelf-end/);
  assert.match(home, /data-sparse-exploration/);
  assert.match(home, /categories\.data/);
  assert.match(home, /to="\/coverage"/);
  assert.match(home, /to="\/shop"/);
  assert.doesNotMatch(home, /to="\/shops"|market\.merchants|MerchantSpotlight/);
  assert.match(shop, /data-search-density/);
  assert.match(shop, /data-search-end="results"/);
  assert.match(shop, /data-search-end="recommendations"/);
  assert.match(shop, /to="\/shop"/);
  assert.doesNotMatch(shop, /to="\/shops"/);
  assert.match(styles, /marketplace-products--sparse/);
  assert.match(styles, /marketplace-sparse-layout/);
  assert.match(styles, /@media \(max-width:900px\)/);
  assert.match(styles, /\.marketplace-discovery \.marketplace-products\.marketplace-products--sparse \{ grid-template-columns:repeat\(2,minmax\(0,320px\)\); justify-content:start; \}/);
  assert.match(styles, /search-result-grid--sparse/);
  assert.match(en, /Matches the product description/);
  assert.match(en, /search\.resultsEnd/);
  assert.match(zh, /search\.recommendationsEnd/);
  assert.doesNotMatch(en, /Catalog name match:/);
  assert.doesNotMatch(en, /Catalog description match/);
});
