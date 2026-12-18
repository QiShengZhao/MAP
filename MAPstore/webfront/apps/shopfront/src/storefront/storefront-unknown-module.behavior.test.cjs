const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const source = fs.readFileSync(path.join(__dirname, 'content.tsx'), 'utf8');

test('buyer renderer fail-closes unknown module types without suppressing known modules', () => {
  assert.match(source, /module\.type === "grid"/);
  assert.match(source, /module\.type === "hero"/);
  assert.match(source, /role="status" aria-label=\{t\("merchant\.moduleUnavailable"\)\}/);
  assert.match(source, /t\("merchant\.moduleSkipped", \{ type: module\.type \}\)/);
  assert.doesNotMatch(source, /if \(module\.type === "[^"]+"\)[\s\S]{0,120}return null;/);
});
