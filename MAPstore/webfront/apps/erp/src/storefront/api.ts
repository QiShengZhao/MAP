import { ApiClientError } from "@shop/shared";
import type { ModuleDefinition, StorefrontModule } from "./editor-state";

export type ErpClient = {
  get<T>(path: string, query?: Record<string, unknown>): Promise<T>;
  post<T>(path: string, body?: unknown): Promise<T>;
  put<T>(path: string, body?: unknown): Promise<T>;
  del<T>(path: string): Promise<T>;
};

export type StorefrontTemplate = "product_grid" | "brand" | "campaign";
export type ScheduleStatus = "scheduled" | "executed" | "conflict" | "cancelled";
export interface StorefrontSchedule {
  schedule_id: string; page_id: string; release_revision: number;
  expected_published_revision: number; publish_at: string; status: ScheduleStatus;
  created_by: string; created_at: string; executed_at: string | null;
  cancelled_by: string | null; cancelled_at: string | null; conflict_reason: string;
  parent_schedule_id: string | null; restore_schedule_ids: string[];
  relationship: "restore" | "publication_with_restore" | "unlinked";
  relationship_note: string | null; can_cancel: boolean; status_reason: string;
}
export interface StorefrontPage { id: string; site_id: string; slug: string; title: string; status: string; draft_revision: number; published_revision: number | null; }
export interface StorefrontDraft { revision: number; schema_version: 1; template: StorefrontTemplate; modules: StorefrontModule[]; migration_required?: boolean; }
export interface StorefrontRelease { revision: number; published_at?: string; label?: string; kind?: string; published_by?: string | null; source_draft_revision?: number; source_release_revision?: number | null; }
export interface StorefrontReleaseDiffChange { kind: string; module_id?: string; field?: string; before?: string; after?: string; message: string; }
export interface StorefrontReleaseDiff { base_release: StorefrontRelease; release: StorefrontRelease; summary: { template_changed: boolean; modules_added: number; modules_removed: number; modules_changed: number; modules_reordered: number; }; changes: StorefrontReleaseDiffChange[]; }
export interface StorefrontPublicationEvent { event_type: string; occurred_at: string | null; actor_id: string | null; actor_type: "user" | "system"; release_revision?: number; release_kind?: string; schedule_id?: string; message: string; }
export interface StorefrontWorkspace { page_id: string; context: Record<string, unknown>; draft: StorefrontDraft; published_revision: number | null; latest_release?: StorefrontRelease | null; module_registry: ModuleDefinition[]; templates: StorefrontTemplate[]; schema_version: 1; }
export interface StorefrontPreview { preview_id: string; token: string; expires_at: string; source_revision: number; frame_url: string; data_url: string; }
export type StorefrontScheduleInput = { draft_revision: number; release_revision?: never; expected_published_revision: number | null; publish_at: string; restore_at?: string; restore_release_revision?: number } | { release_revision: number; draft_revision?: never; expected_published_revision: number | null; publish_at: string; restore_at?: string; restore_release_revision?: number };
type StorefrontScheduleResponse = { schedule?: { id: string; publish_at: string }; schedule_id?: string; publish_at?: string };

export class StorefrontConflictError extends Error {
  constructor(public readonly server: StorefrontWorkspace) { super("The storefront draft changed on the server."); }
}

export class StorefrontRestoreConflictError extends Error {
  constructor(public readonly server: StorefrontWorkspace, public readonly requestedRevision: number) {
    super("The storefront published revision changed on the server.");
  }
}

const prefix = "/v1/erp/storefront/pages";
const pagePath = (pageId: string) => `${prefix}/${encodeURIComponent(pageId)}`;

type StorefrontRegistryResponse = Record<string, { fields?: unknown }> | ModuleDefinition[];
type StorefrontWorkspaceResponse = Omit<StorefrontWorkspace, "module_registry"> & { module_registry: StorefrontRegistryResponse };
type StorefrontReleaseResponse = Omit<StorefrontRelease, "revision"> & { revision?: number; release_revision?: number };

const moduleLabels: Record<string, string> = {
  hero: "主视觉",
  grid: "商品网格",
  collection: "商品集合",
  rich_text: "富文本",
};

const numberFields = new Set(["columns", "limit"]);

function normalizeModuleRegistry(registry: StorefrontRegistryResponse): ModuleDefinition[] {
  if (Array.isArray(registry)) return registry;
  return Object.entries(registry ?? {}).map(([type, raw]) => {
    const fields = Array.isArray(raw?.fields) ? raw.fields.filter((field): field is string => typeof field === "string") : [];
    return {
      type,
      label: moduleLabels[type] ?? type,
      default_config: Object.fromEntries(fields.map((field) => [field, numberFields.has(field) ? (field === "columns" ? 4 : 12) : ""])),
      schema: { properties: Object.fromEntries(fields.map((field) => [field, { title: field, type: numberFields.has(field) ? "number" : "string" }])) },
    };
  });
}

function normalizeWorkspace(workspace: StorefrontWorkspaceResponse): StorefrontWorkspace {
  return { ...workspace, module_registry: normalizeModuleRegistry(workspace.module_registry) };
}

function normalizeRelease(release: StorefrontReleaseResponse): StorefrontRelease {
  const revision = release.revision ?? release.release_revision;
  if (typeof revision !== "number") throw new Error("Storefront release response is missing its revision.");
  return { ...release, revision };
}

export const storefrontEditorApi = {
  schedules: (api: ErpClient, pageId: string, query: { offset?: number; limit?: number; status?: ScheduleStatus | "" } = {}) =>
    api.get<{ schedules: StorefrontSchedule[]; total: number; offset: number; limit: number }>(`${pagePath(pageId)}/schedules`, query),
  cancelSchedule: (api: ErpClient, pageId: string, scheduleId: string) =>
    api.post<{ schedule_id: string; status: "cancelled"; cancelled_schedule_ids: string[]; cancelled_at: string; cancelled_by: string; published_unchanged: true }>(`${pagePath(pageId)}/schedules/${encodeURIComponent(scheduleId)}/cancel`),
  pages: (api: ErpClient) => api.get<{ site: { id: string; name: string; code: string } | null; pages: StorefrontPage[] }>(prefix),
  createSite: (api: ErpClient, body: { code: string; name: string }) => api.post<{ site: { id: string; code: string; name: string; status: "published"; is_default: boolean } }>("/v1/erp/storefront/sites", body),
  createPage: (api: ErpClient, body: { site_id: string; slug: string; title: string; template: StorefrontTemplate }) => api.post<{ page: StorefrontPage }>(prefix, body),
  workspace: async (api: ErpClient, pageId: string) => normalizeWorkspace(await api.get<StorefrontWorkspaceResponse>(`${pagePath(pageId)}/workspace`)),
  saveDraft: async (api: ErpClient, pageId: string, draft: StorefrontDraft) => {
    try {
      return await api.put<{ draft: StorefrontDraft }>(`${pagePath(pageId)}/draft`, { base_revision: draft.revision, schema_version: draft.schema_version, template: draft.template, modules: draft.modules });
    } catch (error) {
      if (error instanceof ApiClientError && error.status === 409) throw new StorefrontConflictError(await storefrontEditorApi.workspace(api, pageId));
      throw error;
    }
  },
  preview: (api: ErpClient, pageId: string, draftRevision: number) => api.post<StorefrontPreview>(`${pagePath(pageId)}/preview`, { draft_revision: draftRevision, ttl_seconds: 900 }),
  revokePreview: (api: ErpClient, pageId: string, previewId: string) => api.del<{ ok: boolean }>(`${pagePath(pageId)}/previews/${encodeURIComponent(previewId)}`),
  publish: (api: ErpClient, pageId: string, draftRevision: number, expectedPublishedRevision: number | null) => api.post<{ published_revision: number; release: StorefrontRelease }>(`${pagePath(pageId)}/publish`, { draft_revision: draftRevision, expected_published_revision: expectedPublishedRevision }),
  releases: async (api: ErpClient, pageId: string) => {
    const response = await api.get<{ releases: StorefrontReleaseResponse[] }>(`${pagePath(pageId)}/releases`);
    return { ...response, releases: response.releases.map(normalizeRelease) };
  },
  releaseDiff: (api: ErpClient, pageId: string, releaseRevision: number, baseReleaseRevision?: number) =>
    api.get<StorefrontReleaseDiff>(`${pagePath(pageId)}/releases/${encodeURIComponent(String(releaseRevision))}/diff`, baseReleaseRevision ? { base_release_revision: baseReleaseRevision } : undefined),
  publicationLog: (api: ErpClient, pageId: string) =>
    api.get<{ events: StorefrontPublicationEvent[]; total: number }>(`${pagePath(pageId)}/publication-log`, { limit: 100 }),
  restore: async (api: ErpClient, pageId: string, releaseRevision: number, expectedPublishedRevision: number | null) => {
    try {
      return await api.post<{ published_revision: number; release: StorefrontRelease }>(`${pagePath(pageId)}/restore`, { release_revision: releaseRevision, expected_published_revision: expectedPublishedRevision });
    } catch (error) {
      if (error instanceof ApiClientError && error.status === 409) {
        throw new StorefrontRestoreConflictError(await storefrontEditorApi.workspace(api, pageId), releaseRevision);
      }
      throw error;
    }
  },
  schedule: async (api: ErpClient, pageId: string, input: StorefrontScheduleInput) => {
    const response = await api.post<StorefrontScheduleResponse>(`${pagePath(pageId)}/schedule`, input);
    if (response.schedule) return { schedule: response.schedule };
    if (typeof response.schedule_id === "string" && typeof response.publish_at === "string") return { schedule: { id: response.schedule_id, publish_at: response.publish_at } };
    throw new Error("Storefront schedule response is missing its identifier or publish time.");
  },
};
