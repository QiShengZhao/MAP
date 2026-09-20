const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const source = fs.readFileSync(path.join(__dirname, 'ui.tsx'), 'utf8');

test('product cards protect long titles and mixed-direction content', () => {
  assert.match(source, /<article dir="auto"/);
  assert.match(source, /min-w-0 flex-1 flex-col/);
  assert.match(source, /line-clamp-2 min-w-0 break-words/);
  assert.match(source, /\[overflow-wrap:anywhere\]/);
  assert.match(source, /className="block" dir="auto">\{p\.name \|\| "商品图片"\}/);
});
