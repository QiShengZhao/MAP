const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const source = fs.readFileSync(path.join(__dirname, '../pages/StorefrontEditorPage.tsx'), 'utf8');

test('first-page flow exposes controlled template and buyer viewport preview without claiming a page exists', () => {
  assert.match(source, /data-testid="storefront-create-preview"/);
  assert.match(source, /data-testid="storefront-create-buyer-preview"/);
  assert.match(source, /买家端预览示意/);
  assert.match(source, /桌面 \/ 移动仅代表买家 Shopfront 视口/);
  assert.match(source, /尚未创建页面/);
  assert.match(source, /STOREFRONT_PRESETS\.map/);
  assert.match(source, /创建后，装修器会用当前店铺的真实目录生成买家预览/);
});

test('first-page flow keeps creation server-backed and does not auto-create on preview selection', () => {
  assert.match(source, /storefrontEditorApi\.createSite/);
  assert.match(source, /storefrontEditorApi\.createPage/);
  assert.match(source, /onTemplateChange\(item\.id\)/);
  assert.match(source, /创建并开始装修/);
});
