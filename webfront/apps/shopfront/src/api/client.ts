import type { Category, Product, ProductListResult, Review, BlogPost, BlogListResult } from "./types";
import {
  mockCategories,
  mockProducts,
  mockProduct,
  mockReviews,
  mockCollection,
  mockSaleProducts,
  mockKits,
  mockAllReviews,
  mockBlogPosts,
  mockBlogPost,
  mockSubscribe,
  mockReferral,
} from "./mock";

export class ShopApiError extends Error {
  status?: number;
}

/** 是否已落入 mock 演示数据（供 UI 提示「演示数据」角标） */
export const mockState = {
  active: false,
  listeners: new Set<() => void>(),
  set(v: boolean) {
    if (this.active === v) return;
    this.active = v;
    this.listeners.forEach((l) => l());
  },
  subscribe(fn: () => void) {
    this.listeners.add(fn);
    return () => { this.listeners.delete(fn); };
  },
};

/** 先请求真实后端；失败（未启动 / 网络错误 / 404 等）时自动回落本地 mock */
async function withMock<T>(real: Promise<T>, mock: () => T): Promise<T> {
  try {
    return await real;
  } catch {
    mockState.set(true);
    return mock();
  }
}

/** 把后端多种返回结构（数组 / {items} / {data}）归一化为数组 */
function normList<T>(r: any): T[] {
  if (!r) return [];
  if (Array.isArray(r)) return r as T[];
  if (Array.isArray(r.items)) return r.items as T[];
  if (Array.isArray(r.data)) return r.data as T[];
  return [];
}

async function req<T>(
  path: string,
  opts: { method?: string; query?: Record<string, any>; body?: unknown } = {},
): Promise<T> {
  const { method = "GET", query, body } = opts;
  let url = path;
  if (query) {
    const sp = new URLSearchParams();
    for (const [k, v] of Object.entries(query)) {
      if (v !== undefined && v !== null && v !== "") sp.set(k, String(v));
    }
    const s = sp.toString();
    if (s) url += (url.includes("?") ? "&" : "?") + s;
  }
  const res = await fetch(url, {
    method,
    headers: body ? { "Content-Type": "application/json" } : undefined,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  if (!res.ok) {
    let msg = res.statusText;
    try {
      const j = await res.json();
      msg = j.detail || j.message || msg;
    } catch {
      /* ignore */
    }
    const e = new ShopApiError(msg);
    e.status = res.status;
    throw e;
  }
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

/**
 * 全部前端数据访问函数。
 * 约定：路径与后端 /v1/shop/*（及 /v1/auth/*）对齐。
 * 标注 [后端待补] 的接口目前后端尚未实现，前端已写好调用与降级处理，
 * 缺口清单见 docs/backend-api-gaps.md。
 */
export const shopApi = {
  // ---------- 商品 ----------
  getCategories: () =>
    withMock(req<any>("/v1/shop/categories").then((r) => normList<Category>(r)), () => mockCategories),

  getProducts: (params?: Record<string, any>): Promise<ProductListResult> =>
    withMock(
      req<any>("/v1/shop/products", { query: params }).then((r) => ({
        items: normList<Product>(r),
        total: (r && (r.total ?? r.count)) ?? normList<Product>(r).length,
      })),
      () => mockProducts(params),
    ),

  getProduct: (idOrSlug: string) => withMock(req<Product>(`/v1/shop/products/${idOrSlug}`), () => mockProduct(idOrSlug)),

  getReviews: (idOrSlug: string): Promise<Review[]> =>
    withMock(
      req<any>(`/v1/shop/products/${idOrSlug}/reviews`).then((r) => normList<Review>(r)),
      () => mockReviews(idOrSlug),
    ),

  createReview: (idOrSlug: string, payload: { rating: number; title?: string; body?: string; author?: string }) =>
    req<Review>(`/v1/shop/products/${idOrSlug}/reviews`, { method: "POST", body: payload }),

  // ---------- 合集 / 促销 / 套装 ----------
  /** 通用合集（sale / kits / new / trending 等由 handle 区分） */
  getCollection: (handle: string, params?: Record<string, any>): Promise<ProductListResult> =>
    withMock(
      req<any>(`/v1/shop/collections/${handle}`, { query: params }).then((r) => ({
        items: normList<Product>(r),
        total: (r && (r.total ?? r.count)) ?? normList<Product>(r).length,
      })),
      () => mockCollection(handle, params),
    ),

  getSaleProducts: (params?: Record<string, any>): Promise<ProductListResult> =>
    withMock(
      req<any>("/v1/shop/products", { query: { on_sale: true, ...params } }).then((r) => ({
        items: normList<Product>(r),
        total: (r && (r.total ?? r.count)) ?? normList<Product>(r).length,
      })),
      () => mockSaleProducts(params),
    ),

  getKits: (params?: Record<string, any>): Promise<ProductListResult> =>
    withMock(
      req<any>("/v1/shop/products", { query: { collection: "kits", ...params } }).then((r) => ({
        items: normList<Product>(r),
        total: (r && (r.total ?? r.count)) ?? normList<Product>(r).length,
      })),
      () => mockKits(params),
    ),

  // [后端待补] 全站评价流（用于 /reviews 晒单页）
  getAllReviews: (params?: Record<string, any>): Promise<Review[]> =>
    withMock(req<any>("/v1/shop/reviews", { query: params }).then((r) => normList<Review>(r)), () => mockAllReviews(params)),

  // [后端待补] 博客 / 资讯（用于 /journal 列表 + 文章详情）
  getBlogPosts: (params?: Record<string, any>): Promise<BlogListResult> =>
    withMock(
      req<any>("/v1/shop/blog", { query: params }).then((r) => ({
        items: normList<BlogPost>(r),
        total: (r && (r.total ?? r.count)) ?? normList<BlogPost>(r).length,
      })),
      () => mockBlogPosts(params),
    ),

  getBlogPost: (slug: string) => withMock(req<BlogPost>(`/v1/shop/blog/${slug}`), () => mockBlogPost(slug)),

  // ---------- 营销互动 ----------
  // [后端待补] 邮件订阅
  subscribeNewsletter: (payload: { email: string; lang?: string }) =>
    withMock(
      req<{ ok: boolean }>("/v1/shop/newsletter/subscribe", { method: "POST", body: payload }),
      mockSubscribe,
    ),

  // [后端待补] 推荐有礼 / 邀请
  createReferral: (payload: { email: string; friend_email: string }) =>
    withMock(
      req<{ ok: boolean; code?: string }>("/v1/shop/referrals", { method: "POST", body: payload }),
      mockReferral,
    ),

  // ---------- 下单 ----------
  createOrder: (payload: unknown) => req<any>("/v1/shop/orders", { method: "POST", body: payload }),

  // ---------- 账户（/v1/auth/* 后端已实现） ----------
  login: (payload: { email: string; password: string }) =>
    req<any>("/v1/auth/login", { method: "POST", body: payload }),
  register: (payload: { email: string; password: string; tenant_name?: string }) =>
    req<any>("/v1/auth/register", { method: "POST", body: payload }),
  requestLoginCode: (email: string) =>
    req<any>("/v1/auth/request-code", { method: "POST", body: { email } }),
};

/**
 * 心愿单：前端先用 localStorage 实现（详见 docs/backend-api-gaps.md）。
 * 后端补充 /v1/shop/wishlist/* 后可平滑替换为服务端存储。
 */
const WISH_KEY = "mapshop_wishlist";
export const wishlistStore = {
  get(): string[] {
    try {
      return JSON.parse(localStorage.getItem(WISH_KEY) || "[]");
    } catch {
      return [];
    }
  },
  toggle(id: string): string[] {
    const cur = wishlistStore.get();
    const next = cur.includes(id) ? cur.filter((x) => x !== id) : [...cur, id];
    localStorage.setItem(WISH_KEY, JSON.stringify(next));
    return next;
  },
  has(id: string): boolean {
    return wishlistStore.get().includes(id);
  },
};
