import test from 'node:test';
import assert from 'node:assert/strict';
import { accessSync } from 'node:fs';
import { STOREFRONT_ARTWORK } from './artwork-library.ts';

test('each offered image has a real editor preview and buyer delivery asset', () => {
  assert.equal(new Set(STOREFRONT_ARTWORK.map(asset => asset.id)).size, STOREFRONT_ARTWORK.length);
  for (const asset of STOREFRONT_ARTWORK) {
    assert.match(asset.src, /^\/store\/images\/marketplace\/[a-z0-9-]+\.jpg$/);
    accessSync(new URL(asset.preview));
    accessSync(new URL(`../../../shopfront/public${asset.src.slice('/store'.length)}`, import.meta.url));
    assert.ok(asset.title && asset.description);
  }
});
