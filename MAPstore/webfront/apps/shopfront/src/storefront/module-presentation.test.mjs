import test from 'node:test';
import assert from 'node:assert/strict';
import { heroPresentation, richTextBody, safeStorefrontUrl, gridColumnClass } from './module-presentation.ts';
test('current ERP hero fields are rendered rather than legacy aliases', () => {
  const hero = heroPresentation({ title: 'Store', subtitle: 'Real subtitle', body: 'Old', image_url: '/store/image.jpg', cta_url: '/shop/acme', link_url: '/old' });
  assert.equal(hero.subtitle, 'Real subtitle');
  assert.equal(hero.href, '/shop/acme');
  assert.equal(hero.image, '/store/image.jpg');
});
test('explicit current empty fields do not revive old content', () => {
  assert.equal(heroPresentation({ subtitle: '', body: 'Old', cta_url: '', link_url: '/old' }).subtitle, '');
  assert.equal(heroPresentation({ cta_url: '', link_url: '/old' }).href, '');
  assert.equal(richTextBody({ text: '', body: 'Old' }), '');
});
test('rich text uses actual schema with backwards compatibility', () => {
  assert.equal(richTextBody({ text: 'Actual\ntext' }), 'Actual\ntext');
  assert.equal(richTextBody({ body: 'Legacy' }), 'Legacy');
});
test('links reject executable and ambiguous URL forms', () => {
  for (const url of ['javascript:alert(1)', 'data:text/html,hello', '//evil.example', '/\\evil.example', 'https://user:pass@example.com', 'https://example.com/\nfoo']) assert.equal(safeStorefrontUrl(url), '');
  assert.equal(safeStorefrontUrl('https://example.com/path'), 'https://example.com/path');
  assert.equal(safeStorefrontUrl('/shop/acme'), '/shop/acme');
});
test('grid column choices map to explicit responsive classes', () => {
  assert.equal(gridColumnClass(1), 'grid-cols-1');
  assert.match(gridColumnClass(6), /lg:grid-cols-6/);
  assert.equal(gridColumnClass(99), gridColumnClass(4));
});
