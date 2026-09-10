/**
 * Small, deterministic intent adapter for the storefront.
 *
 * This is deliberately not an AI or recommendation service. It only makes
 * obvious phrases editable in the UI while the submitted query continues to
 * use the real /v1/shop/products?q=... contract. Keeping this pure makes the
 * behaviour testable and safe to use when the prediction API is unavailable.
 */

export type DiscoveryConditionKind = "budget" | "occasion" | "audience";

export interface DiscoveryCondition {
  id: string;
  kind: DiscoveryConditionKind;
  raw: string;
  value: string;
}

export interface DiscoveryIntent {
  raw: string;
  conditions: DiscoveryCondition[];
  /** The value sent to the catalog search API remains the original query. */
  catalogQuery: string;
}

const CONDITION_WORDS = new Set([
  "gift", "present", "housewarming", "birthday", "wedding", "anniversary",
  "everyday", "travel", "office", "home", "mom", "mother", "dad", "father",
  "kids", "children", "friend", "partner",
]);

function condition(kind: DiscoveryConditionKind, raw: string, value: string): DiscoveryCondition {
  const cleanRaw = raw.trim();
  return { id: `${kind}:${cleanRaw.toLocaleLowerCase()}`, kind, raw: cleanRaw, value: value.trim() };
}

/** Parse only high-confidence, human-readable constraints; unknown text is untouched. */
export function parseDiscoveryIntent(query: string): DiscoveryIntent {
  const raw = query.trim();
  if (!raw) return { raw, conditions: [], catalogQuery: raw };

  const conditions: DiscoveryCondition[] = [];
  const budget = raw.match(/\b(?:under|below|less than|up to)\s*([$€£¥])?\s*([\d,.]+)\b/i);
  if (budget) {
    conditions.push(condition("budget", budget[0], `${budget[1] || ""}${budget[2]}`));
  }

  const occasion = ["housewarming", "birthday", "wedding", "anniversary", "everyday", "travel", "office", "home", "gift", "present"]
    .find((word) => new RegExp(`\\b${word}\\b`, "i").test(raw));
  if (occasion) conditions.push(condition("occasion", occasion, occasion));

  const audience = raw.match(/\bfor\s+(?:my\s+)?(mom|mother|dad|father|kids|children|friend|partner)\b/i);
  if (audience) conditions.push(condition("audience", audience[0], audience[1]));

  // A query can include one word twice; present one chip per distinct phrase.
  const unique = conditions.filter((item, index, list) => list.findIndex((other) => other.id === item.id) === index);
  return { raw, conditions: unique, catalogQuery: raw };
}

function escapeRegExp(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

export function removeDiscoveryCondition(query: string, item: DiscoveryCondition): string {
  return query
    .replace(new RegExp(escapeRegExp(item.raw), "i"), " ")
    .replace(/\s{2,}/g, " ")
    .replace(/\s+([,.!?])/g, "$1")
    .trim();
}

export function restoreDiscoveryCondition(query: string, item: DiscoveryCondition): string {
  return `${query.trim()} ${item.raw}`.trim();
}

/** Kept exported for the lightweight contract test; avoids parser drift. */
export function isRecognizedIntentWord(word: string): boolean {
  return CONDITION_WORDS.has(word.trim().toLocaleLowerCase());
}
