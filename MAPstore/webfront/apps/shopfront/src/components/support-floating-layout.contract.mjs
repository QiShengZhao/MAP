import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const sourceDir = dirname(fileURLToPath(import.meta.url));
const app = readFileSync(resolve(sourceDir, "../App.tsx"), "utf8");
const widget = readFileSync(resolve(sourceDir, "SupportWidget.tsx"), "utf8");
const css = readFileSync(resolve(sourceDir, "../styles/marketplace.css"), "utf8");

assert.match(app, /pathname === "\/cart"/);
assert.match(app, /cartOpen \|\| pathname === "\/cart" \|\| isCheckout/);
assert.match(app, /shop-global-utilities-safe/);
assert.match(widget, /data-support-placement=/);
assert.match(css, /\.shop-global-utilities-safe \{[\s\S]*display: flex/);
assert.match(css, /\.shop-global-utilities-safe \.support-launch \{[\s\S]*min-width: 44px[\s\S]*min-height: 44px/);
assert.match(css, /\.shop-global-utilities-safe \.support-launch > span \{ display: inline; \}/);
console.log("support floating layout contract: ok");
