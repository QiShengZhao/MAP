import assert from 'node:assert/strict';
import { loadCartLabels } from './cart-labels.ts';
const items = [
 {id:'a1',productId:'p',shop:'platform',variant_id:'v1',price_cents:99,qty:2},
 {id:'a2',productId:'p',shop:'platform',variant_id:'v2',price_cents:129,qty:1},
 {id:'b',productId:'p',shop:'b',variant_id:'v1',price_cents:7,qty:8},
 {id:'bad',productId:'missing',name:'Keep this',shop:'platform'},
];
const original=JSON.stringify(items);let calls=0;
const labels=await loadCartLabels(items,async(id,shop)=>{
 calls++;if(id==='missing')throw Error('offline');
 return {id,name:shop==='platform'?'中文商品':'日本語商品',variants:[{id:'v1',label:'一'},{id:'v2',label:'二'}]};
});
assert.equal(calls,2);assert.equal(JSON.stringify(items),original);
assert.deepEqual(labels,{a1:{name:'中文商品',variant_label:'一'},a2:{name:'中文商品',variant_label:'二'}});
let active=0,peak=0;
await loadCartLabels(Array.from({length:25},(_,i)=>({id:String(i),productId:String(i)})),async id=>{
 active++;peak=Math.max(peak,active);await new Promise(r=>setTimeout(r,2));active--;return{id,name:id};
});
assert.equal(peak,6);
assert.deepEqual(await loadCartLabels([items[0]],async()=>({id:'wrong',name:'Wrong'})),{});
assert.deepEqual(await loadCartLabels([items[0]],async()=>({id:'p',name:'Wrong',seller:{store_slug:'other'}})),{});
console.log('Cart translation: seller/SKU isolation, deduplication, fallback, immutability and concurrency passed.');
