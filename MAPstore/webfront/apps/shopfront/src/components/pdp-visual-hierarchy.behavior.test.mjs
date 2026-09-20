import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const read = name => fs.readFileSync(path.resolve(here, name), "utf8");
const ui = read("ui.tsx");
const page = read("../pages/shop.tsx");
const css = read("../styles/marketplace.css");

assert.match(ui, /data-image-placeholder="true"/);
assert.match(ui, /data-image-state=\{src \? "error" : "missing"\}/);
assert.match(ui, /className="image-empty-label"/);
assert.match(ui, /object-contain/);
assert.match(page, /data-pdp-image-stage/);
assert.match(page, /data-pdp-title/);
assert.match(page, /data-pdp-seller/);
assert.match(page, /data-pdp-price-summary/);
assert.match(page, /data-pdp-delivery-summary/);
assert.match(css, /\.marketplace-product-image \{[^}]*aspect-ratio:1 \/ 1/);
assert.match(css, /\.marketplace-product-layout > \* \{ min-width:0; \}/);
assert.match(css, /\.marketplace-product-title \{[^}]*overflow-wrap:anywhere/);
assert.match(css, /\.marketplace-product-panel \.pdp-quantity-stepper[^}]*min-width:44px/);
assert.match(css, /\.marketplace-product-panel \.pdp-option-button[^}]*min-width:44px/);
console.log("PDP visual hierarchy contract: 13 assertions passed");
