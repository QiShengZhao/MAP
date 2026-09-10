import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

const root = path.resolve(new URL("../..", import.meta.url).pathname);
const page = fs.readFileSync(path.join(root, "src/pages/ProductsPage.tsx"), "utf8");
const api = fs.readFileSync(path.join(root, "src/api.ts"), "utf8");

assert.match(api, /hs_code\?: string \| null/);
assert.match(api, /country_of_origin\?: string \| null/);
assert.match(page, /const HS_CODE_RE = \/\^\\d\{6,10\}\$\//);
assert.match(page, /const ISO2_RE = \/\^\[A-Z\]\{2\}\$\//);
assert.match(page, /hs_code: newForm\.hs_code\.trim\(\)/);
assert.match(page, /country_of_origin: newForm\.country_of_origin\.trim\(\)\.toUpperCase\(\)/);
assert.match(page, /hs_code: editForm\.hs_code\.trim\(\)/);
assert.match(page, /country_of_origin: editForm\.country_of_origin\.trim\(\)\.toUpperCase\(\)/);
assert.match(page, /HS 编码（可选）/);
assert.match(page, /原产国（可选）/);
assert.match(page, /disabled=\{!!editTradeErrors\.hs/);
assert.match(page, /disabled=\{!newForm\.name\.trim\(\).*newTradeErrors/);

console.log("product trade fields contract: ok");
