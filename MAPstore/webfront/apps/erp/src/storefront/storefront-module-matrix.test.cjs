const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const root = path.resolve(__dirname, "../../../../../../");
const matrix = JSON.parse(fs.readFileSync(path.join(root, "thor/webfront/docs/storefront-module-support-matrix.json"), "utf8"));
const backend = fs.readFileSync(path.join(root, "MAPstore/services/shop_erp/storefront_publishing.py"), "utf8");
const editor = fs.readFileSync(path.join(__dirname, "editor-state.ts"), "utf8");
const renderer = fs.readFileSync(path.join(root, "MAPstore/webfront/apps/shopfront/src/storefront/content.tsx"), "utf8");
const presentation = fs.readFileSync(path.join(root, "MAPstore/webfront/apps/shopfront/src/storefront/module-presentation.ts"), "utf8");

for (const module of matrix.modules) {
  assert.match(backend, new RegExp(`\\"${module.type}\\"\\s*:`));
  for (const field of module.fields) assert.match(backend, new RegExp(`\\"${field}\\"`));
  for (const field of module.fields) assert.match(editor, new RegExp(`\\b${field}\\b`));
  assert.match(renderer, new RegExp(`module\\.type === \\"${module.type}\\"`));
}
assert.deepEqual(matrix.modules.map((module) => module.type), ["hero", "grid", "collection", "rich_text"]);
assert.match(renderer, /t\("merchant\.moduleUnavailable"\)/);
assert.match(presentation, /safeStorefrontUrl/);
assert.match(renderer, /richTextBody/);
assert.deepEqual(matrix.unknown_module, matrix.higher_schema_version);
console.log("T05 storefront module matrix: 4/4 passed");
