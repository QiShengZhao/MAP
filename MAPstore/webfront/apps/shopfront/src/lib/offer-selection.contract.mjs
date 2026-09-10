import assert from 'node:assert/strict';
import { offerSelection } from './offer-selection.ts';
const variants=[{id:'out',in_stock:false},{id:'available',in_stock:true}];
assert.equal(offerSelection(variants,'').variant.id,'available');
assert.equal(offerSelection(variants,'out').variant.id,'out');
assert.deepEqual(offerSelection(variants,'removed'),{variant:undefined,unavailable:true});
assert.equal(offerSelection([],'removed').unavailable,true);
assert.equal(offerSelection([],'').unavailable,false);
console.log('exact offer SKU selection: no silent substitution passed');
