// 与后端 /v1/shop/* 真实响应对齐（字段命名取自现有静态商城 shop.js）
export interface ProductVariant {
  id: string;
  label?: string;
  sku?: string;
  price_cents: number;
  stock?: number;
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
  price_from?: boolean;
  created_at?: string;
  /** 运营标签，合集页按此取货 */
  tags?: string[];
}

export interface Category {
  id: string;
  name: string;
  slug?: string;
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
