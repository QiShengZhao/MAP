/* Run with: node --experimental-strip-types src/lib/compare.contract.mjs */
import { readCompareState, serializeCompareState, COMPARE_SCHEMA_VERSION, MAX_COMPARE_ITEMS } from "../state/compare.ts";

const valid = readCompareState(JSON.stringify({
  version: COMPARE_SCHEMA_VERSION,
  items: [
    { id: "p-1", slug: "one", shop: "" },
    { id: "p-2", slug: "two", shop: "seller" },
  ],
}));
if (valid.items.length !== 2 || valid.items[1].shop !== "seller") throw new Error("valid compare state was not preserved");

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

console.log("phase4C compare contract: ok");
