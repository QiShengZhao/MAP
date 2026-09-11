import assert from 'node:assert/strict';
import test from 'node:test';
import { publishedPolicySections } from './shop-policy.ts';

const page = (modules) => ({ slug: 'returns', schema_version: 1, variant_id: '2', modules });
const body = (extra = {}) => ({ type: 'rich_text', config: { title: 'Returns', text: 'Actual merchant terms' }, ...extra });
test('renders the actual published body without interpreting HTML', () => {
  assert.deepEqual(publishedPolicySections(page([body({ config: { text: '<script>alert(1)</script>' } })]), 'US'),
    [{ key: 'policy-0', title: '', body: '<script>alert(1)</script>' }]);
});
test('rejects legacy CMS and non-release variants', () => {
  for (const patch of [{ schema_version: 0 }, { variant_id: 'experiment-a' }, { variant_id: '' }, { slug: 'shipping' }])
    assert.equal(publishedPolicySections({ ...page([body()]), ...patch }, 'US').length, 0);
});
test('does not show disabled, empty or non-policy modules', () => {
  assert.equal(publishedPolicySections(page([body({ visibility: { enabled: false } }), body({ config: { text: '  ' } }), body({ type: 'hero' })]), 'US').length, 0);
});
test('destination restrictions fail closed when destination is missing or different', () => {
  const snapshot = page([body({ visibility: { countries: ['US'] } })]);
  assert.equal(publishedPolicySections(snapshot, '').length, 0);
  assert.equal(publishedPolicySections(snapshot, 'DE').length, 0);
  assert.equal(publishedPolicySections(snapshot, 'us').length, 1);
});
test('unrestricted policy remains visible without a destination', () => {
  assert.equal(publishedPolicySections(page([body()]), '').length, 1);
});
test('preserves ordered distinct sections and rejects absent modules', () => {
  const sections = publishedPolicySections(page([body(), body()]), 'US');
  assert.equal(sections.length, 2);
  assert.notEqual(sections[0].key, sections[1].key);
  assert.deepEqual(publishedPolicySections(page(undefined), 'US'), []);
});
test('current ERP text takes precedence over legacy body', () => {
  const sections = publishedPolicySections(page([body({ config: { text: 'Current policy', body: 'Old policy' } })]), 'US');
  assert.equal(sections[0].body, 'Current policy');
});
test('legacy body is supported only when current text is absent', () => {
  assert.equal(publishedPolicySections(page([body({ config: { body: 'Legacy policy' } })]), 'US')[0].body, 'Legacy policy');
  assert.deepEqual(publishedPolicySections(page([body({ config: { text: ' ', body: 'Stale policy' } })]), 'US'), []);
});
