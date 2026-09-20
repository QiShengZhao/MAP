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

const { getModuleAvailability } = load('editor-state.ts');

test('unregistered editor modules remain explicitly unavailable without losing config ownership', () => {
  const result = getModuleAvailability('retired_campaign', [{ type: 'hero', label: '主视觉', default_config: {} }]);
  assert.equal(result.editable, false);
  assert.match(result.reason, /未在当前装修器注册/);
  assert.match(result.reason, /原配置会保留/);
});

test('registered editor modules remain editable', () => {
  assert.deepEqual(getModuleAvailability('hero', [{ type: 'hero', label: '主视觉', default_config: {} }]), { editable: true });
});
