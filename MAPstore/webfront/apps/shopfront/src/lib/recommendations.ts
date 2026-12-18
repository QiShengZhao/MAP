import type { Category, Product } from "../api/types";
import { isStoreProduct } from "./product-seller.ts";

function belongsToStore(p: Product) {
  return !!p.seller?.store_slug?.trim() && isStoreProduct(p);
}

/** Rank the existing public shelves locally. Newest views come first in history.
 * Exact category matches outrank the broader department. Repeated interests
 * contribute cumulatively, and a similar price breaks ties in the same currency. */
export function recommendProducts(history: Product[], candidates: Product[], categories: Category[], cartIds: string[]) {
  const recent = history.filter(p => belongsToStore(p) && p.category_id && p.currency);
  if (!recent.length) return [];
  const excluded = new Set([...cartIds, ...history.map(p => p.id)]);
  const parents = new Map(categories.map(c => [c.id, c.parent_id || c.id]));
  const ranked = [];
  for (const item of candidates) {
    if (!item.id || excluded.has(item.id) || !belongsToStore(item) || !item.category_id ||
        item.in_stock !== true || (item.stock != null && item.stock <= 0) || item.purchase_limit === 0) continue;
    const department = parents.get(item.category_id);
    let exact = 0, related = 0, distance = Infinity;
    for (const [index, seen] of recent.entries()) {
      if (item.currency !== seen.currency) continue;
      const weight = 1 + (recent.length - index) / recent.length;
      if (item.category_id === seen.category_id) exact += weight;
      else if (department && department === parents.get(seen.category_id!)) related += weight;
      else continue;
      distance = Math.min(distance, Math.abs(item.price_cents - seen.price_cents));
    }
    if (!exact && !related) continue;
    excluded.add(item.id);
    ranked.push({ item, exact, related, distance });
  }
  return ranked.sort((a, b) => b.exact - a.exact || b.related - a.related || a.distance - b.distance)
    .slice(0, 6).map(row => row.item);
}
