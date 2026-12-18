import { isStoreShop } from "../lib/single-store.ts";
import { otherStoreRows } from "../lib/store-history.ts";
import { useSyncExternalStore } from "react";
export interface RecentProduct { id: string; shop?: string }
export interface SavedSearch { id?: string; query: string; search: string; updated_at?: string }
export interface ShoppingState { version: 1; country: string; recent: RecentProduct[]; searches: SavedSearch[] }
const KEY = "mapshop_shopping_v1";
const empty = (): ShoppingState => ({ version: 1, country: "", recent: [], searches: [] });
export function normalizeSavedSearch(search: string, destination = "") {
  const params = new URLSearchParams(search);
  const safe = new URLSearchParams();
  const q = params.get("q")?.trim().slice(0, 128);
  if (q) safe.set("q", q);
  for (const key of ["sort", "category", "brand", "attribute_key", "attribute_value"]) {
    const value = params.get(key)?.trim();
    if (value && (key !== "sort" || ["new", "rating", "price_asc", "price_desc"].includes(value)) && (key !== "attribute_key" && key !== "attribute_value" || params.get("attribute_key") && params.get("attribute_value"))) safe.set(key, value.slice(0, key === "attribute_key" ? 64 : 128));
  }
  const currency = params.get("currency")?.toUpperCase();
  if (currency && /^[A-Z]{3}$/.test(currency)) safe.set("currency", currency);
  if (params.get("in_stock") === "true") safe.set("in_stock", "true");
  if (/^[1-5]$/.test(params.get("min_rating") || "")) safe.set("min_rating", params.get("min_rating")!);
  for (const key of ["min_price_cents", "max_price_cents"]) {
    const value = params.get(key) || "";
    if (/^\d{1,10}$/.test(value) && Number(value) <= 2147483647) safe.set(key, value);
  }
  const country = (params.get("country") || destination).trim().toUpperCase();
  if (/^[A-Z]{2}$/.test(country)) safe.set("country", country);
  return safe.toString();
}
export function parseShoppingState(raw: string | null): ShoppingState {
  try {
    const data = JSON.parse(raw || "null");
    if (data?.version !== 1) return empty();
    const seen = new Set<string>();
    const recent: RecentProduct[] = [];
    for (const item of Array.isArray(data.recent) ? data.recent : []) {
      if (!item || typeof item.id !== "string" || !item.id || item.id.length > 128 || (item.shop !== undefined && typeof item.shop !== "string")) continue;
      if (!isStoreShop(item.shop)) continue;
      const key = item.id;
      if (seen.has(key)) continue;
      seen.add(key); recent.push({ id: item.id });
      if (recent.length === 12) break;
    }
    const searches: SavedSearch[] = [];
    for (const item of Array.isArray(data.searches) ? data.searches : []) {
      if (!item || typeof item.query !== "string" || !item.query.trim() || typeof item.search !== "string") continue;
      const search = normalizeSavedSearch(item.search);
      if (!new URLSearchParams(search).get("q")) continue;
      if (!searches.some(s => s.search === search)) searches.push({ query: item.query.slice(0, 300), search });
      if (searches.length === 12) break;
    }
    return { version: 1, country: typeof data.country === "string" && /^[A-Z]{2}$/.test(data.country) ? data.country : "", recent, searches };
  } catch { return empty(); }
}
let state: ShoppingState;
try { state = parseShoppingState(localStorage.getItem(KEY)); } catch { state = empty(); }
const listeners = new Set<() => void>();
function emit() { listeners.forEach(fn => fn()); }
function save(next: ShoppingState) {
  state = parseShoppingState(JSON.stringify(next));
  try {
    const legacy = otherStoreRows(KEY, "recent");
    localStorage.setItem(KEY, JSON.stringify({ ...state, recent: [...state.recent, ...legacy] }));
  } catch { /* Session remains usable when storage is blocked. */ }
  emit();
}
export const shoppingStore = {
  getSnapshot: () => state,
  subscribe(fn: () => void) { listeners.add(fn); return () => { listeners.delete(fn); }; },
  setCountry(country: string) { save({ ...state, country: country.trim().toUpperCase() }); },
  view(item: RecentProduct) {
    if (isStoreShop(item.shop)) save({ ...state, recent: [item, ...state.recent.filter(p => p.id !== item.id)] });
  },
  clearRecent() { save({ ...state, recent: [] }); },
  saveSearch(item: SavedSearch) { save({ ...state, searches: [item, ...state.searches.filter(s => s.search !== item.search)].slice(0, 12) }); },
  removeSearch(search: string) { save({ ...state, searches: state.searches.filter(s => s.search !== search) }); },
};
if (typeof window !== "undefined") window.addEventListener("storage", event => {
  if (event.key !== KEY && event.key !== null) return;
  state = parseShoppingState(event.key === null ? null : event.newValue); emit();
});
export function useShopping() { return useSyncExternalStore(shoppingStore.subscribe, shoppingStore.getSnapshot, shoppingStore.getSnapshot); }
