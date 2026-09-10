/* Run with: node --experimental-strip-types src/lib/discovery.contract.mjs */
import {
  parseDiscoveryIntent,
  removeDiscoveryCondition,
  restoreDiscoveryCondition,
} from "./discovery.ts";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const intent = parseDiscoveryIntent("A thoughtful housewarming gift under $100 for my mom");
if (intent.catalogQuery !== intent.raw) throw new Error("catalog query must preserve the original text");
if (intent.conditions.length !== 3) throw new Error(`expected 3 conditions, got ${intent.conditions.length}`);

const budget = intent.conditions.find((condition) => condition.kind === "budget");
if (!budget) throw new Error("budget condition missing");
const withoutBudget = removeDiscoveryCondition(intent.raw, budget);
if (withoutBudget.includes("under $100")) throw new Error("condition removal did not remove budget phrase");
if (restoreDiscoveryCondition(withoutBudget, budget) !== `${withoutBudget} under $100`) {
  throw new Error("condition restore is not reversible");
}

const pagesSource = fs.readFileSync(path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../pages/shop.tsx"), "utf8");
const searchPageSource = pagesSource.slice(pagesSource.indexOf("export function SearchPage()"), pagesSource.indexOf("export function AccountPage()"));
const errorStateSource = pagesSource.slice(pagesSource.indexOf("function SearchErrorState"), pagesSource.indexOf("export function SearchPage()"));
if (!searchPageSource.includes("<SearchErrorState") || !errorStateSource.includes('data-status="error"') || !errorStateSource.includes('role="alert"')) {
  throw new Error("SearchPage must keep an actionable error state with role=alert");
}
if (searchPageSource.includes('<EmptyState title={t("common.loadError")}')) {
  throw new Error("SearchPage load errors must not use the empty-state component");
}

console.log("phase4B discovery contract: ok");
