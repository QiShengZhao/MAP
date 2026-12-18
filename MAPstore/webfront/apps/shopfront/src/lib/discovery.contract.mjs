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
const enSource = fs.readFileSync(path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../i18n/en.ts"), "utf8");
const zhSource = fs.readFileSync(path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../i18n/zh-CN.ts"), "utf8");
const searchPageSource = pagesSource.slice(pagesSource.indexOf("export function SearchPage()"), pagesSource.indexOf("export function AccountPage()"));
const errorStateSource = pagesSource.slice(pagesSource.indexOf("function SearchErrorState"), pagesSource.indexOf("export function SearchPage()"));
if (!searchPageSource.includes("<SearchErrorState") || !errorStateSource.includes('data-status="error"') || !errorStateSource.includes('role="alert"')) {
  throw new Error("SearchPage must keep an actionable error state with role=alert");
}
if (searchPageSource.includes('<EmptyState title={t("common.loadError")}')) {
  throw new Error("SearchPage load errors must not use the empty-state component");
}
if (!searchPageSource.includes('data-search-region="results"') || !searchPageSource.includes('data-result-count={data?.total ?? 0}')) {
  throw new Error("SearchPage must expose the real result region and zero result count separately");
}
if (!searchPageSource.includes('data-search-region="recommendations"') || !searchPageSource.includes('showEvidence={false}') || !searchPageSource.includes('query=""')) {
  throw new Error("Recommendations must be visibly separate and must not reuse search evidence or tracking");
}
if (searchPageSource.includes('{ ...catalogParams(params), q: undefined')) {
  throw new Error("Recommendations must not retain the search page filters");
}
if (!searchPageSource.includes('data-search-state="empty"') || !searchPageSource.includes('data-search-state="suggestions"')) {
  throw new Error("Empty results and suggestions must remain distinguishable states");
}
for (const source of [searchPageSource, enSource, zhSource]) {
  if (source.includes("MAP AI SHOPPING") || source.includes("That is the end of these live suggestions.")) {
    throw new Error("Search recovery must not expose demo-style AI or suggestion-ending copy");
  }
}
for (const marker of [
  'search.scopeLabel',
  'search.scopeDescription',
  'search.recoveryActions',
  'search.clearFilters',
  'search.browseCategories',
  'search.catalogBrowseSub',
  'search.serverSuggestions',
]) {
  if (!searchPageSource.includes(marker) && !enSource.includes(marker)) throw new Error(`Search recovery copy/action missing: ${marker}`);
}
if (!searchPageSource.includes('onClick={clearSearchFilters}') || !searchPageSource.includes('to="/shop"') || searchPageSource.includes('/shops') || searchPageSource.includes('search.browseMerchants')) {
  throw new Error("Search recovery must expose filter and category actions without sending buyers to another store");
}

console.log("phase4B discovery contract: ok");
