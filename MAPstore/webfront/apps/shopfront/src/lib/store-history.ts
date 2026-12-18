import { isStoreShop } from "./single-store.ts";

/** Keep legacy rows in storage without letting them consume this store's visible slots. */
export function otherStoreRows(key: string, field?: "items" | "recent") {
  const raw = localStorage.getItem(key);
  if (!raw) return [];
  try {
    const data = JSON.parse(raw);
    const rows = field ? data?.[field] : data;
    return Array.isArray(rows) ? rows.filter(row => row && typeof row.shop === "string" && !isStoreShop(row.shop)) : [];
  } catch {
    return [];
  }
}
