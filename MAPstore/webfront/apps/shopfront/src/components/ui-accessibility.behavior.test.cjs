const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const styles = fs.readFileSync(path.join(__dirname, "../styles/marketplace.css"), "utf8");
const ui = fs.readFileSync(path.join(__dirname, "ui.tsx"), "utf8");

test("shared discovery controls expose keyboard, touch, direction, and motion safeguards", () => {
  assert.match(styles, /\.input\s*\{[\s\S]*min-h-11/);
  assert.match(styles, /\.shop-header-search input,\s*\.shop-header-search button,\s*\.marketplace-category-list a,[\s\S]*min-height:44px;/);
  assert.match(styles, /\.marketplace-pagination-button\s*\{[^}]*box-sizing:border-box;[^}]*min-width:44px;[^}]*min-height:44px;/);
  assert.doesNotMatch(styles, /\.marketplace-pagination-button[^}]*::(?:before|after)/);
  assert.match(styles, /:where\(a,\s*button,\s*input,\s*select,\s*textarea,\s*\[tabindex\]\):focus-visible/);
  assert.match(styles, /@media \(prefers-reduced-motion: reduce\)/);
  assert.match(styles, /\.marketplace-product-card h3 \{ min-width:0; max-width:100%;[\s\S]*overflow-wrap:anywhere/);
  assert.match(ui, /<article dir="auto"/);
  assert.match(ui, /line-clamp-2 min-w-0 break-words/);
});
