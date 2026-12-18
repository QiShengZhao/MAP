import { isStoreShop } from "../lib/single-store.ts";
import { otherStoreRows } from "../lib/store-history.ts";
import { useSyncExternalStore } from "react";

export const COMPARE_SCHEMA_VERSION = 1 as const;
export const MAX_COMPARE_ITEMS = 3;
const STORAGE_KEY = "mapshop_compare_v1";

export interface CompareRef {
  id: string;
  slug?: string;
  shop?: string;
}

export interface CompareState {
  version: typeof COMPARE_SCHEMA_VERSION;
  items: CompareRef[];
}

const emptyState = (): CompareState => ({ version: COMPARE_SCHEMA_VERSION, items: [] });

function validRef(value: unknown): value is CompareRef {
  return Boolean(value && typeof value === "object"
    && typeof (value as CompareRef).id === "string"
    && (value as CompareRef).id.length > 0
    && ((value as CompareRef).slug === undefined || typeof (value as CompareRef).slug === "string")
    && isStoreShop((value as CompareRef).shop));
}

export function readCompareState(raw: string | null | undefined): CompareState {
  if (!raw) return emptyState();
  try {
    const value = JSON.parse(raw) as Partial<CompareState>;
    if (value.version !== COMPARE_SCHEMA_VERSION || !Array.isArray(value.items)) return emptyState();
    const items = new Map<string, CompareRef>();
    for (const item of value.items) {
      if (validRef(item) && !items.has(item.id)) items.set(item.id, { id: item.id, slug: item.slug });
      if (items.size === MAX_COMPARE_ITEMS) break;
    }
    return { version: COMPARE_SCHEMA_VERSION, items: [...items.values()] };
  } catch {
    return emptyState();
  }
}

export function serializeCompareState(state: CompareState): string {
  return JSON.stringify({
    version: COMPARE_SCHEMA_VERSION,
    items: state.items.filter(validRef).slice(0, MAX_COMPARE_ITEMS),
  });
}

function load(): CompareState {
  try {
    return readCompareState(localStorage.getItem(STORAGE_KEY));
  } catch {
    return emptyState();
  }
}

let current = load();
const listeners = new Set<() => void>();

function emit() {
  listeners.forEach((listener) => listener());
}

function save(next: CompareState) {
  current = next;
  try {
    const legacy = otherStoreRows(STORAGE_KEY, "items");
    localStorage.setItem(STORAGE_KEY, JSON.stringify({ ...next, items: [...next.items, ...legacy] }));
  } catch { /* private mode */ }
  emit();
}

export const compareStore = {
  getSnapshot: () => current,
  subscribe(listener: () => void) {
    listeners.add(listener);
    return () => listeners.delete(listener);
  },
  add(ref: CompareRef): boolean {
    if (!validRef(ref)) return false;
    if (current.items.some((item) => item.id === ref.id)) return true;
    if (current.items.length >= MAX_COMPARE_ITEMS) return false;
    save({ version: COMPARE_SCHEMA_VERSION, items: [...current.items, { id: ref.id, slug: ref.slug }] });
    return true;
  },
  remove(ref: Pick<CompareRef, "id" | "shop">) {
    if (isStoreShop(ref.shop)) save({ version: COMPARE_SCHEMA_VERSION, items: current.items.filter(item => item.id !== ref.id) });
  },
  clear() {
    if (!current.items.length) return;
    save(emptyState());
  },
};

if (typeof window !== "undefined") {
  window.addEventListener("storage", (event) => {
    if (event.key !== STORAGE_KEY) return;
    current = readCompareState(event.newValue);
    emit();
  });
}

export function useCompare() {
  return useSyncExternalStore(compareStore.subscribe, compareStore.getSnapshot, compareStore.getSnapshot);
}

