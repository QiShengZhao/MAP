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
}

export interface Category {
  id: string;
  name: string;
  slug?: string;
  icon?: string;
  image_url?: string;
  description?: string;
}

export interface Review {
  id: string;
  author?: string;
  rating: number;
  title?: string;
  body?: string;
  photos?: string[];
  created_at?: string;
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
