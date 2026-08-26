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
  badges?: string[];
  variants?: ProductVariant[];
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
  /** 已按当前 UI 语种本地化的店名（后端按 ?lang= 返回） */
  store_name: string;
  store_logo?: string;
  description?: string;
  product_count: number;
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
}

export interface CheckoutResult {
  order_id: string;
  order_no: string;
  total_cents: number;
  checkout_url: string;
  expires_at?: string | null;
  guest_token?: string | null;
}

export interface OrderSummary {
  id: string;
  order_no: string;
  status: string;
  currency: string;
  total_cents: number;
  created_at: string;
  items?: Array<{ product_name: string; qty: number; unit_price_cents: number }>;
}

export interface ProductListResult {
  items: Product[];
  total: number;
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
