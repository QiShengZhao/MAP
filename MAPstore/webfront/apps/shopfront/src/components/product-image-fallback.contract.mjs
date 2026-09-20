import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const appRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const assetRoot = path.join(appRoot, "public/images/marketplace");
const ui = fs.readFileSync(path.join(appRoot, "src/components/ui.tsx"), "utf8");
const ledger = JSON.parse(fs.readFileSync(path.join(assetRoot, "asset-ledger.json"), "utf8"));
const asset = ledger.assets.find((entry) => entry.id === "product-image-unavailable-v1");

assert.ok(asset, "product fallback must be recorded in the visual asset ledger");
assert.equal(asset.generation.generator, "built-in imagegen");
assert.equal(asset.generation.review_status, "approved-for-honest-fallback");
assert.equal(asset.decorative, true);
assert.equal(asset.visible_status_text.en, "Merchant has not provided a product image");
assert.equal(asset.visible_status_text.zh_cn, "商家暂未提供商品图片");
assert.ok(fs.existsSync(path.join(appRoot, "public", asset.source.file)));
for (const derivative of asset.derivatives) {
  assert.equal(derivative.format, "avif");
  assert.ok(fs.existsSync(path.join(appRoot, "public", derivative.file)), derivative.file);
}
assert.match(ui, /fallback\?: "product"/);
assert.match(ui, /data-image-fallback-visual="true"/);
assert.match(ui, /<figure role="img"/);
assert.match(ui, /data-image-asset-kind="generated-neutral-product-fallback"/);
assert.match(ui, /data-image-asset-state=\{fallbackVisualLoaded \? "loaded" : "loading"\}/);
assert.match(ui, /data-image-asset-media="responsive"/);
assert.match(ui, /<source type="image\/avif"/);
assert.match(ui, /onLoad=\{\(\) => setFallbackVisualLoaded\(true\)\}/);
assert.match(ui, /onError=\{\(\) => setFallbackVisualFailed\(true\)\}/);
assert.match(ui, /fallbackVisualFailed/);

console.log("product image fallback contract: ok");
