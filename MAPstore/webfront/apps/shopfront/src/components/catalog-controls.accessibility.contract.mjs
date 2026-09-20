import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const source = fs.readFileSync(path.join(here, "catalog-controls.tsx"), "utf8");

for (const id of [
  "catalog-category",
  "catalog-brand",
  "catalog-attribute",
  "catalog-attribute-value",
  "catalog-currency",
  "catalog-in-stock",
  "catalog-rating",
  "catalog-price-range",
  "catalog-sort",
]) {
  assert.match(source, new RegExp(`htmlFor=\\"${id}\\"`), `${id} must have a visible label relationship`);
  assert.match(source, new RegExp(`id=\\"${id}\\"`), `${id} must have a unique control id`);
}

assert.match(source, /t\("market\.clearAllFilters"\)/, "active filters need a named clear action");
assert.match(source, /t\("market\.anyRating"\)/, "rating reset must be scoped to the rating field");
assert.match(source, /t\("market\.anyPrice"\)/, "price reset must be scoped to the price field");
assert.doesNotMatch(source, /<button[^>]*>\{t\("common\.viewAll"\)\}<\/button>/, "no unlabeled View all button may remain in the filter row");
console.log("Catalog controls accessibility contract: 13 assertions passed");
