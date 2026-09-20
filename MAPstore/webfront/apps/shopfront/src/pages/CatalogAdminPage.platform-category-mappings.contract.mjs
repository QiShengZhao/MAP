import assert from "node:assert/strict";
import test from "node:test";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

const page = readFileSync(fileURLToPath(new URL("./CatalogAdminPage.tsx", import.meta.url)), "utf8");
const api = readFileSync(fileURLToPath(new URL("../api/platformCategoryMappings.ts", import.meta.url)), "utf8");

test("platform mapping UI uses the explicit authenticated API contract", () => {
  assert.match(api, /platform-category-mappings/);
  assert.match(api, /method: "PUT"/);
  assert.match(api, /method: "DELETE"/);
  assert.match(api, /auth: true/);
  assert.match(page, /platform_category_id/);
  assert.match(page, /merchant_category_id/);
  assert.match(page, /merchant_shop/);
});

test("mapping UI exposes load recovery and preserves failed mutations", () => {
  assert.match(page, /重试映射加载/);
  assert.match(page, /映射保存失败；当前列表未改变，请重试/);
  assert.match(page, /映射删除失败；当前列表未改变，请重试/);
  assert.match(page, /mappingsQuery\.refetch\(\)/);
});
