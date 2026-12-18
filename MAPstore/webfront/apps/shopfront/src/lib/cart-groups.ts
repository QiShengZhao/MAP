import type { CartItem } from "../api/types";
import type { PendingCheckoutItem } from "../state/pendingCheckout";

import { isStoreShop } from "./single-store.ts";

const normalizedShop = (shop?: string) => isStoreShop(shop) ? "" : shop;
export const cartGroupKey = (shop: string | undefined, currency: string) => JSON.stringify([normalizedShop(shop), currency]);
export const cartLineKey = (item: Pick<CartItem, "shop" | "currency" | "productId" | "variant_id" | "cart_revision">) =>
  JSON.stringify([normalizedShop(item.shop), item.currency, item.productId, item.variant_id || "", ...(item.cart_revision ? [item.cart_revision] : [])]);
export const checkoutPath = (shop: string | undefined, currency: string) =>
  `/checkout?group=${encodeURIComponent(cartGroupKey(shop, currency))}`;
export const cartQuantity = (qty: number) => Number.isFinite(qty) ? Math.max(1, Math.min(99, Math.floor(qty))) : 1;
export interface CartGroup {
  key: string; shop: string; currency: string; items: CartItem[]; subtotalCents: number;
}
export function groupCart(items: CartItem[]): CartGroup[] {
  const groups = new Map<string, CartGroup>();
  for (const item of items) {
    if (!isStoreShop(item.shop)) continue;
    const key = cartGroupKey("", item.currency);
    const group = groups.get(key) || { key, shop: "", currency: item.currency, items: [], subtotalCents: 0 };
    group.items.push(item);
    group.subtotalCents += item.price_cents * item.qty;
    groups.set(key, group);
  }
  return [...groups.values()];
}
/** Explicit stale/invalid selections never silently switch to a different shop. */
export function checkoutGroup(groups: CartGroup[], requested: string | null) {
  const eligible = groups.filter(group => isStoreShop(group.shop) && group.items.every(item => isStoreShop(item.shop)));
  return requested !== null ? eligible.find(group => group.key === requested) : eligible.length === 1 ? eligible[0] : undefined;
}
export function addCartItem(items: CartItem[], incoming: CartItem): CartItem[] {
  if (!isStoreShop(incoming.shop)) return items;
  const id = cartLineKey(incoming);
  const existing = items.find(item => item.id === id);
  const next = { ...incoming, id, shop: "",
    qty: cartQuantity((existing?.qty || 0) + incoming.qty) };
  return existing ? items.map(item => item.id === id ? next : item) : [...items, next];
}
/** Migrate legacy IDs without dropping the saved basket; reject malformed rows. */
export function readCart(raw: string | null): CartItem[] {
  try {
    const rows: unknown = JSON.parse(raw || "[]");
    if (!Array.isArray(rows)) return [];
    return rows.reduce<CartItem[]>((items, row) => {
      if (!row || typeof row !== "object" || typeof row.productId !== "string" || !row.productId
        || typeof row.name !== "string" || !Number.isSafeInteger(row.price_cents) || row.price_cents < 0
        || typeof row.currency !== "string" || !/^[A-Z]{3}$/.test(row.currency)
        || !Number.isInteger(row.qty) || row.qty < 1
        || (row.shop !== undefined && typeof row.shop !== "string") || !isStoreShop(row.shop)
        || (row.variant_id !== undefined && typeof row.variant_id !== "string")) return items;
      const optional = (key: string) => typeof row[key] === "string" ? row[key] : undefined;
      const custom = row.customization && typeof row.customization === 'object' && !Array.isArray(row.customization)
        ? Object.fromEntries(Object.entries(row.customization).filter(([k,v])=>k.length<=40 && typeof v==='string' && v.length<=2000)) as Record<string,string> : undefined;
      return addCartItem(items, { id: "", productId: row.productId, name: row.name,
        customization: custom, cart_revision: optional('cart_revision'), sale_policy: row.sale_policy,
        price_cents: row.price_cents, currency: row.currency, qty: cartQuantity(row.qty),
        shop: "", variant_id: optional("variant_id"), slug: optional("slug"),
        image_url: optional("image_url"), variant_sku: optional("variant_sku"), variant_label: optional("variant_label"),
        content_source_token: optional("content_source_token") });
    }, []);
  } catch { return []; }
}
/** Only consume the paid snapshot. Other sellers, currencies and added quantity survive. */
export function consumePurchased(items: CartItem[], purchased: PendingCheckoutItem[]): CartItem[] {
  let remaining = items;
  for (const paid of purchased) {
    if (!isStoreShop(paid.shop)) continue;
    const matches = remaining.filter(item => isStoreShop(item.shop)
      && item.productId === paid.product_id && (item.variant_id || "") === (paid.variant_id || "")
      && (!paid.currency || item.currency === paid.currency)
      && (item.cart_revision || "") === (paid.cart_revision || ""));
    // Legacy envelopes have no currency: ambiguity must retain items, never guess.
    if (matches.length !== 1) continue;
    const id = matches[0].id;
    remaining = remaining.flatMap(item => item.id !== id ? [item] : item.qty > paid.qty ? [{ ...item, qty: item.qty - paid.qty }] : []);
  }
  return remaining;
}
