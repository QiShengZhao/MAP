export interface SalePolicy {
  kind?: 'physical' | 'digital' | 'subscription' | 'custom' | 'preorder';
  production_days?: number; interval?: string; interval_count?: number; dispatch_by?: string;
  digital_name?: string;
  custom_fields?: Array<{ key: string; label: string; kind: 'text' | 'choice'; required: boolean; max_length: number; choices: string[] }>;
}

// 与后端 /v1/shop/* 真实响应对齐（MAPstore storefront 字段契约）
export interface ProductVariant {
  id: string;
  label?: string;
  sku?: string;
  options?: Record<string, string>;
  price_cents: number;
  stock?: number;
  in_stock?: boolean;
  image_url?: string;
  weight_g?: number;
}

export interface ProductRating {
  average?: number;
  count?: number;
}

export interface Product {
  sale_policy?: SalePolicy;
  purchase_limit?: number;
  seller?: { tenant_id: string; store_slug: string; store_name: string };
  id: string;
  name: string;
  slug?: string;
  description?: string;
  price_cents: number;
  compare_at_price_cents?: number;
  currency: string;
  image_url?: string;
  images?: { url: string; alt?: string }[];
  rating?: ProductRating;
  stock?: number;
  in_stock?: boolean;
  category?: string;
  category_id?: string;
  badges?: string[];
  variants?: ProductVariant[];
  has_variants?: boolean;
  /** 后台维护的规格维度顺序，例如 ["Color", "Size"]。 */
  option_names?: string[];
  price_from?: boolean;
  /* 价税展示（B4）。后端总是给全这几个键，可选是为了兼容 mock 与旧缓存响应。
     price_cents 的语义没变：含税报价下它本就是含税价，不含税报价下是净价。
     display_mode 决定要不要在价格旁标「含税」——这正是 EU B2C 的合规要求。 */
  net_cents?: number;
  gross_cents?: number;
  tax_cents?: number;
  tax_rate_bps?: number;
  display_mode?: "gross" | "net";
  tax_included_in_price?: boolean;
  /** false = 平台不代收（DDU），买家收货时另付承运商 */
  tax_collected?: boolean;
  tax_kind?: string;
  created_at?: string;
  /** 运营标签，合集页按此取货 */
  tags?: string[];
  model?: ProductModel;
}

export interface ProductModel {
  attributes: Array<{ key: string; value: unknown; attribute_def_id: string }>;
  bundle_items: Array<{ child_id: string; qty: number }>;
  relations: Array<{ to_id: string; kind: "accessory" | "substitute" | "related"; sort_order: number }>;
}

export interface ProductQuestion {
  id: string;
  question: string;
  created_at: string;
  answers: Array<{ id: string; body: string; role: "merchant" | "buyer"; created_at: string }>;
}

export interface Category {
  id: string;
  name: string;
  slug?: string;
  /** 空字符串为一级部门；公开接口的 children 在客户端扁平化时补回父级。 */
  parent_id?: string;
  icon?: string;
  image_url?: string;
  description?: string;
  product_count?: number;
}

export interface Shop {
  id: string;
  store_slug: string;
  tenant_id?: string;
  is_self_operated?: boolean;
  /** Catalog's original brand name, independent of the translated display name. */
  brand_name?: string;
  /** 已按当前 UI 语种本地化的店名（后端按 ?lang= 返回） */
  store_name: string;
  store_logo?: string;
  description?: string;
  product_count: number;
  preview?: { name: string; image_url?: string; category?: string };
}

export interface Review {
  id: string;
  author?: string;
  rating: number;
  title?: string;
  body?: string;
  photos?: string[];
  created_at?: string;
  /** 商家回复 */
  reply?: string;
  /** 晒单墙用：评价所属商品（商品页的评价列表不带这几个字段） */
  product_id?: string;
  product_name?: string;
  product_image_url?: string;
}

/** 待评价订单行：后端只允许对本人已妥投的订单行写评价 */
export interface ReviewableItem {
  order_item_id: string;
  order_id: string;
  order_no: string;
  product_id: string;
  product_name: string;
  variant_label?: string;
}

export interface CartItem {
  customization?: Record<string, string>;
  cart_revision?: string;
  sale_policy?: SalePolicy;
  id: string;
  productId: string;
  name: string;
  image_url?: string;
  price_cents: number;
  currency: string;
  qty: number;
  slug?: string;
  variant_id?: string;
  variant_sku?: string;
  variant_label?: string;
  /** Seller store slug. Empty means the first-party platform store. */
  shop?: string;
  /** Display fallback only. Never used to identify a seller or place an order. */
  shopName?: string;
  /** Server-issued journal source capability; never treated as a sale fact. */
  content_source_token?: string;
}

export interface CheckoutResult {
  /** Canonical Order identifier from the Order service, never a display number. */
  id: string;
  order_id: string;
  order_no: string;
  total_cents: number;
  checkout_url: string;
  expires_at?: string | null;
  guest_token?: string | null;
  /** Opaque, short-lived capability signed by Hume for payment_redirect only. */
  analytics_redirect_token?: string | null;
  /** Server-issued idempotency key bound to that redirect capability. */
  analytics_redirect_idempotency_key?: string | null;
}

export interface OrderItemSummary {
  id?: string;
  sale_policy?: SalePolicy;
  customization?: Record<string, string>;
  product_name: string;
  qty: number;
  unit_price_cents: number;
  variant_sku?: string;
  variant_label?: string;
}

/** Server-reported fulfillment only; independent of payment status. */
export interface FulfillmentSummary {
  status: string;
  shipment_count: number;
  delivered_shipment_count: number;
  active_shipment_count: number;
}

export interface RefundSummary {
  currency: string;
  request: { status: string; requested_cents: number; full_order_request: boolean };
  provider_verified: { receipt_count: number; cumulative_refunded_cents: number };
}

export interface OrderSummary {
  fulfillment_summary?: FulfillmentSummary;
  refund_summary?: RefundSummary;
  id: string;
  order_no: string;
  status: string;
  currency: string;
  total_cents: number;
  created_at: string;
  /** Only present when the order API freshly verifies a resumable provider session. */
  checkout_url?: string;
  paid_at?: string | null;
  items?: OrderItemSummary[];
  refund_request?: string | null;
  shipment_status?: string | null;
}

export interface ShipmentDetail {
  id: string;
  carrier: string;
  tracking_no: string;
  status: string;
  shipped_at?: string | null;
  delivered_at?: string | null;
  items: Array<{ order_item_id: string; product_name: string; qty: number }>;
  events: Array<{ occurred_at?: string | null; location: string; description: string }>;
}

export interface OrderDetail extends OrderSummary {
  subtotal_cents?: number;
  shipping_fee_cents?: number;
  discount_cents?: number;
  coupon_code?: string;
  address?: Record<string, unknown>;
  refunded_cents?: number;
  tax_cents?: number;
  duty_cents?: number;
  incoterm?: string;
  tax_collected_cents?: number;
  charges?: OrderChargeBreakdown;
  shipments?: ShipmentDetail[];
  shipment?: ShipmentDetail | null;
}

export interface ChargeFact {
  status: "confirmed" | "not_quoted" | "unknown";
  source: string;
  amount_cents: number | null;
  currency: string;
  collected?: boolean;
}

export interface OrderChargeBreakdown {
  item: ChargeFact;
  shipping: ChargeFact;
  tax: ChargeFact;
  duty: ChargeFact;
  brokerage: ChargeFact;
}

/** Opaque server-issued money facts: round-trip intact, never reconstruct. */
export interface QuoteSnapshot extends Readonly<Record<string, unknown>> {
  schema_version: 1;
  quote_id: string;
}

export interface CreateOrderPayload {
  guest_email: string;
  session_id: string;
  address: {
    name: string; country: string; line1: string; line2: string;
    city: string; state: string; zip: string; phone: string;
  };
  items: Array<{
    product_id: string; variant_id?: string; qty: number;
    customization?: Record<string, string>;
  }>;
  currency: string;
  shop?: string;
  quote_id: string;
  quote_snapshot: QuoteSnapshot;
}

export interface ShippingQuote {
  quote_id: string;
  quote_snapshot: QuoteSnapshot;
  currency: string;
  subtotal_cents: number;
  shipping_fee_cents: number;
  total_cents: number;
  zone: string;
  service_level: string;
  eta_min_business_days: number;
  eta_max_business_days: number;
  tax: {
    status: "confirmed" | "not_quoted";
    source: string;
    tax_cents: number | null;
    duty_cents: number | null;
    payable_cents: number | null;
    due_on_delivery_cents: number | null;
    collected: boolean;
    incoterm: "DDP" | "DDU";
    tax_included_in_price?: boolean;
  };
  brokerage: ChargeFact;
  charges: Record<string, ChargeFact>;
  fee_quote_complete?: boolean;
  fee_quote_block_reason?: "fee_quote_incomplete" | null;
}

export interface ReturnRequest {
  id: string;
  rma_no: string;
  order_id: string;
  status: string;
  reason: string;
  items: Array<{ order_item_id: string; qty: number }>;
  refund_amount_cents: number;
  return_address?: Record<string, unknown>;
  carrier?: string;
  tracking_no?: string;
  note?: string;
  created_at: string;
  approved_at?: string | null;
  shipped_at?: string | null;
  received_at?: string | null;
  refunded_at?: string | null;
}

export interface Offer {
  id: string;
  slug: string;
  shop: string;
  seller_name: string;
  variant_id?: string | null;
  options: Record<string, string>;
  price_cents: number;
  currency: string;
  /** Optional for older responses; absent metadata must not imply a total. */
  price_basis?: "item_price_only";
  fees?: {
    shipping: { status: "not_quoted"; amount_cents: null };
    tax: { status: "not_quoted"; amount_cents: null };
  };
}

export interface ProductListResult {
  currencies?: string[];
  items: Product[];
  total: number;
  /** Search-service zero-result contract. These are real server suggestions,
   * not client-generated recommendations. */
  fallback?: boolean;
  suggestions?: Product[];
  did_you_mean?: string | null;
  facets?: {
    categories?: Array<{ id: string; count: number }>;
    price_buckets?: Array<{ key: string; min_cents: number; max_cents?: number | null; count: number }>;
    tags?: Array<{ tag: string; count: number }>;
  };
}

/** Public marketplace catalogue filters. Price values are integer minor units and are inclusive. */
export interface MarketplaceProductsParams {
  page?: number | null;
  page_size?: number | null;
  limit?: number | null;
  currency?: string | null;
  min_price_cents?: number | null;
  max_price_cents?: number | null;
  /** Null means an omitted URL filter; req() removes it before the real request. */
  [key: string]: string | number | boolean | null | undefined;
}

export interface BlogPost {
  id: string;
  slug: string;
  title: string;
  excerpt?: string;
  body?: string;
  cover_url?: string;
  author?: string;
  published_at?: string;
  tag?: string;
}

export interface BlogListResult {
  items: BlogPost[];
  total: number;
}

/** 平台内容实体（/v1/shop/content）：banner / announcement / cms_page，已按 lang 本地化 */
export interface ContentItem {
  id: string;
  content_type: "banner" | "announcement" | "cms_page";
  handle: string;
  title: string;
  body: string;
  image_url: string;
  link_url: string;
  sort_order: number;
}
