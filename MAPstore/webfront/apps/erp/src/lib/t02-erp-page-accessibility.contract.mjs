import fs from "node:fs";
import assert from "node:assert/strict";

const read = relative => fs.readFileSync(new URL(relative, import.meta.url), "utf8");
const editor = read("../pages/StorefrontEditorPage.tsx");
const marketing = read("../pages/MarketingPage.tsx");
const afterSale = read("../pages/AfterSalePage.tsx");
const layout = read("../components/Layout.tsx");
const css = read("../index.css");
const runner = read("../../../../apps/shopfront/acceptance/t02-key-journeys-a11y.playwright.mjs");

for (const source of [editor, marketing, afterSale]) assert.match(source, /erp-t02-touch-targets/);
assert.match(layout, /location\.pathname === "\/store\/design"/);
assert.match(layout, /location\.pathname === "\/marketing"/);
assert.match(layout, /get\("tab"\) === "after-sale"/);
assert.match(marketing, /<h1[^>]*>营销运营<\/h1>/);
assert.match(css, /\.erp-t02-touch-targets button\s*\{[\s\S]*min-width:\s*44px;[\s\S]*min-height:\s*44px;/);
assert.match(runner, /erpButtonBounds/);
assert.match(runner, /exactly one h1/);
assert.match(runner, /erpOverflow/);
assert.match(css, /\.erp-shell :is\(button, a, select, input, textarea\):focus-visible/);
console.log("t02 ERP page accessibility contract: ok");
