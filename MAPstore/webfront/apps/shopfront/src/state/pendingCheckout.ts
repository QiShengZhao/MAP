import { isStoreShop } from "../lib/single-store.ts";
import { otherStoreRows } from "../lib/store-history.ts";
import { useSyncExternalStore } from "react";

/**
 * A hosted checkout can leave the storefront before the payment provider has
 * confirmed anything. Keep only enough references to resume verification and
 * retry the same idempotent request; all money, address and payment facts must
 * be fetched again from the shop API.
 */
export const PENDING_CHECKOUT_SCHEMA_VERSION = 2 as const;
const STORAGE_KEY = "mapshop_pending_checkout_v2";
const EMPTY = { version: PENDING_CHECKOUT_SCHEMA_VERSION, idempotency_key: "", items: [] } as const;

export interface PendingCheckoutItem {
  cart_revision?: string;
  product_id: string;
  variant_id?: string;
  qty: number;
  shop?: string;
  /** Group identity only; amounts remain server-owned. Optional for legacy envelopes. */
  currency?: string;
}

export interface PendingCheckout {
  version: typeof PENDING_CHECKOUT_SCHEMA_VERSION;
  idempotency_key: string;
  order_no?: string;
  /** Destination changes invalidate a hosted payment attempt; this is not an address. */
  destination_country: string;
  items: PendingCheckoutItem[];
}

export type PendingVerificationState = "checking" | "pending" | "unknown" | "no_access" | "confirmed";

/** The guest lookup contract names the server order state `order_status`.
 * Member order lists use `status`; normalize both without treating an absent
 * value as payment confirmation. */
export function normalizePendingOrderStatus(order: unknown): string {
  if (!order || typeof order !== "object") return "";
  const value = order as Record<string, unknown>;
  if (typeof value.order_status === "string") return value.order_status;
  return typeof value.status === "string" ? value.status : "";
}

export function pendingVerificationState(input: {
  hasOrder: boolean;
  isLoading: boolean;
  isFetching: boolean;
  isError: boolean;
  confirmed: boolean;
  timedOut: boolean;
}): PendingVerificationState {
  if (input.confirmed) return "confirmed";
  if ((input.isLoading || input.isFetching) && !input.timedOut) return "checking";
  if (input.timedOut || input.isError) return "unknown";
  if (input.hasOrder) return "pending";
  return "no_access";
}

/** Stable, non-PII identity for deciding whether a saved checkout belongs to this cart. */
export function checkoutIntentFingerprint(items: PendingCheckoutItem[]): string {
  return items.map((item) => ({
    product_id: item.product_id,
    variant_id: item.variant_id || "",
    ...(item.cart_revision ? {cart_revision: item.cart_revision} : {}),
    qty: item.qty,
    shop: isStoreShop(item.shop) ? "" : item.shop,
    ...(item.currency ? { currency: item.currency } : {}),
  })).map((item) => JSON.stringify(item)).sort().join("|");
}

function empty(): PendingCheckout {
  return { version: EMPTY.version, idempotency_key: "", destination_country: "", items: [] };
}

function validItem(value: unknown): value is PendingCheckoutItem {
  if (!value || typeof value !== "object") return false;
  const item = value as Record<string, unknown>;
  return typeof item.product_id === "string" && item.product_id.length > 0
    && item.product_id.length <= 256
    && (item.variant_id === undefined || (typeof item.variant_id === "string" && item.variant_id.length <= 256))
    && (item.cart_revision === undefined || (typeof item.cart_revision === "string" && item.cart_revision.length <= 64))
    && Number.isInteger(item.qty) && Number(item.qty) > 0 && Number(item.qty) <= 99
    && (item.currency === undefined || (typeof item.currency === "string" && /^[A-Z]{3}$/.test(item.currency)))
    && (item.shop === undefined || (typeof item.shop === "string" && isStoreShop(item.shop)));
}

/** Parse untrusted storage fail-closed and discard unknown fields. */
export function readPendingCheckout(raw: string | null): PendingCheckout {
  if (!raw) return empty();
  try {
    const value = JSON.parse(raw) as Record<string, unknown>;
    if (value?.version !== PENDING_CHECKOUT_SCHEMA_VERSION
      || typeof value.idempotency_key !== "string"
      || value.idempotency_key.length < 1
      || value.idempotency_key.length > 256
      || typeof value.destination_country !== "string"
      || !/^[A-Z]{2}$/.test(value.destination_country)
      || !Array.isArray(value.items)
      || value.items.length < 1
      || value.items.length > 50
      || !value.items.every(validItem)) return empty();
    const result: PendingCheckout = {
      version: PENDING_CHECKOUT_SCHEMA_VERSION,
      idempotency_key: value.idempotency_key,
      destination_country: value.destination_country,
      items: value.items.map((item) => {
        const source = item as PendingCheckoutItem;
        return {
          product_id: source.product_id,
          ...(source.cart_revision ? {cart_revision: source.cart_revision} : {}),
          ...(source.variant_id ? { variant_id: source.variant_id } : {}),
          qty: source.qty,
          ...(source.currency ? { currency: source.currency } : {}),
        };
      }),
    };
    if (typeof value.order_no === "string" && value.order_no.length > 0 && value.order_no.length <= 128) result.order_no = value.order_no;
    return result;
  } catch {
    return empty();
  }
}

/** Serialize an allow-listed envelope, never the caller's object wholesale. */
export function serializePendingCheckout(value: PendingCheckout): string {
  const parsed = readPendingCheckout(JSON.stringify(value));
  return JSON.stringify(parsed);
}

// Leave a previous store's entire payment attempt untouched, including mixed snapshots.
function storageKey() {
  return otherStoreRows(STORAGE_KEY, "items").length ? STORAGE_KEY + ":platform" : STORAGE_KEY;
}

let current: PendingCheckout = empty();
try { current = readPendingCheckout(localStorage.getItem(storageKey())); } catch { /* SSR/private storage */ }
const listeners = new Set<() => void>();
const emit = () => listeners.forEach((listener) => listener());

function persist(value: PendingCheckout) {
  current = value;
  try {
    if (value.idempotency_key) localStorage.setItem(storageKey(), serializePendingCheckout(value));
    else localStorage.removeItem(storageKey());
  } catch { /* in-memory fallback still protects the current tab */ }
  emit();
}

export const pendingCheckoutStore = {
  get(): PendingCheckout { return current; },
  subscribe(listener: () => void) {
    listeners.add(listener);
    return () => listeners.delete(listener);
  },
  save(value: PendingCheckout) {
    const pending = readPendingCheckout(JSON.stringify(value));
    if (pending.idempotency_key) persist(pending);
  },
  update(orderNo: string) {
    if (!current.idempotency_key) return;
    persist(readPendingCheckout(JSON.stringify({ ...current, order_no: orderNo })));
  },
  clear() { persist(empty()); },
};

export function usePendingCheckout() {
  return useSyncExternalStore(pendingCheckoutStore.subscribe, pendingCheckoutStore.get, pendingCheckoutStore.get);
}
