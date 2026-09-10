import assert from 'node:assert/strict';
import { productShop } from './product-seller.ts';
const item = { id: 'same-id', seller: { store_slug: 'merchant-a' } };
assert.equal(productShop(item), 'merchant-a');
assert.equal(productShop(item, 'merchant-b'), 'merchant-b');
assert.equal(productShop(item, ''), '');
assert.equal(productShop({ seller: { store_slug: 'platform' } }), '');
assert.equal(productShop({}, 'self'), '');
assert.equal(productShop({}), '');
console.log('product seller identity: inferred seller, explicit override and platform normalization passed');

