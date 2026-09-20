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

const { parseLocalDraft, serializeLocalDraft } = load('editor-state.ts');

test('local recovery round-trip preserves unknown module data and revision base', () => {
  const draft = { revision: 7, template: 'brand', modules: [{ id: 'retired-1', type: 'retired_campaign', config: { legacy: { keep: true }, copy: 'do not drop' }, visibility: { enabled: true, countries: ['US'] } }] };
  const recovered = parseLocalDraft(serializeLocalDraft('page-a', draft), 'page-a');
  assert.deepEqual(recovered, { page_id: 'page-a', ...draft });
});

test('recovery rejects another page and malformed module fixtures', () => {
  const raw = serializeLocalDraft('page-a', { revision: 1, template: 'brand', modules: [] });
  assert.equal(parseLocalDraft(raw, 'page-b'), null);
  assert.equal(parseLocalDraft(JSON.stringify({ page_id: 'page-a', revision: 1, template: 'brand', modules: [{ id: 'x', type: 'hero', config: null }] }), 'page-a'), null);
});
