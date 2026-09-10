import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const page = fs.readFileSync(path.join(here, "../pages/DataTransferPage.tsx"), "utf8");
const api = fs.readFileSync(path.join(here, "../api.ts"), "utf8");

for (const source of ["shopify", "amazon", "temu", "tiktok", "1688", "alibaba", "csv"]) {
  assert.match(page, new RegExp(`\\[?\\"${source}\\"`), `source ${source} is not selectable`);
}
assert.match(api, /\/v1\/erp\/data-transfer\/import\/preview/);
assert.match(api, /\/v1\/erp\/data-transfer\/import\/apply/);
assert.match(api, /batch_id: string/);
assert.match(api, /preview_token: string/);
assert.match(api, /input_digest\?: string/);
assert.match(api, /operation_key: string/);
assert.match(page, /previewImport\.mutate\(rows\)/);
assert.match(page, /rows, update_existing: false/);
assert.match(page, /batch_id: preview\.batch_id/);
assert.match(page, /preview_token: preview\.preview_token/);
assert.match(page, /operation_key: applyOperationKey/);
assert.doesNotMatch(page, /input_mode\s*:/);
assert.doesNotMatch(page, /connection_id\s*:/);
assert.doesNotMatch(page, /format:\s*mode/);
assert.match(page, /window\.confirm/);
assert.match(page, /下架草稿/);
assert.match(page, /importStatus\(batchId\)/);
assert.match(page, /逐行错误|失败行/);
assert.match(page, /stock\?tab=products/);
assert.match(page, /sourcing\?tab=listing/);
assert.match(page, /JSON 格式无效/);
assert.match(page, /CSV 引号未闭合/);
console.log("Data transfer contract verification passed");
