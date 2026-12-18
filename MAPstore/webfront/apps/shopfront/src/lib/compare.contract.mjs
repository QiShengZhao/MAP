/* Run with: node --experimental-strip-types src/lib/compare.contract.mjs */
import { compareStore, readCompareState, serializeCompareState, COMPARE_SCHEMA_VERSION, MAX_COMPARE_ITEMS } from "../state/compare.ts";

const valid = readCompareState(JSON.stringify({
  version: COMPARE_SCHEMA_VERSION,
  items: [
    { id: "p-1", slug: "one", shop: "" },
    { id: "p-2", slug: "two", shop: "seller" },
  ],
}));
if (valid.items.length !== 1 || valid.items[0].id !== "p-1") throw new Error("comparison must exclude foreign rows");
if (compareStore.add({id:"p-2", shop:"foreign"})) throw new Error("cannot add a foreign comparison item");
const aliases = readCompareState(JSON.stringify({ version: 1, items: [
  {id:"ignored",shop:"other"}, {id:"p",shop:"platform"}, {id:"p",shop:"self"}, {id:"q"}, {id:"r"},
]}));
if (aliases.items.map(item => item.id).join(",") !== "p,q,r") throw new Error("hidden and duplicate rows cannot consume visible slots");

const oversized = readCompareState(JSON.stringify({
  version: COMPARE_SCHEMA_VERSION,
  items: Array.from({ length: MAX_COMPARE_ITEMS + 2 }, (_, i) => ({ id: `p-${i}` })),
}));
if (oversized.items.length !== MAX_COMPARE_ITEMS) throw new Error("compare state must cap the workspace size");

if (readCompareState(JSON.stringify({ version: 999, items: [{ id: "bad" }] })).items.length !== 0) {
  throw new Error("unknown compare schema must fail closed");
}
const roundTrip = JSON.parse(serializeCompareState(valid));
if (roundTrip.version !== COMPARE_SCHEMA_VERSION || roundTrip.items.length !== valid.items.length) {
  throw new Error("compare state serialization lost schema or items");
}

const foreign = {id:"past", shop:"prior-shop"};
let cached = JSON.stringify({version:1, items:[foreign]});
globalThis.localStorage = {getItem: () => cached, setItem: (_, value) => { cached = value; }};
compareStore.add({id:"local"});
compareStore.remove({id:"local", shop:"prior-shop"});
if (readCompareState(cached).items[0]?.id !== "local") throw new Error("foreign removal must not affect local items");
compareStore.clear();
if (readCompareState(cached).items.length || JSON.parse(cached).items[0]?.id !== foreign.id) {
  throw new Error("clear only applies to this store's comparison items");
}
console.log("phase4C compare contract: ok");
