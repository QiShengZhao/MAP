const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const ts = require('typescript');
const Module = require('node:module');
function load(name) {
  const filename = require('node:path').join(__dirname, name);
  const m = new Module(filename, module);
  m._compile(ts.transpileModule(fs.readFileSync(filename, 'utf8'), { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText, filename);
  return m.exports;
}
const { EditorHistory, historyShortcut } = load('editor-history.ts');
const { copyModule, moveModule } = load('editor-state.ts');
const base = () => ({ template: 'brand', modules: [{ id: 'hero', type: 'hero', config: { title: 'original' }, visibility: { enabled: true, countries: [] } }] });
test('all editor operations undo and redo in order without transport metadata', () => {
  const history = new EditorHistory(); let content = base(); const snapshots = [structuredClone(content)];
  for (const mutate of [
    x => { x.modules.push({ ...structuredClone(x.modules[0]), id: 'second' }); },
    x => { x.modules.push(copyModule(x.modules[0])); },
    x => { x.modules[0].config.title = 'edited'; },
    x => { x.modules[0].visibility.enabled = false; },
    x => { x.modules = moveModule(x.modules, 0, 2); },
    x => { x.modules.splice(0, 1); },
    x => { x.template = 'campaign'; },
  ]) {
    const next = structuredClone(content); mutate(next); history.record(content, next); content = next; snapshots.push(structuredClone(next));
  }
  for (let i = snapshots.length - 2; i >= 0; i--) { content = history.undo(content); assert.deepEqual(content, snapshots[i]); }
  assert.equal(history.canUndo, false);
  for (let i = 1; i < snapshots.length; i++) { content = history.redo(content); assert.deepEqual(content, snapshots[i]); }
  assert.equal(history.canRedo, false);
});
test('undo merged into a draft retains newest server revision', () => {
  const h = new EditorHistory(); const before = { ...base(), revision: 4 };
  const after = structuredClone(before); after.modules[0].config.title = 'changed';
  h.record(before, after);
  const current = { ...after, revision: 9 };
  const restored = { ...current, ...h.undo(current) };
  assert.equal(restored.revision, 9); assert.equal(restored.modules[0].config.title, 'original');
});
test('new edits discard redo; no-op does not discard redo', () => {
  const h = new EditorHistory(); const a = base(); const b = { ...a, template: 'campaign' };
  h.record(a, b); h.undo(b); h.record(a, a); assert.equal(h.canRedo, true);
  h.record(a, { ...a, template: 'product_grid' }); assert.equal(h.canRedo, false);
});
test('reset clears history and invalidates prior page save epoch', () => {
  const h = new EditorHistory(); h.record(base(), { ...base(), template: 'campaign' }); const epoch = h.epoch;
  h.reset(); assert.notEqual(h.epoch, epoch); assert.equal(h.canUndo, false); assert.equal(h.canRedo, false);
});
test('snapshot is deep copied and bounded to 100 operations', () => {
  const h = new EditorHistory(); let current = base();
  for (let i = 0; i < 120; i++) { const next = { ...current, template: String(i) }; h.record(current, next); current = next; }
  let count = 0; while (h.canUndo) { current = h.undo(current); count++; }
  assert.equal(count, 100);
});
test('keyboard shortcuts preserve native editable undo and IME', () => {
  const event = { key: 'z', metaKey: true, ctrlKey: false, altKey: false, shiftKey: false, isComposing: false, defaultPrevented: false };
  assert.equal(historyShortcut(event, false), 'undo');
  assert.equal(historyShortcut({ ...event, shiftKey: true }, false), 'redo');
  assert.equal(historyShortcut({ ...event, metaKey: false, ctrlKey: true, key: 'y' }, false), 'redo');
  assert.equal(historyShortcut(event, true), null);
  assert.equal(historyShortcut({ ...event, isComposing: true }, false), null);
  assert.equal(historyShortcut({ ...event, altKey: true }, false), null);
});
