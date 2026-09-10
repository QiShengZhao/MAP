import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

const root = path.resolve(new URL("../..", import.meta.url).pathname);
const page = fs.readFileSync(path.join(root, "src/pages/PurchasePage.tsx"), "utf8");
const api = fs.readFileSync(path.join(root, "src/api.ts"), "utf8");

assert.match(api, /interface POrder[^\n]+currency: string \| null/);
assert.match(api, /interface PurchaseOrderCreateInput[\s\S]+currency\?: string \| null/);
assert.match(api, /createPurchaseOrder: \(body: PurchaseOrderCreateInput\)/);
assert.match(api, /reconcilePurchase: \(poId: string, body: PurchaseReconcileInput\)/);
assert.match(page, /const ISO_CURRENCY_RE = \/\^\[A-Z\]\{3\}\$\//);
assert.match(page, /currency: input\.currency/);
assert.match(page, /detail\.order\.currency/);
assert.match(page, /币种未设置/);
assert.doesNotMatch(page, /invoice_amount_cents: input\.amount, currency: "USD"/);

console.log("purchase currency contract: ok");
