// 电商工作台 API 封装（兼容使用 /v1/erp/* 技术路径）
import type { ApiClient } from "@shop/shared";

export interface ErpProduct {
  in_stock_variant_count?: number; min_price_cents?: number; max_price_cents?: number;
  id: string; name: string; category_id: string;
  price_cents: number; currency: string; stock: number; reserved_stock: number; safety_stock: number;
  weight_g: number; description: string;
  active: boolean; image_url: string; barcode: string;
  purchase_price_cents: number; supplier_name: string; source_channel: string;
  sales_30d: number; in_transit: number; listing_status: string;
  variant_count: number; active_variant_count: number; variant_stock: number;
  spu_stock: number; stock_source: "spu" | "sku"; low_stock: boolean;
  storefront_ready: boolean;
  replenishment: "high" | "mid" | "low";
  /** Optional customs fields maintained by the Catalog product master. */
  hs_code?: string | null;
  country_of_origin?: string | null;
}
export interface ContentGovernancePost {
  id: string; tenant_id: string; slug: string; title: string; excerpt: string; body: string;
  cover_url: string; author: string; tag: string; status: string;
  published_at: string | null; created_at: string; updated_at: string;
  source: { model: string; content_type: string; owner_tenant_id: string; author: string; created_at: string; updated_at: string };
  links: Array<Record<string, unknown>>; link_refs: Array<{ product_id: string; merchant_tenant_id: string; variant_id: string }>;
  titles: Record<string, string>; excerpts: Record<string, string>; bodies: Record<string, string>;
}
export interface ContentGovernancePage { items: ContentGovernancePost[]; page: number; page_size: number; total: number; has_more: boolean }
export interface ContentGovernanceAudit { events: Array<{ id: string; actor_id: string; action: string; entity_id: string; created_at: string; after_json?: Record<string, unknown>; metadata_json?: Record<string, unknown> }> }
export interface ErpVariant {
  id: string; sku: string; barcode?: string; options: Record<string, string>;
  price_cents: number; stock: number; reserved_stock: number; safety_stock: number;
  weight_g: number; image_url: string; active: boolean;
}
export interface IdentityLinkMaster { id: string; title: string; brand: string; model: string; specification: string; active: boolean }
export interface IdentityLinkOffer {
  id: string; catalog_product_id: string; seller_tenant_id: string; product_id: string;
  variant_id: string; condition: string; active: boolean; reviewed_by: string;
  match_basis: "gtin" | "brand_mpn" | "platform_binding" | "";
  match_evidence: Record<string, unknown>; version: number;
  master?: IdentityLinkMaster | null; shop: string; seller_name: string;
}
export interface IdentityLinkHistory {
  id: string; offer_id: string; action: "merged" | "unmerged"; reason: string;
  match_basis: string; match_evidence: Record<string, unknown>;
  catalog_product_id: string; previous_catalog_product_id: string;
  seller_tenant_id: string; product_id: string; variant_id: string;
  before_snapshot: Record<string, unknown>; after_snapshot: Record<string, unknown>;
  expected_version: number; resulting_version: number; reviewed_by: string; created_at: string;
}
export interface ErpImageRow { id: string; url: string; sort_order: number; is_primary: boolean; source?: "erp" | "catalog" }
export interface ErpProductDetail {
  product: Record<string, unknown> & {
    option_names?: string[]; name?: string; image_url?: string;
    hs_code?: string | null; country_of_origin?: string | null;
  };
  variants: ErpVariant[];
  images: ErpImageRow[];
  channels?: Array<{ channel: string; status: string; external_id: string; last_synced_at: string | null; last_error: string }>;
}
export interface ErpWarehouse { id: string; name: string; code: string; region: string; is_default: boolean; active: boolean }
export interface ErpInventoryRow { id: string; product_id: string; product_name: string; variant_id: string; sku: string; warehouse: string; qty: number; locked_qty: number; available: number; safety_stock: number; source: "warehouse" | "catalog_unallocated" }
export interface ErpSupplier { id: string; name: string; contact_person: string; phone: string; email: string; country: string; source_channel: string; external_id: string; payment_terms: string; rating: number; active: boolean; note: string }
export interface PurchaseSuggestion { product_id: string; variant_id?: string; sku?: string; name: string; stock: number; safety_stock: number; sold_30d: number; velocity_daily?: number; reorder_point?: number; on_order?: number; suggest_qty: number; urgency?: "urgent" | "soon" | "ok" }
export interface TaskRow { id: string; status: string; created_at: string; error?: string; attempts?: number; max_attempts?: number; source_channel?: string; source_url?: string; product_id?: string; name?: string; migrated_count?: number; action?: string; target_channel?: string; plan_time?: string | null; result_json?: Record<string, unknown>; published?: boolean; target?: string | null }
export interface TopProduct { name: string; sold: number; gmv_cents: number; profit_cents: number }
export interface AnalyticsOverview {
  days: number;
  erp: {
    page_views: number;
    active_users: number;
    events: Record<string, number>;
    top_pages: Array<{ path: string; count: number }>;
    pv_trend: Array<{ date: string; count: number }>;
  };
  buyer: {
    page_views: number;
    searches: number;
    funnel: Record<string, number>;
    top_products: Array<{ product_id: string; count: number }>;
    top_searches: Array<{ query: string; count: number }>;
  };
}
export interface MerchantFunnelStage {
  key: string;
  label: string;
  count: number | null;
  status: "available" | "unavailable";
  fact_source: string;
  reason?: string;
}
export interface MerchantFunnelAmount {
  currency: string;
  count: number;
  amount_cents: number;
}
export interface MerchantFunnel {
  tenant_id: string;
  window: { days: number; start: string; end: string; timezone: "UTC"; end_exclusive: boolean; market?: string };
  stages: MerchantFunnelStage[];
  money: {
    payment_fact: string;
    gmv_by_currency: MerchantFunnelAmount[];
    refund_fact: string;
    refunds_by_currency: MerchantFunnelAmount[];
    net_by_currency: MerchantFunnelAmount[];
    dedupe_note: string;
    currency_note: string;
  };
  attribution: {
    basis: string;
    unknown_label: "unknown";
    paid_orders_by_source: Array<{ source: string; count: number }>;
    paid_orders_by_content: Array<{ source_id: string; count: number }>;
  };
  limitations: string[];
}
export interface CarrierRow { id: string; code: string; name: string; type: string; api_type: string; tracking_url: string; is_active: boolean; sort_order: number; config: string | Record<string, unknown>; provider_code: number | null }
export interface CarrierAvailability {
  id: string; code: string; name: string; api_type: string; booking_mode: "api" | "tracking_only" | "manual" | string;
  active: boolean; destination_supported: boolean; auto_book: boolean; booking_ready: boolean;
  eligible: boolean; reason: string;
}
export interface CarrierAvailabilityResponse { country: string; carriers: CarrierAvailability[] }
export interface YunExpressReadiness {
  provider: "yunexpress"; ok: boolean; configured: boolean;
  client_available: boolean; status: string; read_only: boolean;
}
export interface YunExpressProduct {
  code: string; name: string; enabled?: boolean; bound?: boolean; service_code?: string;
}
export interface YunExpressProductsResponse {
  provider?: "yunexpress"; products: YunExpressProduct[]; synced_at?: string | null; total?: number;
}
export interface YunExpressBookResult {
  ok: boolean; status: string; booked?: number; shipped?: number; queued?: number; provider?: "yunexpress";
  tracking_numbers?: Record<string, string>; idempotent?: boolean;
  /** A 503 may still have committed an operator-visible partial booking. */
  booking_status?: "pending" | "succeeded" | "partial" | "failed" | string;
  failed?: number; pending?: number;
}
export interface FulfillmentRuleConditions {
  countries?: string[]; currencies?: string[]; product_ids?: string[];
  variant_skus?: string[]; min_total_cents?: number; max_total_cents?: number;
  min_item_qty?: number; max_item_qty?: number;
}
export interface FulfillmentRule {
  id: string; name: string; priority: number; enabled: boolean;
  conditions: FulfillmentRuleConditions; carrier_id: string;
  warehouse_id: string; created_at: string | null; updated_at: string | null;
}
export interface Track17CarrierCatalogRow { provider_code: number; name: string; name_en: string; country_iso: string; homepage: string }
export interface FOrder { id: string; order_no: string; total_cents: number; currency: string; address: Record<string, string>; created_at: string; items: Array<{ product_name: string; qty: number; variant_label: string }> }
export interface BatchRow {
  id: string; name: string; carrier: string; carrier_name: string; status: string;
  booking_status?: string; label_ready?: boolean; tracking_status?: string;
  booked_count?: number; booking_failed_count?: number; booking_pending_count?: number;
  order_count: number; print_count: number; created_at: string;
}
export interface BatchDetailOrder {
  order_id: string; order_no: string; status: string; tracking_no: string; carrier: string; carrier_name: string;
  routing_rule_id?: string; warehouse_id?: string; address: Record<string, string>;
  booking_status?: string; label_url?: string | null; tracking_status?: string;
  tracking_events?: Array<{ occurred_at?: string | null; location?: string; description?: string; status?: string }>;
  items: Array<{ product_name: string; qty: number; variant_label: string }>;
}
export interface BatchDetail { batch: BatchRow; orders: BatchDetailOrder[] }
export interface POrder { id: string; po_no: string; supplier_name: string; status: string; supplier_status: string; total_cents: number; currency: string | null; issued_at?: string | null; expected_at?: string | null; created_at: string }
export interface POrderDetail { order: { id: string; po_no: string; supplier_name: string; status: string; total_cents: number; currency: string | null; note: string; expected_at: string | null; received_at: string | null; created_at: string; items: Array<{ id: string; product_id: string; product_name: string; variant_id: string; qty: number; unit_price_cents: number; received_qty: number; accepted_qty: number; rejected_qty: number; returned_qty: number }>; shipments: Array<{ id: string; carrier: string; tracking_no: string; status: string; tracking_status: string; tracking_events: Array<Record<string, string>>; shipped_at: string; delivered_at: string | null; last_polled_at: string | null; last_error: string; note: string }>; returns: Array<{ id: string; return_no: string; status: string; reason: string; items: Array<{ item_id: string; qty: number }>; total_cents: number; created_at: string }>; inspections: Array<{ id: string; purchase_item_id: string; status: string; received_qty: number; accepted_qty: number; rejected_qty: number; lot_no: string; serial_numbers: string[]; note: string; inspected_at: string }> } }
export interface PurchaseOrderCreateInput {
  supplier_id?: string;
  supplier_offer_id?: string;
  expected_at?: string | null;
  note?: string;
  currency?: string | null;
  items: Array<{ product_id: string; variant_id?: string; qty: number; unit_price_cents?: number }>;
}
export interface PurchaseReconcileInput {
  invoice_no: string;
  invoice_amount_cents: number;
  currency?: string | null;
  note?: string;
}
export interface SupplierPerformance { supplier_id: string; supplier_name: string; orders: number; received: number; partial: number; overdue: number; on_time: number; on_time_rate: number; avg_lead_time_days: number }
export interface SupplierFollowUpTask { id: string; run_id: string; purchase_order_id: string; supplier_id: string; provider: string; status: string; attempts: number; max_attempts: number; request: Record<string, unknown>; result: Record<string, unknown>; last_error: string; available_at: string; created_at: string }
export interface PurchaseReconciliation { id: string; purchase_order_id: string; purchase_order_status: string; invoice_no: string; currency: string; order_amount_cents: number; invoice_amount_cents: number; variance_cents: number; status: string; note: string; due_at: string | null; matched_at: string | null; created_at: string }
export interface TrendPoint { date: string; orders: number; gmv_cents: number }
export interface CategoryRow { id: string; name: string; slug: string; parent_id: string }
export interface ChannelConnection {
  channel: string;
  provider: string;
  display_name: string;
  /** `connected` is emitted only after a successful remote sync. */
  status: "connected" | "configured" | "not_configured" | "unavailable" | string;
  /** Runtime connector state; it never upgrades a tenant connection by itself. */
  availability: "ready" | "not_configured" | "unavailable" | "service_only" | string;
  sync_enabled: boolean;
  registered: boolean;
  kind: "self" | "supply" | "external" | "service" | "other" | string;
  status_reason: string;
  capabilities: Record<string, boolean>;
  last_sync_at: string | null;
  last_error: string;
}
export type DataTransferSource = "shopify" | "amazon" | "temu" | "tiktok" | "1688" | "alibaba" | "csv";
export type DataTransferInputMode = "connector" | "payload";
export interface DataTransferPreviewRow {
  row?: number;
  row_number?: number;
  external_id?: string;
  name?: string;
  title?: string;
  price_cents?: number | string;
  price?: number | string;
  currency?: string;
  variant_count?: number;
  spec_count?: number;
  image_count?: number;
  warnings?: string[];
  errors?: string[];
  planned_action?: "created" | "updated" | "skipped" | "create" | "update" | "skip" | string;
  action?: string;
  product_id?: string;
  status?: string;
  error?: string;
  active?: boolean;
  images?: unknown[];
  variants?: unknown[];
}
export interface DataTransferPreview {
  ok: boolean;
  batch_id?: string;
  preview_token: string;
  operation_key?: string;
  source?: string;
  status?: string;
  total_rows?: number;
  valid_rows?: number;
  invalid_rows?: number;
  counts?: { created?: number; updated?: number; skipped?: number; [key: string]: number | undefined };
  created?: number;
  updated?: number;
  skipped?: number;
  conflicts?: number;
  invalid?: number;
  idempotent?: boolean;
  input_digest?: string;
  can_apply?: boolean;
  warnings?: string[];
  errors?: string[];
  rows?: DataTransferPreviewRow[];
}
export interface DataTransferBatchStatus {
  ok?: boolean;
  batch_id: string;
  source?: string;
  status: string;
  total_rows?: number;
  succeeded_rows?: number;
  failed_rows?: number;
  error_report?: Array<{ row?: number; row_number?: number; external_id?: string; error?: string; errors?: string[] }>;
  rows?: DataTransferPreviewRow[];
  created_at?: string;
  updated_at?: string;
  input_digest?: string;
  preview_expires_at?: string | null;
  succeeded?: number;
  failed?: number;
  errors?: Array<{ row?: number; row_number?: number; external_id?: string; error?: string; errors?: string[] }>;
}
export type TradeDocumentType =
  | "commercial_invoice" | "packing_list" | "proforma_invoice"
  | "purchase_contract" | "sales_contract" | "customs_declaration"
  | "certificate_of_origin" | "shipping_instruction" | "shipping_document";
export type TradeDocumentSourceType = "order" | "purchase_order";
export interface TradeDocument {
  id: string; document_no: string; document_type: TradeDocumentType; status: string;
  source_type: TradeDocumentSourceType; source_id: string; source_no?: string;
  title?: string; version: number; snapshot_digest?: string;
  source_updated_at?: string; currency?: string; total_cents?: number;
  missing_fields?: string[]; warnings?: string[];
  issued_by?: string; issued_at?: string | null; created_at: string; updated_at?: string;
}
export interface TradeDocumentPreview {
  document_type: TradeDocumentType; source_type: TradeDocumentSourceType; source_id: string;
  title?: string; status: string; snapshot_digest: string;
  ready: boolean; missing_fields: string[];
  data: Record<string, unknown>; html?: string; warnings?: string[];
}
export interface TradeDocumentDetail {
  id: string; document_type: TradeDocumentType; title?: string; document_no: string;
  source_type: TradeDocumentSourceType; source_id: string; version: number; status: string;
  snapshot_digest: string; source_updated_at?: string; created_at: string; updated_at?: string;
  data: Record<string, unknown>; html?: string;
  missing_fields: string[]; warnings?: string[];
}
export interface ErpOpsHealth { tenant_id: string; status: "green" | "warn" | "critical"; checks: Record<string, number>; generated_at: string }
export interface ErpOutboxEvent {
  id: string; type: string; aggregate_type: string; aggregate_id: string;
  status: string; attempts: number; max_attempts: number; last_error: string;
  published_at: string | null; created_at: string;
}
export interface ErpAuditRecord {
  id: string; actor_id: string; action: string; entity_type: string;
  entity_id: string; before: Record<string, unknown>; after: Record<string, unknown>;
  metadata: Record<string, unknown>; created_at: string;
}
export interface ChannelSyncResult { ok: boolean; channel: string; status: string; kind: string; result: Record<string, unknown> }
export interface DistributionRun { run_id: string | null; status: string; items: number; channel: string }
export interface ReplenishmentPlan { id: string; product_id: string; product_name: string; variant_id: string; status: string; recommended_qty: number; available_stock: number; reserved_stock: number; on_order: number; forecast_daily: number; reorder_point: number; confidence: number; reason: string; purchase_order_id: string; created_at: string }
export interface AgentRun { id: string; agent_type: string; status: string; intent: string; plan: Record<string, unknown>; output: Record<string, unknown>; error: string; duration_ms: number; planner_used: boolean; fallback_used: boolean; planner_meta: Record<string, unknown>; created_at: string; completed_at: string | null }
export interface AgentAction { id: string; tool: string; risk: string; status: string; requires_approval: boolean; input: Record<string, unknown>; output: Record<string, unknown>; error: string }
export interface AgentApproval { id: string; action_id: string; status: string; requested_by: string; reviewed_by: string; reason: string }
export interface AgentMetric { agent_type: string; status: string; runs: number; avg_duration_ms: number; fallback_runs: number }
export interface SourceAdapter { channel: string; label: string; kind: string; capabilities: string[] }
export interface SupplierOffer { id: string; source_channel: string; seller_id: string; external_product_id: string; offer_id: string; external_sku: string; product_id: string; variant_id: string; title: string; unit_cost_cents: number; shipping_cost_cents: number; tax_cost_cents: number; landed_cost_cents: number; fx_rate_to_usd: number; currency: string; moq: number; lead_time_days: number; available_qty: number; quality_score: number; source_url: string; last_seen_at: string }
export interface SupplierOfferPrice { unit_cost_cents: number; currency: string; source_hash: string; captured_at: string }
export interface SourceSnapshot { id: string; source_channel: string; external_product_id: string; offer_id: string; seller_id: string; source_url: string; status: string; product_id: string; snapshot_hash: string; captured_at: string }
export interface AgentMemory { id: string; agent_type: string; scope_key: string; memory_type: string; importance: number; content: Record<string, unknown>; created_at: string }
export interface CommerceOverview {
  channel: "own_store"; channel_state: string;
  products: { active: number };
  inventory: { available: number; reserved: number; low_stock: number };
  orders: { by_status: Record<string, number>; awaiting_payment: number; awaiting_fulfillment: number; in_transit: number; completed: number };
  exceptions: { failed_listing: number; failed_collection: number };
  last_order_at: string | null;
}

export interface ShopOrder {
  subscription?: {status:string;period_end:number;cancel_at_period_end:boolean;updated_at:string;invoices:Array<{id:string;amount_paid:number;refunded_cents:number;currency:string;status:string}>};
  id: string; order_no: string; status: string; is_guest: boolean;
  buyer_email: string; subtotal_cents: number; shipping_fee_cents: number;
  discount_cents: number; coupon_code: string; tax_cents: number;
  duty_cents: number; total_cents: number; currency: string;
  address: Record<string, string>; created_at: string; paid_at: string | null;
  items: Array<{ id: string; product_id: string; product_name: string; variant_id: string;
    variant_sku: string; variant_label: string; unit_price_cents: number; qty: number; customization?: Record<string,string>; sale_snapshot?: {kind?:string;production_days?:number;dispatch_by?:string;custom_fields?:Array<{key:string;label:string}>} }>;
  shipments: Array<{ id: string; carrier: string; tracking_no: string; status: string }>;
  /** @deprecated 一单可能多个包裹（B2）。这里只是最近一条，请改用 shipments。 */
  shipment: { id: string; carrier: string; tracking_no: string; status: string } | null;
}
export interface ShopOrderPage {
  orders: ShopOrder[];
  /** Stable metadata from the Order-owner page, never inferred locally. */
  pagination: { page: number; page_size: number; total: number; has_more: boolean };
  page: number; page_size: number; total: number; has_more: boolean;
  limit: number; offset: number;
}
export interface ShopRefundRequest {
  id: string; order_id: string; order_no: string; total_cents: number;
  amount_cents: number; currency: string; order_status: string;
  buyer_email: string; reason: string; status: string; partial: boolean;
  refund_id: string; reviewed_at: string | null; created_at: string;
}
export interface ShopReturnRequest {
  id: string; rma_no: string; order_id: string; order_no: string;
  buyer_email: string; order_status: string; status: string; reason: string;
  items: Array<Record<string, unknown>>; refund_amount_cents: number;
  restock: boolean; return_address: Record<string, string>;
  carrier: string; tracking_no: string; note: string; refund_id: string;
  created_at: string; received_at: string | null; refunded_at: string | null;
  reviewed_by: string; approved_at: string | null; updated_at: string | null;
  audit: { decision: string; actor_id: string; decided_at: string | null };
}
export interface PlatformRefundRequest {
  id: string; tenant_id: string; order_id: string; order_no: string;
  reason: string; amount_cents: number; status: string;
  reviewed_by: string; reviewed_at: string | null; refund_id: string;
  created_at: string; updated_at: string | null;
}
export interface PlatformReturnRequest extends ShopReturnRequest {
  tenant_id: string;
}
export interface PlatformAuditEvent {
  id: string; tenant_id: string; actor_id: string; actor_kind: string;
  action: string; entity_type: string; entity_id: string;
  before_json: Record<string, unknown>; after_json: Record<string, unknown>;
  created_at: string;
}
export interface PlatformReview {
  id: string; tenant_id: string; product_id: string; rating: number;
  title: string; body: string; display_name: string; status: "pending" | "published" | "rejected";
  reply: string; photos: string[]; created_at: string; reviewed_by: string; reviewed_at: string | null;
  verified_purchase: boolean; verification_state: "verified" | "unverified" | "unavailable";
}
export interface ShopCoupon {
  id: string; code: string; kind: "percent" | "fixed"; value: number;
  min_subtotal_cents: number; max_uses: number; used_count: number;
  expires_at: string | null; active: boolean;
}
export interface ShopTracking {
  carrier: string; tracking_no: string; status: string;
  track17_registered: boolean; tracking_supported: boolean;
  shipped_at: string | null; delivered_at: string | null;
  events: Array<{ occurred_at: string | null; location: string; description: string }>;
}
export interface LogisticsShipment {
  id: string; order_id: string; order_no: string; carrier: string; tracking_no: string;
  status: string; track17_registered: boolean; tracking_supported: boolean; shipped_at: string | null;
  delivered_at: string | null; event_count: number;
  latest_event: { occurred_at: string | null; location: string; description: string } | null;
}
export interface LogisticsShipmentsResponse {
  summary: { total: number; in_transit: number; delivered: number; exception: number; unregistered: number };
  shipments: LogisticsShipment[];
}
export interface SupportTicketRow {
  id: string; subject: string; status: string; priority: string; timezone: string;
  sla_due_at: string | null; first_reply_at: string | null; sla_breached: boolean;
  assignee_id: string | null; order_id: string | null; order_no: string;
  message_count: number; is_guest: boolean; created_at: string;
  last_reply_at: string; updated_at: string;
}
export interface SupportMessage {
  id: string; author_kind: "agent" | "customer"; author_name: string;
  body: string; created_at: string;
}
export interface SupportTicketDetail extends SupportTicketRow { messages: SupportMessage[] }
export interface SupportTemplate { id: string; locale: string; category: string; title: string; body: string }

// 营销运营（/v1/erp/marketing/*）。字段允许后端渐进返回，前台以缺省值兼容旧租户。
export interface MarketingSegment { id: string; name: string; description?: string; status?: string; rules?: Record<string, unknown>; member_count?: number; updated_at?: string; created_at?: string }
export interface MarketingTemplate { id: string; name: string; channel?: string; subject?: string; content?: string; current_revision?: number; status?: string; created_at?: string; updated_at?: string }
export interface MarketingTemplateRevision { id: string; tenant_id?: string; template_id: string; version: number; channel: string; subject: string; content: string; source?: string; created_by?: string; created_at?: string }
export interface MarketingCampaignVariant { id: string; name: string; weight_bps: number; subject?: string; content?: string }
export interface MarketingCampaign { id: string; name: string; status?: string; goal?: string; segment_id?: string | null; exclude_segment_ids?: string[]; audience_version?: number; template_id?: string | null; template_revision_id?: string | null; variants?: MarketingCampaignVariant[]; holdout_bps?: number; frequency_cap_hours?: number; budget_cents?: number; spent_cents?: number; starts_at?: string | null; ends_at?: string | null; channel?: string; utm?: Record<string, string>; coupon_code?: string | null; created_at?: string; updated_at?: string }
export interface StorefrontActivity { id: string; name: string; kind: string; version: number; starts_at: string; ends_at: string; collection_handle: string; market_countries: string[]; eligibility: { requires_login?: boolean; member_tiers?: string[] }; discount_payload: Record<string, unknown>; active?: boolean }
export interface MarketingCampaignMetrics { planned?: number; suppressed?: number; holdout?: number; frequency_capped?: number; delivery_attempts?: number; sent?: number; delivered?: number; hard_bounce?: number; soft_bounce?: number; complaint?: number; open?: number; click?: number; conversion?: number; revenue_cents?: number; open_rate?: number; click_rate?: number; conversion_rate?: number; hard_bounce_rate?: number; soft_bounce_rate?: number; bounce_rate?: number; complaint_rate?: number; cpa_cents?: number; roas?: number; holdout_bps?: number; delivery_mode?: string; [key: string]: unknown }
export interface MarketingVariantMetrics { variant_id?: string; id?: string; name?: string; planned?: number; suppressed?: number; holdout?: number; frequency_capped?: number; delivery_attempts?: number; sent?: number; delivered?: number; hard_bounce?: number; soft_bounce?: number; complaint?: number; bounce_rate?: number; complaint_rate?: number; open?: number; click?: number; conversion?: number; revenue_cents?: number; [key: string]: unknown }
export interface MarketingCampaignPreflight { ready: boolean; errors: string[]; warnings: string[]; audience: number; eligible: number; suppressed: number; missing_route: number; holdout: number; frequency_cap: number }
export interface MarketingFlowSplitRule { field: string; op?: string; operator?: string; value: unknown }
export interface MarketingFlowSplitBranch { id: string; profile_rules?: Record<string, unknown>; event_rules?: Record<string, unknown>; next_step: number }
export interface MarketingFlowStep { action?: "send" | "task" | "tag" | "coupon" | "split" | "exit"; channel?: string; delay_minutes?: number; template?: string; tag?: string; value?: string; reason?: string; branches?: MarketingFlowSplitBranch[]; otherwise?: { next_step: number }; [key: string]: unknown }
export interface MarketingFlow { id: string; name: string; status?: string; trigger?: string; steps?: MarketingFlowStep[]; profile_rules?: Record<string, unknown>; include_segment_id?: string; exclude_segment_ids?: string[]; reentry_policy?: "once" | "always" | "after_delay"; reentry_after_hours?: number; max_attempts?: number; retry_backoff_seconds?: number; created_at?: string; updated_at?: string }
export interface MarketingTrend { date: string; sent?: number; delivered?: number; open?: number; click?: number; conversion?: number; revenue_cents?: number; [key: string]: unknown }
export interface MarketingEnrollment { id: string; flow_id: string; contact_id: string; status?: string; current_step?: number; attempts?: number; max_attempts?: number; last_attempt_at?: string | null; failed_at?: string | null; last_error?: string; next_run_at?: string; latest_delivery?: MarketingDelivery | null; updated_at?: string; [key: string]: unknown }
export interface MarketingProviderFeedback { feedback_type: "hard_bounce" | "soft_bounce" | "complaint"; provider: string; provider_receipt: string; event_key: string; occurred_at?: string; details?: Record<string, unknown> }
export interface MarketingConsent { id?: string; contact_id: string; channel: string; status: string; source?: string; suppression_reason?: string; provider_feedback?: MarketingProviderFeedback | null; changed_at?: string; contact_name?: string; contact_email?: string; contact?: { id: string; name?: string; email?: string } | null }
export interface MarketingConsentsResponse { total: number; page: number; page_size: number; consents: MarketingConsent[] }
export interface MarketingDelivery { id: string; contact_id?: string; contact?: { id: string; name?: string; email?: string } | null; channel?: string; action?: string; status?: string; provider?: string; payload?: { audience?: { include_segment_id?: string; exclude_segment_ids?: string[]; audience_version?: number }; skip_reason?: string; selection_snapshot?: Record<string, unknown>; exit_reason?: string; provider_receipt?: string; provider_feedback?: MarketingProviderFeedback; [key: string]: unknown }; consent_snapshot?: { suppression_reason?: string; suppressed?: boolean; split_selection?: Record<string, unknown>; exit_reason?: string; provider?: string; provider_receipt?: string; provider_feedback?: MarketingProviderFeedback; [key: string]: unknown }; created_at?: string; [key: string]: unknown }
export interface MarketingAuditEvent { id: string; actor_id: string; action: string; entity_type: string; entity_id: string; before: Record<string, unknown>; after: Record<string, unknown>; metadata: Record<string, unknown>; created_at: string }
export interface MarketingOverview { segments?: number; active_campaigns?: number; active_flows?: number; audience_members?: number; attributed_revenue_cents?: number; delivery_mode?: string; recent_campaigns?: MarketingCampaign[]; [key: string]: unknown }
// 网站管理（/v1/erp/website/*）
export interface WebsiteSite {
  id: string; code: string; name: string; domain: string; status: "draft" | "published" | "paused";
  is_default: boolean; default_locale: string; locales: string[]; currencies: string[];
  timezone: string; seo_title: string; seo_description: string; seo_keywords: string;
  logo_url: string; favicon_url: string; footer_text: string;
  nav_menus: Record<string, unknown>; banners: Array<Record<string, unknown>>;
  note: string; created_at: string; updated_at: string;
}
export interface WebsitePageRow {
  id: string; site_id: string; slug: string; title: string; page_type: string;
  content: string; status: "draft" | "published"; sort_order: number;
  seo_title: string; seo_description: string;
  published_at: string | null; created_at: string; updated_at: string;
}
export interface WebsiteI18nRow {
  id: string; site_id: string; ref_type: string; ref_id: string; field: string;
  locale: string; value: string; translated: boolean; auto_translated: boolean;
  updated_at: string;
}
export interface ChannelStore {
  id: string; channel: string; store_code: string; store_name: string; region: string;
  currency: string; status: "active" | "paused" | "suspended"; auth_status: string;
  external_shop_id: string; website_site_id: string;
  last_sync_at: string | null; last_error: string; note: string;
  created_at: string; updated_at: string;
}
// SEO 优化（/v1/erp/website/seo/*）
export interface WebsiteSeoConfig {
  primary_keywords: string[]; meta_robots: string; schema_types: string[];
  robots_rules: Array<{ user_agent: string; disallow?: string[]; allow?: string[] }>;
  brand_name: string; social_links: string[]; updated_at?: string;
}
export interface SeoAuditCheck {
  group: string; item: string; status: "ok" | "warn" | "neutral"; tip: string;
}
export interface SeoAudit {
  score: number; checks: SeoAuditCheck[];
  pending_pages: Array<{ id: string; slug: string; title: string; missing: string[] }>;
}
// 商家店铺面板（/v1/erp/shop-profile）
export interface ErpShopProfile {
  shop: {
    id: string; store_name: string; store_slug: string; store_logo: string;
    description: string; status: "apply" | "approved" | "active" | "suspended";
    commission_rate_bps: number;
  } | null;
  /** 平台自营店使用默认店铺门面，不需要也不能提交商家入驻申请。 */
  is_platform_shop: boolean;
  product_total: number; product_active: number;
  frontend_visible: boolean; storefront_url: string; hint: string;
}
export interface ApacSetupSchema {
  version: string;
  mode: { type: string; enum: string[] };
  request_id: { type: string; required: boolean };
  properties: Record<string, { type: string; item: string }>;
  secrets: string[];
  idempotency: string;
}
export interface ApacSetupResult {
  request_id: string;
  ok: boolean;
  mode: "preview" | "apply";
  counts: Record<string, number>;
  errors: string[];
}
export interface MerchantApiKey {
  id: string; name: string; key_prefix: string; secret_masked: string;
  scopes: string[]; enabled: boolean; last_used_at: string | null; created_at: string;
  plain_key?: string;
}
export interface WebhookSubscription {
  id: string; url: string; events: string[]; enabled: boolean;
  created_at: string; updated_at: string;
}
export interface WebhookDelivery {
  id: string; subscription_id: string; event_type: string; event_id: string;
  status: string; attempts: number; last_error: string; next_retry_at: string | null;
  created_at: string;
}
// 商家结算台账流水（/v1/erp/settlement/ledger）
export interface LedgerEntry {
  id: string; entry_type: string; ref_id: string; order_no: string;
  amount_cents: number; currency: string; commission_rate_bps: number;
  memo: string; created_at: string;
}
// 商家提现单（/v1/erp/payouts）
export interface SellerPayout {
  id: string; tenant_id: string; amount_cents: number; currency: string;
  status: "requested" | "paid" | "rejected";
  method: string; account_info: string; seller_note: string;
  admin_note: string; created_at: string; settled_at: string | null;
}
// 商家结算总览（/v1/erp/settlement）
export interface ErpSettlement {
  balance_cents: number; sales_cents: number; commission_cents: number;
  refund_cents: number; commission_refund_cents: number;
  payout_pending_cents: number; payout_paid_cents: number;
  currencies?: Record<string, number>;
  available_by_currency?: Record<string, number>;
  mixed_currency?: boolean;
  commission_rate_bps: number;
  recent: Array<{ id: string; entry_type: string; order_no: string; amount_cents: number; currency: string; memo: string; created_at: string }>;
}
// 商家收入报表（基于结算台账聚合 /v1/erp/settlement/report）
export interface IncomeReportRow {
  period: string; sales_cents: number; commission_cents: number;
  refund_cents: number; commission_refund_cents: number;
  payout_cents: number; payout_reversal_cents: number; net_cents: number;
  net_rate: number; commission_rate: number;
}
export interface IncomeReport {
  rows: IncomeReportRow[]; totals: IncomeReportRow; currency: string;
  preset: string | null; total_buckets: number;
}

// CRM（跨境 B2B 客户管理 + Agent 智能 /v1/erp/crm/*）
export interface CrmContact {
  id: string; name: string; company: string; email: string; phone: string;
  country: string; language: string; timezone: string; currency: string;
  tags: string[]; segment: string; lifetime_value_cents: number; order_count: number;
  last_order_at: string | null; health_score: number; ai_summary: string;
  status: string; note: string; created_at: string; updated_at: string;
  account_id: string; lead_source: string; owner_id: string; lifecycle_stage: string;
  custom_fields: Record<string, unknown>; archived_at: string | null;
  merged_into_id: string | null; merged_at: string | null;
}
export interface CrmPropertyDefinition {
  id: string; key: string; name: string;
  type: "text" | "number" | "date" | "boolean" | "select";
  options: string[]; required: boolean; status: "active" | "archived";
  sort: number; created_at: string; updated_at: string;
}
export interface CrmSavedView {
  id: string; name: string; filters: Record<string, unknown>;
  columns: string[]; sort: Array<Record<string, unknown>>;
  status: "active" | "archived"; created_at: string; updated_at: string;
}
export interface CrmAccount { id: string; name: string; domain: string; industry: string; country: string; owner_id: string; note: string; archived_at: string | null; created_at: string; updated_at: string; }
export interface CrmPipelineStage { id: string; pipeline_id: string; key: string; name: string; sort_order: number; probability_bps: number; forecast_category: string; is_closed: boolean; closed_state: "open" | "won" | "lost"; archived_at: string | null; created_at: string; updated_at: string; }
export interface CrmPipeline { id: string; name: string; is_default: boolean; sort_order: number; archived_at: string | null; created_at: string; updated_at: string; stages: CrmPipelineStage[]; }
export interface CrmDeal { id: string; name: string; account_id: string; contact_id: string; pipeline_id: string; stage: string; amount_cents: number; currency: string; probability_bps: number; forecast_category: string; expected_close_at: string | null; outcome_reason: string; owner_id: string; note: string; archived_at: string | null; created_at: string; updated_at: string; }
export interface CrmInteraction {
  id: string; contact_id: string; channel: string; direction: string;
  summary: string; sentiment: string; agent_drafted: boolean; occurred_at: string; source: string; external_id: string | null; voided_at: string | null; correction_of_id: string | null; created_at: string;
}
export interface CrmTask {
  id: string; contact_id: string; task_type: string; priority: string;
  due_at: string | null; done: boolean; note: string; archived_at: string | null; created_at: string;
  contact_name?: string; contact_email?: string; overdue?: boolean;
}
export interface CrmImportError { row: number; errors: string[] }
export interface CrmImportResult {
  ok: boolean; dry_run: boolean; total_rows: number; valid_rows: number;
  invalid_rows: number; created: number; updated: number;
  would_create: number; would_update: number; errors: CrmImportError[];
  errors_truncated: boolean;
}
export interface CrmOverview {
  total_contacts: number; at_risk: number; open_tasks: number;
  overdue_tasks?: number; open_pipeline_cents?: number;
  weighted_forecast_cents?: number;
  currencies?: string[];
  pipeline_by_currency?: Record<string, { open_pipeline_cents: number; weighted_forecast_cents: number }>;
  recent_activities?: Array<CrmInteraction & { contact_name?: string }>;
  by_status: Record<string, number>;
}
export interface CrmPipelineBucket {
  count: number; amount_cents: number; weighted_amount_cents: number;
  currency?: string | null;
}
export interface CrmPipelineResponse {
  pipeline_id?: string;
  stages: string[];
  pipeline: Record<string, CrmPipelineBucket>;
  forecast: Record<string, CrmPipelineBucket>;
  pipelines?: CrmPipeline[];
  pipeline_by_pipeline?: Record<string, { pipeline: CrmPipeline; by_currency: Record<string, Record<string, CrmPipelineBucket>> }>;
  currencies: string[];
  pipeline_by_currency: Record<string, Record<string, CrmPipelineBucket>>;
  forecast_by_currency: Record<string, Record<string, CrmPipelineBucket>>;
  metrics: { total_deals: number; won_deals: number; lost_deals: number; win_rate: number };
}
export interface CrmContactIn {
  name?: string; company?: string; email?: string; phone?: string;
  country?: string; language?: string; timezone?: string; currency?: string;
  tags?: string[]; segment?: string; status?: string; account_id?: string; lead_source?: string; owner_id?: string; lifecycle_stage?: string; custom_fields?: Record<string, unknown>; note?: string;
}
export interface CrmInteractionIn { contact_id: string; channel?: string; direction?: string; summary?: string; sentiment?: string; occurred_at?: string | null; source?: string; external_id?: string | null; }
export interface CrmInteractionCorrectionIn { channel?: string; direction?: string; summary?: string; sentiment?: string; occurred_at?: string | null; source?: string; external_id?: string | null; }
export interface CrmPropertyDefinitionIn { key: string; name: string; type?: CrmPropertyDefinition["type"]; options?: string[]; required?: boolean; status?: CrmPropertyDefinition["status"]; sort?: number; }
export interface CrmSavedViewIn { name: string; filters?: Record<string, unknown>; columns?: string[]; sort?: Array<Record<string, unknown>>; status?: CrmSavedView["status"]; }
export interface CrmAccountIn { name: string; domain?: string; industry?: string; country?: string; owner_id?: string; note?: string; }
export interface CrmPipelineIn { name: string; is_default?: boolean; sort_order?: number; }
export interface CrmPipelineStageIn { key: string; name: string; sort_order?: number; probability_bps?: number; forecast_category?: string; is_closed?: boolean; closed_state?: "open" | "won" | "lost"; }
export interface CrmDealIn { name: string; pipeline_id?: string; account_id?: string; contact_id?: string; stage?: string; amount_cents?: number; probability_bps?: number; forecast_category?: string; currency?: string; expected_close_at?: string | null; outcome_reason?: string; owner_id?: string; note?: string; }

export function refundDecisionReason(value: unknown): string {
  const reason = typeof value === "string" ? value.trim() : "";
  if (!reason) throw new Error("退款审核原因不能为空");
  if (Array.from(reason).length > 1000) throw new Error("退款审核原因不能超过1000字符");
  return reason;
}

export function erpApi(api: ApiClient) {
  const q = (v?: Record<string, string | number | boolean | undefined>) => v;
  return {
    // 产品管理
    categories: () => api.get<{ categories: CategoryRow[] }>("/v1/erp/categories"),
    channelConnections: () => api.get<{ connections: ChannelConnection[] }>("/v1/erp/channels/connections"),
    saveChannelConnection: (channel: string, body: Record<string, unknown>) => api.put(`/v1/erp/channels/connections/${channel}`, body),
    syncChannel: (channel: string) => api.post<ChannelSyncResult>(`/v1/erp/channels/connections/${channel}/sync`, {}),
    runDistribution: (body: { product_ids?: string[]; channel?: string; langs?: string[]; only_inactive?: boolean; from_source_channel?: string }) =>
      api.post<DistributionRun>("/v1/erp/distribution/run", body),
    products: (p: { keyword?: string; category_id?: string; supplier_id?: string; active?: boolean; low_stock_only?: boolean; page?: number; page_size?: number }) =>
      api.get<{ total: number; items: ErpProduct[] }>("/v1/erp/products", q(p)),
    product: (id: string) => api.get<ErpProductDetail>(`/v1/erp/products/${id}`),
    merchantContent: (p: { status?: string; page?: number; page_size?: number } = {}) =>
      api.get<ContentGovernancePage>("/v1/erp/content-governance", q(p)),
    merchantContentDetail: (id: string) => api.get<ContentGovernancePost>(`/v1/erp/content-governance/${id}`),
    createMerchantContent: (body: Record<string, unknown>) => api.post<ContentGovernancePost>("/v1/erp/content-governance", body),
    updateMerchantContent: (id: string, body: Record<string, unknown>) => api.put<ContentGovernancePost>(`/v1/erp/content-governance/${id}`, body),
    submitMerchantContent: (id: string) => api.post<ContentGovernancePost>(`/v1/erp/content-governance/${id}/submit`, {}),
    deleteMerchantContent: (id: string) => api.del<{ ok: boolean }>(`/v1/erp/content-governance/${id}`),
    platformContentGovernance: (p: { status?: string; tenant_id?: string; page?: number; page_size?: number } = {}) =>
      api.get<ContentGovernancePage>("/v1/platform/content-governance", q(p)),
    platformContentDetail: (id: string) => api.get<ContentGovernancePost>(`/v1/platform/content-governance/${id}`),
    decidePlatformContent: (id: string, action: "publish" | "reject" | "withdraw", reason: string) =>
      api.post<ContentGovernancePost & { decision_reason: string }>(`/v1/platform/content-governance/${id}/${action}`, { reason }),
    platformContentAudit: (id: string) => api.get<ContentGovernanceAudit>(`/v1/platform/content-governance/${encodeURIComponent(id)}/audit`),
    createProduct: (body: Record<string, unknown>) => api.post<{ ok: boolean; id: string }>("/v1/erp/products", body),
    updateProduct: (id: string, body: Record<string, unknown>) => api.put<{ ok: boolean }>(`/v1/erp/products/${id}`, body),
    updateProductExtra: (id: string, body: Record<string, unknown>) => api.put(`/v1/erp/products/${id}/extra`, body),
    batchProducts: (body: { action: "activate" | "deactivate" | "delete" | "set_category" | "set_price"; ids: string[]; category_id?: string; price_cents?: number; currency?: string }) =>
      api.post<{ ok: boolean; updated: number; action: string }>("/v1/erp/products/batch", body),
    // SKU 规格
    createVariant: (pid: string, body: Record<string, unknown>) => api.post<{ ok: boolean; id: string }>(`/v1/erp/products/${pid}/variants`, body),
    createVariantMatrix: (pid: string, body: { option_names: string[]; variants: Array<Record<string, unknown>> }) =>
      api.post<{ ok: boolean; created: number; variants: ErpVariant[] }>(`/v1/erp/products/${pid}/variants/matrix`, body),
    updateVariant: (pid: string, vid: string, body: Record<string, unknown>) => api.put(`/v1/erp/products/${pid}/variants/${vid}`, body),
    deleteVariant: (pid: string, vid: string) => api.del<{ ok: boolean }>(`/v1/erp/products/${pid}/variants/${vid}`),
    // 商品图册
    productImages: (pid: string) => api.get<{ images: ErpImageRow[] }>(`/v1/erp/products/${pid}/images`),
    deleteProductImage: (pid: string, iid: string) => api.del<{ ok: boolean }>(`/v1/erp/products/${pid}/images/${iid}`),
    setPrimaryImage: (pid: string, iid: string) => api.post<{ ok: boolean }>(`/v1/erp/products/${pid}/images/${iid}/primary`, {}),
    reorderImages: (pid: string, ids: string[]) => api.post<{ ok: boolean }>(`/v1/erp/products/${pid}/images/reorder`, { image_ids: ids }),
    // 库存管理
    warehouses: () => api.get<{ warehouses: ErpWarehouse[] }>("/v1/erp/warehouses"),
    createWarehouse: (body: Record<string, unknown>) => api.post("/v1/erp/warehouses", body),
    updateWarehouse: (id: string, body: Record<string, unknown>) => api.put<{ ok: boolean }>(`/v1/erp/warehouses/${id}`, body),
    inventory: (p: { product_id?: string; warehouse_id?: string; low_stock_only?: boolean; keyword?: string; page?: number; page_size?: number }) =>
      api.get<{ total: number; page: number; page_size: number; unallocated_count: number; items: ErpInventoryRow[] }>("/v1/erp/inventory", q(p)),
    movement: (body: Record<string, unknown>) => api.post("/v1/erp/inventory/movement", body),
    inventorySnapshot: (p: {product_id: string; variant_id?: string; warehouse_id?: string}) => api.get<{warehouse_id: string; qty: number; locked_qty: number; available: number}>("/v1/erp/inventory/snapshot", q(p)),
    transfer: (body: Record<string, unknown>) => api.post("/v1/erp/inventory/transfer", body),
    movements: (p: { product_id?: string; page?: number; page_size?: number }) =>
      api.get<{ total: number; page: number; page_size: number; items: Array<{ id: string; type: string; qty: number; reason: string; ref_id: string; created_at: string }> }>("/v1/erp/inventory/movements", q(p)),
    lowStock: () => api.get<{ products: Array<{ name: string; stock: number; safety_stock: number }>; variants: Array<{ id: string; sku: string; stock: number; safety_stock: number }> }>("/v1/erp/inventory/low-stock"),
    // 供应商
    suppliers: (p: { keyword?: string; page?: number; page_size?: number }) =>
      api.get<{ total: number; page: number; page_size: number; suppliers: ErpSupplier[] }>("/v1/erp/suppliers", q(p)),
    createSupplier: (body: Record<string, unknown>) => api.post("/v1/erp/suppliers", body),
    updateSupplier: (id: string, body: Record<string, unknown>) => api.put<{ ok: boolean }>(`/v1/erp/suppliers/${id}`, body),
    // 智能采购
    suggestions: () => api.get<{ suggestions: PurchaseSuggestion[]; agent_note: string; window_days: number }>("/v1/erp/purchase/suggestions"),
    generatePlans: () => api.post<{ ok: boolean; created: number; suggestions: number }>("/v1/erp/purchase/plans/generate", {}),
    replenishmentPlans: (status?: string) => api.get<{ total: number; plans: ReplenishmentPlan[] }>("/v1/erp/purchase/plans", q(status ? { status } : undefined)),
    approvePlan: (id: string) => api.post(`/v1/erp/purchase/plans/${id}/approve`, {}),
    orderPlan: (id: string, body: Record<string, unknown>) => api.post(`/v1/erp/purchase/plans/${id}/order`, body),
    purchaseOrders: (p: { status?: string; page?: number; page_size?: number }) =>
      api.get<{ total: number; page: number; page_size: number; orders: POrder[] }>("/v1/erp/purchase/orders", q(p)),
    supplierPerformance: () => api.get<{ suppliers: SupplierPerformance[] }>("/v1/erp/purchase/supplier-performance"),
    supplierFollowUps: () => api.get<{ tasks: SupplierFollowUpTask[] }>("/v1/erp/purchase/follow-ups"),
    retrySupplierFollowUp: (id: string) => api.post<{ id: string; status: string; attempts: number }>(`/v1/erp/purchase/follow-ups/${id}/retry`, {}),
    purchaseReconciliations: () => api.get<{ reconciliations: PurchaseReconciliation[] }>("/v1/erp/purchase/reconciliations"),
    reconcilePurchase: (poId: string, body: PurchaseReconcileInput) => api.post<{ id: string; status: string; currency: string; variance_cents: number; order_amount_cents: number; invoice_amount_cents: number }>(`/v1/erp/purchase/orders/${poId}/reconcile`, body),
    approvePurchaseReconciliation: (id: string, acceptVariance = false) => api.post<{ id: string; status: string }>(`/v1/erp/purchase/reconciliations/${id}/approve`, { accept_variance: acceptVariance }),
    payPurchaseReconciliation: (id: string) => api.post<{ id: string; status: string }>(`/v1/erp/purchase/reconciliations/${id}/pay`, {}),
    pollPurchaseShipment: (id: string) => api.post<{ status: string; tracking_status?: string; events_added?: number }>(`/v1/erp/purchase/shipments/${id}/poll`, {}),
    createPurchaseShipment: (poId: string, body: Record<string, unknown>) => api.post<{ id: string; status: string; tracking_no: string }>(`/v1/erp/purchase/orders/${poId}/shipments`, body),
    returnPurchase: (poId: string, body: Record<string, unknown>) => api.post<{ id: string; return_no: string; status: string; items: Array<{ item_id: string; qty: number }>; total_cents: number }>(`/v1/erp/purchase/orders/${poId}/return`, body),
    purchaseOrderDetail: (poId: string) => api.get<POrderDetail>(`/v1/erp/purchase/orders/${poId}`),
    createPurchaseOrder: (body: PurchaseOrderCreateInput) => api.post<{ ok: boolean; po_no: string; id: string; currency: string | null }>("/v1/erp/purchase/orders", body),
    receivePurchase: (poId: string, body: Record<string, unknown> = {}) => api.post<{ ok: boolean; status: string }>(`/v1/erp/purchase/orders/${poId}/receive`, body),
    issuePurchase: (poId: string) => api.post<{ ok: boolean; status: string; supplier_status: string }>(`/v1/erp/purchase/orders/${poId}/issue`, {}),
    confirmPurchase: (poId: string) => api.post<{ ok: boolean; status: string; supplier_status: string }>(`/v1/erp/purchase/orders/${poId}/confirm`, {}),
    cancelPurchase: (poId: string) => api.post<{ ok: boolean; status: string }>(`/v1/erp/purchase/orders/${poId}/cancel`, {}),
    // 外贸单据：生成只创建平台草稿；外部签发状态必须由真实回执写入。
    tradeDocuments: (p: { document_type?: string; status?: string; source_type?: string; limit?: number; offset?: number } = {}) =>
      api.get<{ items: TradeDocument[]; total: number; limit: number; offset: number }>("/v1/erp/trade-documents", q(p)),
    previewTradeDocument: (body: { document_type: TradeDocumentType; source_type: TradeDocumentSourceType; source_id: string }) =>
      api.post<TradeDocumentPreview>("/v1/erp/trade-documents/preview", body),
    createTradeDocument: (body: { document_type: TradeDocumentType; source_type: TradeDocumentSourceType; source_id: string; idempotency_key: string }) =>
      api.post<TradeDocumentDetail>("/v1/erp/trade-documents", body),
    tradeDocument: (id: string) => api.get<TradeDocumentDetail>(`/v1/erp/trade-documents/${id}`),
    tradeDocumentDownload: async (id: string, format: "pdf" | "html" | "json" = "pdf") => {
      const { blob, response } = await api.blob(`/v1/erp/trade-documents/${id}/download`, { query: { format } });
      return {
        blob,
        contentDisposition: response.headers.get("Content-Disposition"),
      };
    },
    // 数据采集
    collectionTasks: (p: { status?: string; page?: number; page_size?: number }) =>
      api.get<{ total: number; page: number; page_size: number; tasks: TaskRow[] }>("/v1/erp/collection/tasks", q(p)),
    createCollection: (body: Record<string, unknown>) => api.post<{ ok: boolean; id: string; status: string; product_id: string }>("/v1/erp/collection/tasks", body),
    // 数据搬家
    migrationTasks: (p: { page?: number; page_size?: number } = {}) =>
      api.get<{ total: number; page: number; page_size: number; tasks: TaskRow[] }>("/v1/erp/migration/tasks", q(p)),
    createMigration: (body: Record<string, unknown>) => api.post<{ ok: boolean; id: string; migrated_count: number }>("/v1/erp/migration/tasks", body),
    // 刊登上货
    listingTasks: (p: { status?: string; page?: number; page_size?: number }) =>
      api.get<{ total: number; page: number; page_size: number; tasks: TaskRow[] }>("/v1/erp/listing/tasks", q(p)),
    createListing: (body: Record<string, unknown>) => api.post<{ ok: boolean; id: string; status: string; listing: { title?: string; bullets?: string[] }; languages?: string[] }>("/v1/erp/listing/tasks", body),
    retryListing: (id: string) => api.post<{ ok: boolean; id: string }>(`/v1/erp/listing/tasks/${id}/retry`, {}),
    // 物流承运商（支持多家）
    carriers: () => api.get<{ carriers: CarrierRow[] }>("/v1/erp/carriers"),
    carrierAvailability: (country = "") => api.get<CarrierAvailabilityResponse>("/v1/erp/carriers/availability", q(country ? { country } : undefined)),
    yunexpressReadiness: () => api.get<YunExpressReadiness>("/v1/erp/carriers/yunexpress/readiness"),
    yunexpressProducts: () => api.get<YunExpressProductsResponse>("/v1/erp/carriers/yunexpress/products"),
    yunexpressBookBatch: (id: string, orderIds: string[] = []) =>
      api.post<YunExpressBookResult>(`/v1/erp/fulfillment/batches/${id}/yunexpress-book`, { order_ids: orderIds }),
    createCarrier: (body: Partial<CarrierRow>) =>
      api.post<{ ok: boolean; id: string; code: string }>("/v1/erp/carriers", body),
    updateCarrier: (id: string, body: Partial<CarrierRow>) =>
      api.patch<{ ok: boolean }>(`/v1/erp/carriers/${id}`, body),
    deleteCarrier: (id: string) => api.del<{ ok: boolean }>(`/v1/erp/carriers/${id}`),
    track17CarrierCatalog: (p: { q?: string; country?: string; limit?: number } = {}) =>
      api.get<{ source: string; total: number; carriers: Track17CarrierCatalogRow[] }>("/v1/erp/carriers/17track/catalog", q(p)),
    syncTrack17Carriers: (providerCodes: number[]) =>
      api.post<{ ok: boolean; created: number; updated: number; missing: number[]; total: number }>("/v1/erp/carriers/17track/sync", { provider_codes: providerCodes }),
    fulfillmentRules: () =>
      api.get<{ rules: FulfillmentRule[] }>("/v1/erp/fulfillment/rules"),
    createFulfillmentRule: (body: Omit<FulfillmentRule, "id" | "created_at" | "updated_at">) =>
      api.post<{ rule: FulfillmentRule }>("/v1/erp/fulfillment/rules", body),
    updateFulfillmentRule: (id: string, body: Partial<Omit<FulfillmentRule, "id" | "created_at" | "updated_at">>) =>
      api.patch<{ rule: FulfillmentRule }>(`/v1/erp/fulfillment/rules/${id}`, body),
    deleteFulfillmentRule: (id: string) =>
      api.del<{ ok: boolean }>(`/v1/erp/fulfillment/rules/${id}`),
    previewFulfillmentRule: (orderId: string) =>
      api.post<{ matched: boolean; order_id: string; rule: FulfillmentRule | null }>("/v1/erp/fulfillment/rules/preview", { order_id: orderId }),
    // 打单发货
    fulfillmentOrders: () => api.get<{ orders: FOrder[] }>("/v1/erp/fulfillment/orders"),
    batches: () => api.get<{ batches: BatchRow[] }>("/v1/erp/fulfillment/batches"),
    createBatch: (body: { order_ids?: string[]; carrier?: string; items?: Array<{ order_id: string; carrier: string }>; name?: string; note?: string }) =>
      api.post<{ ok: boolean; id: string; order_count: number }>("/v1/erp/fulfillment/batches", body),
    batchDetail: (id: string) => api.get<BatchDetail>(`/v1/erp/fulfillment/batches/${id}`),
    cancelBatch: (id: string) => api.post<{ ok: boolean }>(`/v1/erp/fulfillment/batches/${id}/cancel`, {}),
    shipBatch: (id: string, tracking: Record<string, string>) => api.post<{ ok: boolean; status: string; shipped: number; queued?: number }>(`/v1/erp/fulfillment/batches/${id}/ship`, { tracking }),
    // 商城运营补充：不重复实现 ERP 已有商品/采购/履约页面
    splitOrder: (orderId: string, body: { order_item_id: string; qty: number; reason?: string }) =>
      api.post<{ ok: boolean; child_order_id: string }>(`/v1/erp/orders/${orderId}/split`, body),
    mergeOrders: (body: { order_ids: string[]; reason?: string }) =>
      api.post<{ ok: boolean; order_id: string }>("/v1/erp/orders/merge", body),
    changeOrderAddress: (orderId: string, body: { address: Record<string, unknown>; reason?: string }) =>
      api.patch<{ ok: boolean; order_id: string }>(`/v1/erp/orders/${orderId}/address`, body),
    replaceOrderItem: (orderId: string, itemId: string, body: { replacement_product_id: string; reason?: string }) =>
      api.patch<{ ok: boolean; order_item_id: string }>(`/v1/erp/orders/${orderId}/items/${itemId}`, body),
    reshipOrder: (orderId: string, body: { order_item_id: string; qty?: number; reason?: string }) =>
      api.post<{ ok: boolean; child_order_id: string }>(`/v1/erp/orders/${orderId}/reship`, body),
    merchantApiKeys: () => api.get<{ keys: MerchantApiKey[] }>("/v1/erp/merchant-api-keys"),
    createMerchantApiKey: (body: { name: string; scopes: string[] }) =>
      api.post<MerchantApiKey>("/v1/erp/merchant-api-keys", body),
    setMerchantApiKeyEnabled: (id: string, enabled: boolean) =>
      api.patch<MerchantApiKey>(`/v1/erp/merchant-api-keys/${id}?enabled=${enabled}`, {}),
    revokeMerchantApiKey: (id: string) => api.del<{ ok: boolean }>(`/v1/erp/merchant-api-keys/${id}`),
    webhookSubscriptions: () => api.get<{ subscriptions: WebhookSubscription[] }>("/v1/erp/webhooks"),
    createWebhookSubscription: (body: { url: string; events: string[]; secret?: string }) =>
      api.post<WebhookSubscription>("/v1/erp/webhooks", body),
    updateWebhookSubscription: (id: string, body: { enabled?: boolean; events?: string[]; secret?: string }) =>
      api.patch<WebhookSubscription>(`/v1/erp/webhooks/${id}`, body),
    deleteWebhookSubscription: (id: string) => api.del<{ ok: boolean }>(`/v1/erp/webhooks/${id}`),
    webhookDeliveries: () => api.get<{ deliveries: WebhookDelivery[] }>("/v1/erp/webhooks/deliveries"),
    retryWebhookDelivery: (id: string) =>
      api.post<{ ok: boolean; status: string }>(`/v1/erp/webhooks/deliveries/${id}/retry`, {}),
    importPreview: (body: {
      shop_id?: string;
      source: DataTransferSource;
      rows: Array<Record<string, unknown>>;
      update_existing?: boolean;
      operation_key?: string;
    }) => api.post<DataTransferPreview>("/v1/erp/data-transfer/import/preview", body),
    importApply: (body: {
      batch_id: string;
      preview_token: string;
      input_digest?: string;
      operation_key: string;
    }) => api.post<DataTransferBatchStatus>("/v1/erp/data-transfer/import/apply", body),
    importStatus: (batchId: string) => api.get<DataTransferBatchStatus>(`/v1/erp/data-transfer/imports/${batchId}`),
    /** @deprecated Use importPreview + importApply. Kept for old deep-link clients. */
    importData: (body: Record<string, unknown>) => api.post<Record<string, unknown>>("/v1/erp/data-transfer/import", body),
    exportData: (body: Record<string, unknown>) => api.post<Record<string, unknown>>("/v1/erp/data-transfer/export", body),
    bindSite: (body: { shop_id: string; site_id: string; is_default?: boolean }) =>
      api.post<Record<string, unknown>>("/v1/erp/data-transfer/bind-site", body),
    inventorySellable: (productId: string, variantId = "") =>
      api.get<{ sellable: boolean }>(`/v1/erp/inventory-integrity/sellable/${productId}`, { variant_id: variantId }),
    setPresaleWindow: (body: Record<string, unknown>) =>
      api.put<{ ok: boolean; id: string }>("/v1/erp/inventory-integrity/presale", body),
    registerBackorder: (body: Record<string, unknown>) =>
      api.post<{ ok: boolean; backorder_id: string }>("/v1/erp/inventory-integrity/backorders", body),
    allocateLot: (body: Record<string, unknown>) =>
      api.post<{ allocated: Array<{ lot_id: string; qty: number }> }>("/v1/erp/inventory-integrity/lots/allocate", body),
    shopOrders: (p?: { status?: string; q?: string; page?: number; page_size?: number }) =>
      api.get<ShopOrderPage>("/v1/erp/shop/orders", q(p)),
    shopOrder: (id: string) => api.get<{ order: ShopOrder }>(`/v1/erp/shop/orders/${id}`),
    shopShipmentTracking: (id: string) => api.get<ShopTracking>(`/v1/erp/shop/shipments/${id}/tracking`),
    logisticsShipments: (p?: { status?: string; q?: string }) =>
      api.get<LogisticsShipmentsResponse>("/v1/erp/logistics/shipments", q(p)),
    refundShopOrder: (id: string, body?: { amount_cents?: number }) => api.post<{ ok: boolean; status: string; refund_id: string; refunded_cents: number; restocked: boolean }>(`/v1/erp/shop/orders/${id}/refund`, body ?? {}),
    shopRefundRequests: (status?: string) => api.get<{ refund_requests: ShopRefundRequest[] }>("/v1/erp/shop/refund-requests", q(status ? { status } : undefined)),
    approveShopRefund: (id: string) => api.post<{ ok: boolean; status: string; refund_id: string }>(`/v1/erp/shop/refund-requests/${id}/approve`, {}),
    rejectShopRefund: (id: string) => api.post<{ ok: boolean; status: string }>(`/v1/erp/shop/refund-requests/${id}/reject`, {}),
    shopReturnRequests: (p?: { status?: string; page?: number; page_size?: number }) =>
      api.get<{ returns: ShopReturnRequest[]; page: number; page_size: number; total: number; has_more: boolean }>("/v1/erp/shop/return-requests", q(p)),
    approveShopReturn: (id: string, body?: { return_address?: Record<string, string>; note?: string }) =>
      api.post<ShopReturnRequest>(`/v1/erp/shop/return-requests/${id}/approve`, body ?? {}),
    rejectShopReturn: (id: string, body?: { note?: string }) =>
      api.post<ShopReturnRequest>(`/v1/erp/shop/return-requests/${id}/reject`, body ?? {}),
    platformRefundRequests: (status?: string) =>
      api.get<{ refund_requests: PlatformRefundRequest[] }>("/v1/platform/refund-requests", q(status ? { status } : undefined)),
    platformReturnRequests: (status?: string) =>
      api.get<{ returns: PlatformReturnRequest[] }>("/v1/platform/returns", q(status ? { status } : undefined)),
    approvePlatformRefund: async (id: string, body: { reason: string }) =>
      api.post<PlatformRefundRequest & { ok: boolean; refund_id?: string; decision_reason?: string }>(`/v1/platform/refund-requests/${id}/approve`, { reason: refundDecisionReason(body?.reason) }),
    rejectPlatformRefund: async (id: string, body: { reason: string }) =>
      api.post<PlatformRefundRequest & { ok: boolean; decision_reason?: string }>(`/v1/platform/refund-requests/${id}/reject`, { reason: refundDecisionReason(body?.reason) }),
    approvePlatformReturn: (id: string, body?: { return_address?: Record<string, string>; note?: string }) =>
      api.post<PlatformReturnRequest>(`/v1/platform/returns/${id}/approve`, body ?? {}),
    rejectPlatformReturn: (id: string, body?: { note?: string }) =>
      api.post<PlatformReturnRequest>(`/v1/platform/returns/${id}/reject`, body ?? {}),
    platformAfterSalesAudit: async (tenantId: string) => {
      const tenant_id = typeof tenantId === "string" ? tenantId.trim() : "";
      if (!tenant_id) throw new Error("售后审计必须指定真实商家租户");
      return api.get<{ events: PlatformAuditEvent[] }>("/v1/platform/after-sales/audit", { tenant_id });
    },
    platformReviews: (p?: { status?: string; page?: number; page_size?: number }) =>
      api.get<{ reviews: PlatformReview[]; page: number; page_size: number; total: number; has_more: boolean }>("/v1/platform/reviews", q(p)),
    platformReview: (id: string) => api.get<PlatformReview>(`/v1/platform/reviews/${id}`),
    moderatePlatformReview: (id: string, body: { status: "published" | "rejected"; reason: string }) =>
      api.post<PlatformReview & { ok: boolean; decision_reason: string }>(`/v1/platform/reviews/${id}/moderate`, body),
    platformReviewAudit: (id: string) =>
      api.get<{ events: PlatformAuditEvent[] }>(`/v1/platform/reviews/${encodeURIComponent(id)}/audit`),
    shopCoupons: () => api.get<{ coupons: ShopCoupon[] }>("/v1/erp/shop/coupons"),
    createShopCoupon: (body: Record<string, unknown>) => api.post<ShopCoupon>("/v1/erp/shop/coupons", body),
    updateShopCoupon: (id: string, body: Record<string, unknown>) => api.put<ShopCoupon>(`/v1/erp/shop/coupons/${id}`, body),
    deleteShopCoupon: (id: string) => api.del<{ ok: boolean }>(`/v1/erp/shop/coupons/${id}`),
    shopCouponUsages: (id: string) => api.get<{ code: string; usages: Array<{ order_no: string; status: string; discount_cents: number; total_cents: number; currency: string; buyer_email: string; created_at: string }> }>(`/v1/erp/shop/coupons/${id}/usages`),
    supportTickets: (p?: { status?: string; sort?: "recent" | "priority"; limit?: number; offset?: number }) => api.get<{ tickets: SupportTicketRow[]; total: number }>("/v1/support/tickets", q(p)),
    supportTicket: (id: string) => api.get<SupportTicketDetail>(`/v1/support/tickets/${id}`),
    claimSupportTicket: (id: string) => api.post<SupportTicketDetail>(`/v1/support/tickets/${id}/assign`, {}),
    replySupportTicket: (id: string, body: string) => api.post<SupportTicketDetail>(`/v1/support/tickets/${id}/messages`, { body }),
    setSupportTicketStatus: (id: string, status: string) => api.post<SupportTicketDetail>(`/v1/support/tickets/${id}/status`, { status }),
    supportTemplates: (locale = "en") => api.get<{ templates: SupportTemplate[] }>("/v1/support/templates", { locale }),
    // 数据统计
    statsOverview: () => api.get<{ sold_30d: number; gmv_cents: number; profit_cents: number; pending_listing_tasks: number; top_products: TopProduct[] }>("/v1/erp/stats/overview"),
    opsHealth: () => api.get<ErpOpsHealth>("/v1/erp/ops/health"),
    erpEvents: (p?: { status?: string; page?: number; page_size?: number }) =>
      api.get<{ total: number; page: number; page_size: number; events: ErpOutboxEvent[] }>("/v1/erp/events", q(p)),
    erpAudit: (p?: { action?: string; page?: number; page_size?: number }) =>
      api.get<{ total: number; page: number; page_size: number; events: ErpAuditRecord[] }>("/v1/erp/audit", q(p)),
    statsTrend: (days = 7) => api.get<{ trend: TrendPoint[] }>("/v1/erp/stats/trend", q({ days })),
    analyticsOverview: (days = 7) => api.get<AnalyticsOverview>("/v1/erp/analytics/overview", q({ days })),
    merchantFunnel: (days = 7, market = "") => api.get<MerchantFunnel>("/v1/erp/analytics/merchant-funnel", q({ days, ...(market ? { market } : {}) })),
    statsAsk: (question: string) => api.post<{ question: string; answer: string; insights: string[] }>("/v1/erp/stats/ask", { question }),
    commerceOverview: () => api.get<CommerceOverview>("/v1/erp/commerce/overview"),
    // 3I 数据中台：目录、DQ 与标准商家报表统一走 Data API
    dataCatalog: (p?: { q?: string; asset_type?: string; limit?: number }) =>
      api.get<{ assets: Array<Record<string, unknown>>; total: number }>("/v1/data-catalog/assets", q(p)),
    dataCatalogLineage: (id: string) =>
      api.get<{ asset_id: string; edges: Array<Record<string, unknown>> }>(`/v1/data-catalog/assets/${id}/lineage`),
    dataQuality: () => api.get<{ results: Array<Record<string, unknown>> }>("/v1/data-quality/results"),
    merchantDailyReport: (p?: { date_from?: string; date_to?: string }) =>
      api.get<Record<string, unknown>>("/v1/erp/reports/daily", q(p)),
    conversionFunnelReport: (p?: { date_from?: string; date_to?: string; channel?: string }) =>
      api.get<{ stages: Array<{ stage: string; count: number; conversion_rate: number | null }> }>("/v1/erp/reports/funnel", q(p)),
    inventoryTurnoverReport: (p?: { date_from?: string; date_to?: string }) =>
      api.get<Record<string, unknown>>("/v1/erp/reports/inventory-turnover", q(p)),
    createReportSubscription: (body: Record<string, unknown>) =>
      api.post<Record<string, unknown>>("/v1/erp/reports/subscriptions", body),
    reportSubscriptions: () =>
      api.get<{ subscriptions: Array<Record<string, unknown>> }>("/v1/erp/reports/subscriptions"),
    // 网站管理
    websiteSites: () => api.get<{ sites: WebsiteSite[] }>("/v1/erp/website/sites"),
    websiteSite: (id: string) => api.get<{ site: WebsiteSite }>(`/v1/erp/website/sites/${id}`),
    createWebsiteSite: (body: Record<string, unknown>) => api.post<{ ok: boolean; id: string }>("/v1/erp/website/sites", body),
    updateWebsiteSite: (id: string, body: Record<string, unknown>) => api.put<{ ok: boolean }>(`/v1/erp/website/sites/${id}`, body),
    deleteWebsiteSite: (id: string) => api.del<{ ok: boolean }>(`/v1/erp/website/sites/${id}`),
    websitePages: (siteId?: string) => api.get<{ pages: WebsitePageRow[] }>("/v1/erp/website/pages", q(siteId ? { site_id: siteId } : undefined)),
    createWebsitePage: (body: Record<string, unknown>) => api.post<{ ok: boolean; id: string }>("/v1/erp/website/pages", body),
    updateWebsitePage: (id: string, body: Record<string, unknown>) => api.put<{ ok: boolean }>(`/v1/erp/website/pages/${id}`, body),
    deleteWebsitePage: (id: string) => api.del<{ ok: boolean }>(`/v1/erp/website/pages/${id}`),
    publishWebsitePage: (id: string, status: "draft" | "published") => api.post<{ ok: boolean; status: string }>(`/v1/erp/website/pages/${id}/publish`, { status }),
    websiteI18n: (p?: { site_id?: string; ref_type?: string; ref_id?: string }) =>
      api.get<{ items: WebsiteI18nRow[] }>("/v1/erp/website/i18n", q(p)),
    updateWebsiteI18n: (id: string, body: Record<string, unknown>) => api.put<{ ok: boolean; translated: boolean }>(`/v1/erp/website/i18n/${id}`, body),
    generateWebsiteI18n: (body: Record<string, unknown>) => api.post<{ ok: boolean; generated: number; skipped: number; failed: number; ai_enabled: boolean }>("/v1/erp/website/i18n/generate", body),
    websiteStores: (channel?: string) => api.get<{ stores: ChannelStore[] }>("/v1/erp/website/stores", q(channel ? { channel } : undefined)),
    createWebsiteStore: (body: Record<string, unknown>) => api.post<{ ok: boolean; id: string }>("/v1/erp/website/stores", body),
    updateWebsiteStore: (id: string, body: Record<string, unknown>) => api.put<{ ok: boolean }>(`/v1/erp/website/stores/${id}`, body),
    deleteWebsiteStore: (id: string) => api.del<{ ok: boolean }>(`/v1/erp/website/stores/${id}`),
    syncWebsiteStore: (id: string) => api.post<{ ok: boolean; last_sync_at: string }>(`/v1/erp/website/stores/${id}/sync`, {}),
    // SEO 优化
    websiteSeo: (siteId: string) => api.get<{ site_id: string; config: WebsiteSeoConfig }>(`/v1/erp/website/seo/${siteId}`),
    updateWebsiteSeo: (siteId: string, body: Record<string, unknown>) => api.put<{ ok: boolean }>(`/v1/erp/website/seo/${siteId}`, body),
    websiteSeoAudit: (siteId: string) => api.get<{ site_id: string; audit: SeoAudit }>(`/v1/erp/website/seo/${siteId}/audit`),
    websiteSeoSitemap: (siteId: string) => api.get<{ site_id: string; sitemap_url: string; robots_url: string; stats: { products: number; categories: number; cms_pages: number; core_pages: number } }>(`/v1/erp/website/seo/${siteId}/sitemap`),
    websiteSeoRobots: (siteId: string) => api.get<{ site_id: string; content: string; extends_platform: boolean }>(`/v1/erp/website/seo/${siteId}/robots`),
    generateWebsiteSeo: (siteId: string, body?: Record<string, unknown>) => api.post<{ ok: boolean; generated: number; skipped: number; failed: number; ai_enabled: boolean }>(`/v1/erp/website/seo/${siteId}/generate`, body ?? {}),
    // 商家店铺面板
    apacSetupSchema: () => api.get<ApacSetupSchema>("/v1/erp/apac/setup/schema"),
    apacSetup: (body: Record<string, unknown>) =>
      api.post<ApacSetupResult>("/v1/erp/apac/setup", body),
    notificationProvider: (body: Record<string, unknown>) => api.post("/v1/erp/notifications/providers", body),
    notificationPreference: (body: Record<string, unknown>) => api.put("/v1/erp/notifications/preferences", body),
    enqueueNotification: (body: Record<string, unknown>) => api.post("/v1/erp/notifications/messages", body),
    dispatchNotifications: () => api.post<{ handled: number }>("/v1/erp/notifications/dispatch", {}),
    adjustCustomerPoints: (body: Record<string, unknown>) => api.post("/v1/erp/customers/points", body),
    adjustStoreCredit: (body: Record<string, unknown>) => api.post("/v1/erp/customers/store-credit", body),
    createCustomerSubscription: (body: Record<string, unknown>) => api.post("/v1/erp/customers/subscriptions", body),
    transitionCustomerSubscription: (id: string, action: string) => api.post(`/v1/erp/customers/subscriptions/${id}/transition`, { action }),
    saveB2bPriceTier: (body: Record<string, unknown>) => api.put("/v1/erp/b2b/price-tiers", body),
    createB2bQuote: (body: Record<string, unknown>) => api.post("/v1/erp/b2b/quotes", body),
    submitB2bQuote: (id: string) => api.post(`/v1/erp/b2b/quotes/${id}/submit`, {}),
    approveB2bQuote: (id: string) => api.post(`/v1/erp/b2b/quotes/${id}/approve`, {}),
    declineB2bQuote: (id: string) => api.post(`/v1/erp/b2b/quotes/${id}/decline`, {}),
    expireB2bQuotes: () => api.post<{ expired: number }>("/v1/erp/b2b/quotes/expire", {}),
    saveApacPaymentMethod: (body: Record<string, unknown>) => api.put("/v1/erp/apac/payments/methods", body),
    apacPaymentMethods: (params?: Record<string, string | number | boolean | undefined>) => api.get("/v1/erp/apac/payments/methods", params),
    saveApacTaxRule: (body: Record<string, unknown>) => api.put("/v1/erp/apac/taxes/rules", body),
    apacTaxRate: (country: string, amount_cents = 0) => api.get("/v1/erp/apac/taxes/rate", { country, amount_cents }),
    saveApacCarrierRoute: (body: Record<string, unknown>) => api.put("/v1/erp/apac/carriers/routes", body),
    apacCarrierRoutes: (country: string, cod = false) => api.get("/v1/erp/apac/carriers/route", { country, cod }),
    erpShopProfile: () => api.get<ErpShopProfile>("/v1/erp/shop-profile"),
    shopApply: (body: { store_name: string; store_slug?: string; store_logo?: string; description?: string; contact_email?: string; store_names?: Record<string, string> }) =>
      api.post<{ ok: boolean; shop_id: string; status: string; store_slug: string }>("/v1/erp/shop-apply", body),
    // 商家结算与提现
    shopSettlement: () => api.get<ErpSettlement>("/v1/erp/settlement"),
    shopSettlementLedger: (p?: { entry_type?: string; page?: number; page_size?: number }) =>
      api.get<{ total: number; page: number; page_size: number; entries: LedgerEntry[] }>("/v1/erp/settlement/ledger", q(p)),
    shopPayouts: () => api.get<{ payouts: SellerPayout[] }>("/v1/erp/payouts"),
    requestShopPayout: (body: { amount_cents: number; currency?: string; method?: string; account_info?: string; note?: string }) =>
      api.post<{ ok: boolean; payout: SellerPayout }>("/v1/erp/payouts", body),
    // CRM（跨境 B2B 客户管理 + Agent 智能）
    crmOverview: () => api.get<CrmOverview>("/v1/erp/crm/overview"),
    crmAccounts: (search?: string, include_archived = false, page = 1, page_size = 50) => api.get<{ total: number; page: number; page_size: number; accounts: CrmAccount[] }>("/v1/erp/crm/accounts", q({ ...(search ? { search } : {}), include_archived, page, page_size })),
    crmAccount: (id: string, p?: { contacts_page?: number; contacts_page_size?: number; deals_page?: number; deals_page_size?: number }) => api.get<{ account: CrmAccount; contacts: CrmContact[]; contacts_total: number; contacts_page: number; contacts_page_size: number; deals: CrmDeal[]; deals_total: number; deals_page: number; deals_page_size: number }>(`/v1/erp/crm/accounts/${id}`, q(p)),
    createCrmAccount: (body: CrmAccountIn) => api.post<{ ok: boolean; account: CrmAccount }>("/v1/erp/crm/accounts", body),
    updateCrmAccount: (id: string, body: CrmAccountIn) => api.put<{ ok: boolean; account: CrmAccount }>(`/v1/erp/crm/accounts/${id}`, body),
    archiveCrmAccount: (id: string) => api.post<{ ok: boolean; account: CrmAccount }>(`/v1/erp/crm/accounts/${id}/archive`, {}),
    restoreCrmAccount: (id: string) => api.post<{ ok: boolean; account: CrmAccount }>(`/v1/erp/crm/accounts/${id}/restore`, {}),
    crmPipelines: (p?: { include_archived?: boolean; page?: number; page_size?: number }) => api.get<{ total: number; page: number; page_size: number; pipelines: CrmPipeline[] }>("/v1/erp/crm/pipelines", q(p)),
    createCrmPipeline: (body: CrmPipelineIn) => api.post<{ ok: boolean; pipeline: CrmPipeline }>("/v1/erp/crm/pipelines", body),
    updateCrmPipeline: (id: string, body: CrmPipelineIn) => api.put<{ ok: boolean; pipeline: CrmPipeline }>(`/v1/erp/crm/pipelines/${id}`, body),
    deleteCrmPipeline: (id: string) => api.del<{ ok: boolean; deleted_id: string }>(`/v1/erp/crm/pipelines/${id}`),
    crmPipelineStages: (pipelineId: string, p?: { include_archived?: boolean; page?: number; page_size?: number }) => api.get<{ total: number; page: number; page_size: number; stages: CrmPipelineStage[] }>(`/v1/erp/crm/pipelines/${pipelineId}/stages`, q(p)),
    createCrmPipelineStage: (pipelineId: string, body: CrmPipelineStageIn) => api.post<{ ok: boolean; stage: CrmPipelineStage }>(`/v1/erp/crm/pipelines/${pipelineId}/stages`, body),
    updateCrmPipelineStage: (pipelineId: string, stageId: string, body: CrmPipelineStageIn) => api.put<{ ok: boolean; stage: CrmPipelineStage }>(`/v1/erp/crm/pipelines/${pipelineId}/stages/${stageId}`, body),
    deleteCrmPipelineStage: (pipelineId: string, stageId: string) => api.del<{ ok: boolean; deleted_id: string }>(`/v1/erp/crm/pipelines/${pipelineId}/stages/${stageId}`),
    crmDeals: (p?: { pipeline_id?: string; stage?: string; owner_id?: string; account_id?: string; include_archived?: boolean; page?: number; page_size?: number }) => api.get<{ total: number; page: number; page_size: number; deals: CrmDeal[] }>("/v1/erp/crm/deals", q(p)),
    createCrmDeal: (body: CrmDealIn) => api.post<{ ok: boolean; deal: CrmDeal }>("/v1/erp/crm/deals", body),
    updateCrmDeal: (id: string, body: CrmDealIn) => api.put<{ ok: boolean; deal: CrmDeal }>(`/v1/erp/crm/deals/${id}`, body),
    archiveCrmDeal: (id: string) => api.post<{ ok: boolean; deal: CrmDeal }>(`/v1/erp/crm/deals/${id}/archive`, {}),
    restoreCrmDeal: (id: string) => api.post<{ ok: boolean; deal: CrmDeal }>(`/v1/erp/crm/deals/${id}/restore`, {}),
    reopenCrmDeal: (id: string, stage?: string) => api.post<{ ok: boolean; deal: CrmDeal }>(`/v1/erp/crm/deals/${id}/reopen`, stage === undefined ? {} : { stage }),
    crmPipeline: (include_archived = false, pipeline_id?: string) => api.get<CrmPipelineResponse>("/v1/erp/crm/pipeline", q({ include_archived, ...(pipeline_id ? { pipeline_id } : {}) })),
    crmDealHistory: (id: string) => api.get<{ history: Array<{ id: string; pipeline_id: string; from_pipeline_id: string; to_pipeline_id: string; from_stage: string; to_stage: string; changed_by: string; created_at: string }> }>(`/v1/erp/crm/deals/${id}/history`),
    crmContacts: (p: { search?: string; tag?: string; status?: string; segment?: string; custom_fields?: Record<string, unknown>; include_archived?: boolean; sort_field?: string; sort_direction?: "asc" | "desc"; page?: number; page_size?: number } = {}) => {
      const { custom_fields, ...rest } = p;
      return api.get<{ total: number; page: number; page_size: number; contacts: CrmContact[] }>("/v1/erp/crm/contacts", q({ ...rest, ...(custom_fields ? { custom_fields: JSON.stringify(custom_fields) } : {}) }));
    },
    crmContact: (id: string) => api.get<{ contact: CrmContact }>(`/v1/erp/crm/contacts/${id}`),
    createCrmContact: (body: CrmContactIn) => api.post<{ ok: boolean; contact: CrmContact }>("/v1/erp/crm/contacts", body),
    updateCrmContact: (id: string, body: CrmContactIn) => api.put<{ ok: boolean; contact: CrmContact }>(`/v1/erp/crm/contacts/${id}`, body),
    deleteCrmContact: (id: string) => api.del<{ ok: boolean }>(`/v1/erp/crm/contacts/${id}`),
    archiveCrmContact: (id: string) => api.post<{ ok: boolean; contact: CrmContact }>(`/v1/erp/crm/contacts/${id}/archive`, {}),
    restoreCrmContact: (id: string) => api.post<{ ok: boolean; contact: CrmContact }>(`/v1/erp/crm/contacts/${id}/restore`, {}),
    mergeCrmContact: (primaryId: string, secondaryId: string) => api.post<{ ok: boolean; primary_id: string; secondary_id: string; primary: CrmContact; merged_contact: CrmContact; redirected: Record<string, number>; membership: Record<string, string | number | null>; health_score: { primary_before: number; secondary_before: number; resolved: number; rule: "minimum" }; superseded_deliveries: number; cancelled_enrollments: number; consent: Record<string, string> }>(`/v1/erp/crm/contacts/${primaryId}/merge`, { secondary_id: secondaryId }),
    enrichCrmContact: (id: string, orders_summary = "") =>
      api.post<{ ok: boolean; contact: CrmContact; ai: Record<string, unknown> | null; ai_enabled: boolean }>(`/v1/erp/crm/contacts/${id}/enrich`, { orders_summary }),
    draftFollowup: (id: string, body: { context?: string; lang?: string }) =>
      api.post<{ ok: boolean; message: string | null; ai_enabled: boolean }>(`/v1/erp/crm/contacts/${id}/draft-followup`, body),
    nextBestAction: (id: string) =>
      api.post<{ ok: boolean; action: Record<string, unknown> | null; ai_enabled: boolean }>(`/v1/erp/crm/contacts/${id}/next-action`, {}),
    createInteraction: (body: CrmInteractionIn) => api.post<{ ok: boolean; interaction: CrmInteraction }>("/v1/erp/crm/interactions", body),
    timeline: (id: string, p?: { page?: number; page_size?: number; include_voided?: boolean }) => api.get<{ total: number; page: number; page_size: number; interactions: CrmInteraction[] }>(`/v1/erp/crm/contacts/${id}/timeline`, q(p)),
    voidInteraction: (id: string) => api.post<{ ok: boolean; interaction: CrmInteraction }>(`/v1/erp/crm/interactions/${id}/void`, {}),
    correctInteraction: (id: string, body: CrmInteractionCorrectionIn) => api.post<{ ok: boolean; interaction: CrmInteraction }>(`/v1/erp/crm/interactions/${id}/correction`, body),
    crmTasks: (p: { status?: string; priority?: string; overdue?: boolean; contact_id?: string; include_archived?: boolean; page?: number; page_size?: number } = {}) =>
      api.get<{ total: number; page: number; page_size: number; tasks: CrmTask[] }>("/v1/erp/crm/tasks", q(p)),
    createTask: (body: { contact_id: string; task_type?: string; priority?: string; due_at?: string | null; note?: string }) =>
      api.post<{ ok: boolean; task: CrmTask }>("/v1/erp/crm/tasks", body),
    updateTask: (id: string, body: { contact_id?: string; task_type?: string; done?: boolean; note?: string; priority?: string; due_at?: string | null }) =>
      api.patch<{ ok: boolean; task: CrmTask }>(`/v1/erp/crm/tasks/${id}`, body),
    bulkUpdateCrmTasks: (body: { task_ids: string[]; done: boolean }) => api.patch<{ ok: boolean; updated: number; task_ids: string[] }>("/v1/erp/crm/tasks/bulk", body),
    archiveCrmTask: (id: string) => api.post<{ ok: boolean; task: CrmTask }>(`/v1/erp/crm/tasks/${id}/archive`, {}),
    restoreCrmTask: (id: string) => api.post<{ ok: boolean; task: CrmTask }>(`/v1/erp/crm/tasks/${id}/restore`, {}),
    bulkUpdateCrmContacts: (body: { contact_ids: string[]; owner_id?: string; lifecycle_stage?: string; tags?: string[]; tag_operation?: "add" | "remove" | "replace" }) =>
      api.patch<{ ok: boolean; updated: number; contact_ids: string[] }>("/v1/erp/crm/contacts/bulk", body),
    crmContactsCsvUrl: (p?: { search?: string; tag?: string; status?: string; segment?: string; custom_fields?: Record<string, unknown>; include_archived?: boolean }) => {
      const { custom_fields, ...rest } = p ?? {};
      return api.url("/v1/erp/crm/contacts/export", q({ ...rest, ...(custom_fields ? { custom_fields: JSON.stringify(custom_fields) } : {}) }));
    },
    crmContactsImportUrl: (dryRun = true) =>
      api.url("/v1/erp/crm/contacts/import", { dry_run: dryRun }),
    crmProperties: (status = "active") => api.get<{ properties: CrmPropertyDefinition[] }>("/v1/erp/crm/properties", q({ status })),
    createCrmProperty: (body: CrmPropertyDefinitionIn) => api.post<{ ok: boolean; property: CrmPropertyDefinition }>("/v1/erp/crm/properties", body),
    updateCrmProperty: (id: string, body: CrmPropertyDefinitionIn) => api.put<{ ok: boolean; property: CrmPropertyDefinition }>(`/v1/erp/crm/properties/${id}`, body),
    deleteCrmProperty: (id: string) => api.del<{ ok: boolean; deleted: string }>(`/v1/erp/crm/properties/${id}`),
    crmSavedViews: (status = "active") => api.get<{ views: CrmSavedView[] }>("/v1/erp/crm/views", q({ status })),
    createCrmSavedView: (body: CrmSavedViewIn) => api.post<{ ok: boolean; view: CrmSavedView }>("/v1/erp/crm/views", body),
    updateCrmSavedView: (id: string, body: CrmSavedViewIn) => api.put<{ ok: boolean; view: CrmSavedView }>(`/v1/erp/crm/views/${id}`, body),
    deleteCrmSavedView: (id: string) => api.del<{ ok: boolean; deleted: string }>(`/v1/erp/crm/views/${id}`),
    // 营销运营：发送层当前为 dry-run/no-send，由后端明确返回 delivery_mode
    marketingOverview: () => api.get<MarketingOverview>("/v1/erp/marketing/overview"),
    marketingSegments: (p?: { page?: number; page_size?: number }) => api.get<{ total: number; page: number; page_size: number; segments: MarketingSegment[] }>("/v1/erp/marketing/segments", q(p)),
    createMarketingSegment: (body: Record<string, unknown>) => api.post<MarketingSegment>("/v1/erp/marketing/segments", body),
    updateMarketingSegment: (id: string, body: Record<string, unknown>) => api.put<MarketingSegment>(`/v1/erp/marketing/segments/${id}`, body),
    deleteMarketingSegment: (id: string) => api.del<{ deleted?: boolean }>(`/v1/erp/marketing/segments/${id}`),
    previewMarketingSegment: (body: { rules: Record<string, unknown> }, p?: { page?: number; page_size?: number }) => api.post<{ count?: number; member_count?: number; total?: number; page?: number; page_size?: number; members?: Array<Record<string, unknown>> }>("/v1/erp/marketing/segments/preview", body, q(p)),
    marketingSegmentMembers: (id: string, p?: { page?: number; page_size?: number }) => api.get<{ total: number; page: number; page_size: number; members: Array<Record<string, unknown>> }>(`/v1/erp/marketing/segments/${id}/members`, q(p)),
    marketingTemplates: () => api.get<{ templates: MarketingTemplate[] }>("/v1/erp/marketing/templates"),
    marketingTemplateRevisions: (id: string) => api.get<{ revisions: MarketingTemplateRevision[] }>(`/v1/erp/marketing/templates/${id}/revisions`),
    restoreMarketingTemplate: (id: string, revisionId: string) => api.post<MarketingTemplate>(`/v1/erp/marketing/templates/${id}/revisions/${revisionId}/restore`, {}),
    createMarketingTemplate: (body: Record<string, unknown>) => api.post<MarketingTemplate>("/v1/erp/marketing/templates", body),
    updateMarketingTemplate: (id: string, body: Record<string, unknown>) => api.put<MarketingTemplate>(`/v1/erp/marketing/templates/${id}`, body),
    deleteMarketingTemplate: (id: string) => api.del<{ deleted?: boolean }>(`/v1/erp/marketing/templates/${id}`),
    marketingCampaigns: (p?: { status?: string; channel?: string; from_date?: string; to_date?: string; page?: number; page_size?: number }) => api.get<{ total: number; page: number; page_size: number; campaigns: MarketingCampaign[] }>("/v1/erp/marketing/campaigns", q(p)),
    createMarketingCampaign: (body: Record<string, unknown>) => api.post<MarketingCampaign>("/v1/erp/marketing/campaigns", body),
    updateMarketingCampaign: (id: string, body: Record<string, unknown>) => api.put<MarketingCampaign>(`/v1/erp/marketing/campaigns/${id}`, body),
    deleteMarketingCampaign: (id: string) => api.del<{ deleted?: boolean }>(`/v1/erp/marketing/campaigns/${id}`),
    marketingCampaignMetrics: (id: string) => api.get<MarketingCampaignMetrics>(`/v1/erp/marketing/campaigns/${id}/metrics`),
    marketingCampaignVariantMetrics: (id: string) => api.get<{ variants?: MarketingVariantMetrics[]; variant_metrics?: MarketingVariantMetrics[] } | MarketingVariantMetrics[]>(`/v1/erp/marketing/campaigns/${id}/variant-metrics`),
    marketingCampaignDeliveries: (id: string, p?: { status?: string; page?: number; page_size?: number }) => api.get<{ total: number; page: number; page_size: number; deliveries: MarketingDelivery[] }>(`/v1/erp/marketing/campaigns/${id}/deliveries`, q(p)),
    submitMarketingProviderFeedback: (body: { delivery_id: string; contact_id: string; channel: string; provider: string; provider_receipt: string; event_key: string; feedback_type: MarketingProviderFeedback["feedback_type"]; details?: Record<string, unknown>; occurred_at?: string }) => api.post<{ delivery: MarketingDelivery; created: boolean; replayed?: boolean }>("/v1/erp/marketing/provider-feedback", body),
    transitionMarketingCampaign: (id: string, action: string, acknowledge_warnings = false) => api.post<MarketingCampaign>(`/v1/erp/marketing/campaigns/${id}/transition`, { action, acknowledge_warnings }),
    cloneMarketingCampaign: (id: string) => api.post<MarketingCampaign>(`/v1/erp/marketing/campaigns/${id}/clone`, {}),
    marketingCampaignPreflight: (id: string) => api.get<MarketingCampaignPreflight>(`/v1/erp/marketing/campaigns/${id}/preflight`),
    identityLinks: () => api.get<{ masters: IdentityLinkMaster[]; offers: IdentityLinkOffer[] }>("/v1/shop/marketplace/admin/identity-links"),
    mergeIdentityLink: (body: Record<string, unknown>) => api.post<Record<string, unknown>>("/v1/shop/marketplace/admin/identity-links/merge", body),
    unmergeIdentityLink: (id: string, body: Record<string, unknown>) => api.post<Record<string, unknown>>(`/v1/shop/marketplace/admin/identity-links/${id}/unmerge`, body),
    identityLinkHistory: (id: string) => api.get<{ history: IdentityLinkHistory[] }>(`/v1/shop/marketplace/admin/identity-links/${id}/history`),
    storefrontActivities: () => api.get<{ activities: StorefrontActivity[] }>("/v1/erp/shop/promo-rules/activities"),
    createStorefrontActivity: (body: Record<string, unknown>) => api.post<StorefrontActivity>("/v1/erp/shop/promo-rules/activities", body),
    updateStorefrontActivity: (id: string, version: number, body: Record<string, unknown>) => api.put<StorefrontActivity>(`/v1/erp/shop/promo-rules/activities/${id}?expected_version=${version}`, body),
    marketingFlows: (p?: { page?: number; page_size?: number }) => api.get<{ total: number; page: number; page_size: number; flows: MarketingFlow[] }>("/v1/erp/marketing/flows", q(p)),
    marketingTrends: (campaignId?: string) => api.get<{ trend: MarketingTrend[] }>("/v1/erp/marketing/trends", campaignId ? { campaign_id: campaignId } : undefined),
    marketingFlowEnrollments: (id: string, p?: { page?: number; page_size?: number }) => api.get<{ total: number; page: number; page_size: number; enrollments: MarketingEnrollment[] }>(`/v1/erp/marketing/flows/${id}/enrollments`, q(p)),
    retryMarketingEnrollment: (id: string) => api.post<MarketingEnrollment>(`/v1/erp/marketing/enrollments/${id}/retry`, {}),
    marketingContactConsent: (id: string) => api.get<{ consents: MarketingConsent[] }>(`/v1/erp/marketing/contacts/${id}/consent`),
    updateMarketingContactConsent: (id: string, body: { channel: string; status: string; source?: string }) => api.put<MarketingConsent>(`/v1/erp/marketing/contacts/${id}/consent`, body),
    marketingContactConsentHistory: (id: string, p?: { page?: number; page_size?: number }) => api.get<{ total: number; page: number; page_size: number; history: MarketingConsent[] }>(`/v1/erp/marketing/contacts/${id}/consent/history`, q(p)),
    marketingConsents: (p?: { channel?: string; status?: string; search?: string; page?: number; page_size?: number }) => api.get<MarketingConsentsResponse>("/v1/erp/marketing/consents", q(p)),
    marketingConsentsCsvUrl: (p?: { channel?: string; status?: string; search?: string }) => api.url("/v1/erp/marketing/consents/export", q(p)),
    marketingAudit: (p?: { page?: number; page_size?: number }) => api.get<{ total: number; page: number; page_size: number; events: MarketingAuditEvent[] }>("/v1/erp/marketing/audit", q(p)),
    createMarketingFlow: (body: Record<string, unknown>) => api.post<MarketingFlow>("/v1/erp/marketing/flows", body),
    updateMarketingFlow: (id: string, body: Record<string, unknown>) => api.put<MarketingFlow>(`/v1/erp/marketing/flows/${id}`, body),
    deleteMarketingFlow: (id: string) => api.del<{ deleted?: boolean }>(`/v1/erp/marketing/flows/${id}`),
    transitionMarketingFlow: (id: string, action: string) => api.post<MarketingFlow>(`/v1/erp/marketing/flows/${id}/transition`, { action }),
    // 商家收入报表（结算台账聚合）：JSON 预览 + CSV 导出 URL
    shopIncomeReport: (p: { period?: string; from_date?: string; to_date?: string;
      preset?: string; currency?: string; limit?: number; offset?: number }) =>
      api.get<IncomeReport>("/v1/erp/settlement/report", q(p)),
    shopIncomeReportCsvUrl: (p: { period?: string; from_date?: string; to_date?: string;
      preset?: string; currency?: string }) =>
      api.url("/v1/erp/settlement/report", q({ ...p, format: "csv" })),
  };
}
