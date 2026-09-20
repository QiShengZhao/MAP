import fs from "node:fs";
import assert from "node:assert/strict";

const source = fs.readFileSync(new URL("./StorefrontActivitiesPanel.tsx", import.meta.url), "utf8");

assert.doesNotMatch(source, /优惠参数 JSON|font-mono|JSON\.parse\(form/);
assert.match(source, /aria-label=\"商品集合\"/);
assert.match(source, /const fieldsByKind: Record<RuleKind, FieldSpec\[\]\>/);
for (const field of ["off_percent", "min_cents", "off_cents", "step_cents", "buy_qty", "free_qty", "tier", "product_ids"]) {
  assert.match(source, new RegExp(`key: \\"${field}\\"`), `missing structured field ${field}`);
}
assert.match(source, /折扣比例.*1 到 100/);
assert.match(source, /高级规则参数/);
assert.match(source, /原样保留/);
assert.match(source, /payloadForSave\(form\)/);
assert.match(source, /client\.createStorefrontActivity\(body\)/);
assert.match(source, /client\.updateStorefrontActivity\(editing\.id, editing\.version, body\)/);
assert.match(source, /优惠规则/);
console.log("storefront activities structured form contract: ok");
