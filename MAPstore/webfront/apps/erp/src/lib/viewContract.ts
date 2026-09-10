/**
 * Shared Phase 4D contract for incremental list/detail migrations.
 * It deliberately contains no business-page claim: consumers opt in one
 * surface at a time and can continue using the existing route/query API.
 */
export type ErpViewMode = "list" | "detail";

export interface ErpSavedView {
  id: string;
  scope: string;
  name: string;
  filters: Record<string, unknown>;
  columns: string[];
  sort: Array<Record<string, unknown>>;
  updatedAt: string;
}

export interface ErpListDetailContract {
  mode: ErpViewMode;
  selectedId?: string;
  savedViewId?: string;
}

export const ERP_VIEW_STORAGE_PREFIX = "map.erp.saved-view.";

export function viewStorageKey(scope: string): string {
  return `${ERP_VIEW_STORAGE_PREFIX}${scope}`;
}

export function parseSavedViews(raw: string | null): ErpSavedView[] {
  if (!raw) return [];
  try {
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed.filter((view): view is ErpSavedView => {
      if (!view || typeof view !== "object") return false;
      const candidate = view as Partial<ErpSavedView>;
      return typeof candidate.id === "string" && typeof candidate.name === "string" && typeof candidate.scope === "string" && Array.isArray(candidate.columns) && typeof candidate.filters === "object" && candidate.filters !== null && Array.isArray(candidate.sort);
    });
  } catch {
    return [];
  }
}
