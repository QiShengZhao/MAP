import assert from "node:assert/strict";
import fs from "node:fs";

const query = fs.readFileSync(new URL("./catalog-query.ts", import.meta.url), "utf8");
const controls = fs.readFileSync(new URL("../components/catalog-controls.tsx", import.meta.url), "utf8");
assert.match(query, /params\.get\("brand"\)/, "catalog URL parser accepts brand");
assert.match(query, /if \(!raw\) return undefined/, "missing price params are not coerced to zero");
assert.match(controls, /update\("brand",/, "brand changes are written to URL");
const clearFilterLists = [...controls.matchAll(/\[([^\]]+)\]\.forEach\(key => next\.delete\(key\)\)/g)]
  .map((match) => match[1]);
assert.ok(
  clearFilterLists.some((keys) => keys.includes('"brand"') && keys.includes('"page"')),
  "clear filters removes brand and page without depending on key order",
);
console.log("T09 catalog brand filter contract: ok");
