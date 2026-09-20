const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const source = fs.readFileSync(path.join(__dirname, '../pages/StorefrontEditorPage.tsx'), 'utf8');

test('module sorting exposes keyboard alternative, boundary disabling, and live feedback', () => {
  assert.match(source, /tabIndex=\{0\}/);
  assert.match(source, /event\.altKey/);
  assert.match(source, /event\.key !== "ArrowUp" && event\.key !== "ArrowDown"/);
  assert.match(source, /disabled=\{index === 0\}/);
  assert.match(source, /disabled=\{index === workspace\.draft\.modules\.length - 1\}/);
  assert.match(source, /role="status" aria-live="polite"/);
  assert.match(source, /aria-setsize=\{workspace\.draft\.modules\.length\}/);
  assert.match(source, /aria-posinset=\{index \+ 1\}/);
});

test('sorting still uses the existing immutable move path and draft update path', () => {
  assert.match(source, /updateModules\(moveModule\(workspace\.draft\.modules/);
  assert.match(source, /setSortAnnouncement\(`模块已移动到第/);
  assert.match(source, /setSortAnnouncement\(`模块已在/);
  assert.match(source, /STOREFRONT_PRESETS/);
});
