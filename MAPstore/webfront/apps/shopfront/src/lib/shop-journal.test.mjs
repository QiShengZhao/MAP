import test from 'node:test';
import assert from 'node:assert/strict';
import { journalPageOffset, shopJournalPath } from './shop-journal.ts';

test('merchant identity is retained even for matching article slugs', () => {
  assert.equal(shopJournalPath('merchant-a', 'same'), '/shop/merchant-a/journal/same');
  assert.notEqual(shopJournalPath('merchant-a', 'same'), shopJournalPath('merchant-b', 'same'));
});
test('route segments are encoded independently', () => {
  assert.equal(shopJournalPath('a/b', 'x?y'), '/shop/a%2Fb/journal/x%3Fy');
});
test('pagination maps to actual backend offsets', () => {
  assert.equal(journalPageOffset('1'), 0);
  assert.equal(journalPageOffset('2'), 12);
  assert.equal(journalPageOffset('3'), 24);
});
test('malformed pagination returns the first page', () => {
  for (const page of [null, '0', '-1', '1.5', 'bad', 'Infinity', '100001']) assert.equal(journalPageOffset(page), 0);
});
