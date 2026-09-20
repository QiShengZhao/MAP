import type { ApiClient } from "@shop/shared";
import type { SupportTicketRow, SupportTemplate } from "./api";

export type DeskScope = "store" | "platform";
export type DeskMessage = { id: string; author_kind: "customer" | "agent" | "note" | "event"; author_name: string; body: string; created_at: string };
export type DeskTicket = SupportTicketRow & {
  tenant_id: string; seller_tenant_id: string; customer_name: string;
  unread_count: number; last_message: string; last_author_kind: DeskMessage["author_kind"] | null; assigned_to_me: boolean;
};
export type DeskDetail = SupportTicketRow & {
  tenant_id: string; seller_tenant_id: string; assigned_to_me: boolean; assignee_name: string; shop_name: string;
  customer: { id: string | null; name: string; email: string }; context_errors: string[];
  order: { id: string; order_no: string; status: string; currency: string | null; total_cents: number | null } | null;
};
export type MessagePage = { messages: DeskMessage[]; has_more: boolean; next_cursor: string | null };
export type DeskList = { tickets: DeskTicket[]; total: number; counts: Record<string, number> };
export type DeskSend = { body: string; kind: "reply" | "note"; client_message_id: string };

export function supportDeskApi(api: ApiClient, scope: DeskScope) {
  const base = "/v1/support/desk/tickets";
  const suffix = `?scope=${scope}`;
  return {
    list: (params: { status: string; queue: string; q: string; sort: string; limit: number; offset: number }) => api.get<DeskList>(base, { ...params, scope }),
    detail: (id: string) => api.get<DeskDetail>(`${base}/${id}`, { scope }),
    messages: (id: string, before?: string, after?: string) => api.get<MessagePage>(`${base}/${id}/messages`, { scope, ...(before ? { before } : {}), ...(after ? { after } : {}) }),
    send: (id: string, payload: DeskSend) => api.post<{ message: DeskMessage; status: string; replayed: boolean }>(`${base}/${id}/messages${suffix}`, payload),
    read: (id: string, message_id: string) => api.post<{ ok: boolean }>(`${base}/${id}/read${suffix}`, { message_id }),
    action: (id: string, action: "claim" | "release" | "status" | "priority", body: Record<string, string> = {}) => api.post<{ ok: boolean }>(`${base}/${id}/${action}${suffix}`, body),
    templates: (locale: string) => api.get<{ templates: SupportTemplate[] }>("/v1/support/templates", { locale }),
  };
}
