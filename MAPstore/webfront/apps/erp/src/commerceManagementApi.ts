import type { ApiClient, AdminShop, AdminShopList } from "@shop/shared";

export interface CommerceUser {
  id: string; email: string; display_name: string; is_commerce_admin: boolean;
  disabled: boolean; tenants: Array<{ id: string; name: string; role: string; commerce_kind: "merchant" | "self_operated" }>;
}
export interface SelfStore { id: string; name: string; slug: string; commerce_kind: "self_operated" }
export interface ShopAuditEvent {
  id: string; tenant_id: string; actor_id: string; actor_kind: string; action: string;
  before: Record<string, unknown>; after: Record<string, unknown>; created_at: string;
}
export interface IdentityAuditEvent { id: string; actor_user_id: string; actor_tenant_id: string; action: string; resource_id: string; details: Record<string, unknown>; created_at: string }

/** Commerce gateway URLs; every human operation uses the Commerce session. */
export function commerceManagementApi(api: ApiClient) {
  return {
    listShops: (params: { status?: string; tenant_id?: string; page?: number; page_size?: number; keyword?: string }) => api.get<AdminShopList>("/v1/platform/shops", params),
    moderateShop: (shop: Pick<AdminShop, "tenant_id" | "version">, action: "approve" | "reject" | "suspend" | "resume") => api.post<AdminShop>(`/v1/platform/shops/${encodeURIComponent(shop.tenant_id)}/${action}`, { expected_version: shop.version }),
    updateShop: (shop: Pick<AdminShop, "tenant_id" | "version">, patch: { commission_rate_bps: number }) => api.put<AdminShop>(`/v1/platform/shops/${encodeURIComponent(shop.tenant_id)}`, { ...patch, expected_version: shop.version }),
    shopAudit: (tenantId: string) => api.get<{ events: ShopAuditEvent[] }>("/v1/platform/shops/audit", { tenant_id: tenantId, limit: 200 }),
    identityAudit: () => api.get<IdentityAuditEvent[]>("/v1/platform/identity-audit", { limit: 200 }),
    users: () => api.get<CommerceUser[]>("/v1/platform/users", { limit: 500 }),
    setCommerceAdmin: (userId: string, grant: boolean) => api.put(`/v1/platform/users/${encodeURIComponent(userId)}/commerce-admin`, { grant }),
    setDisabled: (userId: string, disabled: boolean) => api.post(`/v1/platform/users/${encodeURIComponent(userId)}/${disabled ? "disable" : "enable"}`, {}),
    selfStores: () => api.get<SelfStore[]>("/v1/platform/self-operated-stores", { limit: 500 }),
    createSelfStore: (body: { name: string; slug: string; operator_user_id: string }) => api.post<{ tenant_id: string }>("/v1/platform/self-operated-stores", body),
    ensureSelfShop: (tenantId: string) => api.post<AdminShop>(`/v1/platform/shops/${encodeURIComponent(tenantId)}/ensure-self`, {}),
    setSelfOperator: (tenantId: string, userId: string, grant: boolean) => grant
      ? api.post(`/v1/platform/tenants/${encodeURIComponent(tenantId)}/self-operated-members/${encodeURIComponent(userId)}`, { role: "owner" })
      : api.del(`/v1/platform/tenants/${encodeURIComponent(tenantId)}/self-operated-members/${encodeURIComponent(userId)}`),
  };
}
