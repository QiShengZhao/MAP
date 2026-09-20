import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const read = relative => fs.readFileSync(path.join(root, relative), "utf8");
const layout = read("src/components/layout.tsx");
const css = read("src/styles/marketplace.css");
const requireText = (source, text, reason) => assert.ok(source.includes(text), reason);

requireText(layout, "cart-drawer-shell", "cart drawer needs a dedicated stacking shell");
requireText(layout, "cart-drawer-scrim", "cart drawer needs a dedicated scrim layer");
requireText(layout, "cart-drawer-panel", "cart drawer needs an explicit surface layer");
requireText(layout, "cart-drawer-enter", "cart drawer entry must not fade the surface through the scrim");
requireText(layout, "cart-drawer-group", "cart groups need a distinct visual container");
requireText(layout, "cart-drawer-group-cta btn-outline", "group checkout must remain secondary to review cart");
requireText(layout, "cart-drawer-primary btn-primary", "review cart must be the unique primary CTA");
requireText(layout, "data-cart-drawer-backdrop", "scrim must preserve the shared close path");
requireText(layout, "h-11 w-11", "close control must retain a 44px target");
requireText(css, ".cart-drawer-shell", "cart drawer shell CSS is required");
requireText(css, "isolation:isolate", "cart drawer needs an isolated stacking context");
requireText(css, ".cart-drawer-scrim", "scrim CSS is required");
requireText(css, "z-index:0", "scrim must sit behind the panel");
requireText(css, ".cart-drawer-panel", "panel CSS is required");
requireText(css, "z-index:1", "panel must sit above the scrim");
requireText(css, "background:#fff", "panel must be an opaque white surface");
requireText(css, ".cart-drawer-enter { opacity:1", "panel entry state must remain opaque");
requireText(css, "[dir=\"rtl\"] .cart-drawer-shell", "RTL drawer placement must be explicit");
requireText(css, ".cart-drawer-group-cta", "group CTA visual hierarchy must be explicit");
requireText(css, ".cart-drawer-primary", "primary CTA visual hierarchy must be explicit");

console.log("cart drawer visual contract: ok");
