const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const ts = require('typescript');
const Module = require('node:module');

function load(name) {
  const filename = path.join(__dirname, name);
  const loaded = new Module(filename, module);
  loaded._compile(ts.transpileModule(fs.readFileSync(filename, 'utf8'), { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText, filename);
  return loaded.exports;
}

const { STOREFRONT_PRESETS, createStorefrontPresetContent } = load('editor-state.ts');

test('three controlled presets use only supported modules and existing assets', () => {
  assert.deepEqual(STOREFRONT_PRESETS.map(({ id }) => id), ['product_grid', 'brand', 'campaign']);
  for (const preset of STOREFRONT_PRESETS) {
    const content = createStorefrontPresetContent(preset.id, (type, index) => `${preset.id}-${type}-${index}`);
    assert.equal(content.template, preset.id);
    assert.deepEqual(content.modules.map(({ type }) => type), ['hero', 'grid']);
    for (const module of content.modules) {
      assert.equal(module.visibility.enabled, true);
      assert.deepEqual(module.visibility.countries, []);
      assert.equal(Object.keys(module.config).some((key) => /price|sale|discount|countdown|inventory/i.test(key)), false);
    }
    assert.match(String(content.modules[0].config.image_url), /^\/store\/images\/marketplace\/[a-z0-9-]+\.jpg$/);
  }
});

test('preset application returns isolated module objects for subsequent edits', () => {
  const first = createStorefrontPresetContent('brand', (type, index) => `${type}-${index}`);
  const second = createStorefrontPresetContent('brand', (type, index) => `${type}-${index}`);
  first.modules[0].config.title = 'Merchant edit';
  assert.equal(second.modules[0].config.title, '让店铺先讲清楚自己');
  assert.notEqual(first.modules, second.modules);
});
