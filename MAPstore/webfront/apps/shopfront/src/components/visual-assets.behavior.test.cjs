const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const root = path.resolve(__dirname, "../..");
const ledgerPath = path.join(root, "public/images/marketplace/asset-ledger.json");
const ledger = JSON.parse(fs.readFileSync(ledgerPath, "utf8"));
const home = fs.readFileSync(path.join(__dirname, "home.tsx"), "utf8");
const ui = fs.readFileSync(path.join(__dirname, "ui.tsx"), "utf8");

test("marketing asset ledger and responsive image contract are machine-checkable", () => {
  assert.equal(ledger.schema, "map.visual-asset-ledger/v1");
const marketingAssets = ledger.assets.filter((asset) => asset.kind !== "product-fallback");
assert.equal(marketingAssets.length, 3);
assert.equal(marketingAssets[0].id, "global-marketplace-v2");
for (const asset of marketingAssets) {
    assert.equal(asset.generation.prompt_status, "recorded");
    assert.equal(asset.generation.review_status, "approved-for-decorative-marketing");
    assert.equal(asset.decorative, true);
    assert.equal(asset.alt, "");
    for (const derivative of asset.derivatives) {
      assert.equal(derivative.format, "avif");
      assert.ok(fs.existsSync(path.join(root, "public", derivative.file)));
      assert.ok(derivative.width > 0 && derivative.height > 0);
}
const productFallback = ledger.assets.find((asset) => asset.kind === "product-fallback");
assert.equal(productFallback?.id, "product-image-unavailable-v1");
assert.equal(productFallback?.source.format, "png");
assert.equal(productFallback?.derivatives.length, 3);
  }
  // The search-led homepage replaced the old hero picture with campaign art.
  // Validate its actual assets and retain responsive-image checks on Img.
  const campaigns = [...home.matchAll(/image: "(marketplace-campaign-[^"]+\.png)"/g)].map((match) => match[1]);
  assert.equal(campaigns.length, 12);
  assert.equal(new Set(campaigns).size, 12);
  for (const file of campaigns) assert.ok(fs.existsSync(path.join(root, "public/images/marketplace", file)), file);
  assert.match(home, /<img[^>]*width=\{1024\} height=\{1280\} alt=""/);
  assert.match(ui, /<source type="image\/avif"/);
  assert.match(ui, /srcSet=/);
  assert.match(ui, /sizes="\(max-width: 639px\) 100vw, 640px"/);
  assert.match(ui, /srcSet\?: string;/);
  assert.match(ui, /sizes\?: string;/);
});
