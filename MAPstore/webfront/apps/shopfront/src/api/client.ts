import type { Category, Product, ProductListResult, Review, BlogPost, BlogListResult, Shop, ContentItem, ProductQuestion, CheckoutResult, OrderSummary } from "./types";
import { session } from "./session";
import { analyticsSessionId } from "@/lib/analytics";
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
} from "./mock";

export class ShopApiError extends Error {
  status?: number;
}

/**
 * 演示数据开关。
 *
 * 只在开发模式且显式设置 VITE_USE_MOCK=1 时生效。生产环境一律不回落——
 * 接口挂了就该显式报错，拿假商品把故障盖住会让人以为站点是好的，
 * 直到用户下单才发现商品根本不存在。
 */
const USE_MOCK = import.meta.env.DEV && import.meta.env.VITE_USE_MOCK === "1";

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

/** 开发模式下后端不可用时回落本地 mock；生产环境原样抛出 */
async function withMock<T>(real: Promise<T>, mock: () => T): Promise<T> {
  if (!USE_MOCK) return real;
  try {
    return await real;
  } catch {
    mockState.set(true);
    return mock();
  }
}

/**
 * 把后端响应归一化为数组。
 *
 * 后端每个资源用自己的具名信封（`{products: []}` / `{categories: []}` /
 * `{reviews: []}`），不是统一的 `{items: []}`。这里必须按 key 取——
 * 早期版本只认 items/data，结果解析出空数组却不报错，页面静默空白。
 */
function pick<T>(r: any, key: string): T[] {
  if (!r) return [];
  if (Array.isArray(r)) return r as T[];
  if (Array.isArray(r[key])) return r[key] as T[];
  if (Array.isArray(r.items)) return r.items as T[];
  if (Array.isArray(r.data)) return r.data as T[];
  return [];
}

function total(r: any, list: unknown[]): number {
  return (r && (r.total ?? r.count)) ?? list.length;
}

/** 当前 UI 语种（localStorage mapshop_lang，与 i18n 模块同源）；未选过语言时回退浏览器语言 */
export function currentLang(): string {
  try {
    return localStorage.getItem("mapshop_lang") || navigator.language || "";
  } catch {
    return "";
  }
}

async function req<T>(
  path: string,
  opts: { method?: string; query?: Record<string, any>; body?: unknown; auth?: boolean; idempotencyKey?: string } = {},
): Promise<T> {
  const { method = "GET", query, body, auth, idempotencyKey } = opts;
  const l = currentLang();
  const fullQuery = { ...(query ?? {}), lang: l || undefined };
  let url = path;
  if (fullQuery) {
    const sp = new URLSearchParams();
    for (const [k, v] of Object.entries(fullQuery)) {
      if (v !== undefined && v !== null && v !== "") sp.set(k, String(v));
    }
    const s = sp.toString();
    if (s) url += (url.includes("?") ? "&" : "?") + s;
  }
  const headers: Record<string, string> = {};
  if (body) headers["Content-Type"] = "application/json";
  if (l) headers["Accept-Language"] = l;
  if (idempotencyKey) headers["Idempotency-Key"] = idempotencyKey;
  // 只在需要鉴权的接口带令牌：公开接口带上无效令牌会被后端判为「凭据无效」
  // 直接 401，比不带更糟
  if (auth && session.token) headers.Authorization = `Bearer ${session.token}`;
  const res = await fetch(url, {
    method,
    headers: Object.keys(headers).length ? headers : undefined,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  if (!res.ok) {
    if (res.status === 401 && auth) session.clear();   // 令牌过期即登出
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

/** 后端分类是带 children 的两级树；前台导航与分类页查找都用扁平列表 */
function flattenCategories(r: any): Category[] {
  const out: Category[] = [];
  const walk = (nodes: any[], parentId = "") => {
    for (const n of nodes || []) {
      out.push({
        id: n.id, name: n.name, slug: n.slug,
        parent_id: parentId,
        description: n.description || "",
        product_count: n.product_count ?? 0,
      });
      if (Array.isArray(n.children) && n.children.length) walk(n.children, n.id);
    }
  };
  walk(pick<any>(r, "categories"));
  return out;
}

/** 后端评价字段 display_name，前台组件用 author */
function toReview(r: any): Review {
  return {
    id: r.id, rating: r.rating, title: r.title, body: r.body,
    author: r.display_name || r.author || "Anonymous",
    created_at: r.created_at,
    reply: r.reply || "",
    product_id: r.product_id,
    product_name: r.product_name,
    product_image_url: r.product_image_url,
  };
}

function toProductList(r: any): ProductListResult {
  const items = pick<Product>(r, "products");
  return { items, total: total(r, items) };
}

/**
 * 全部前端数据访问函数。路径与后端 /v1/shop/*、/v1/auth/* 对齐，
 * 响应形状在这一层归一化，页面组件只面对 types.ts 里的类型。
 */
export const shopApi = {
  // ---------- 商品 ----------
  getCategories: (): Promise<Category[]> =>
    withMock(req<any>("/v1/shop/categories").then(flattenCategories), () => mockCategories),

  /** C5 店铺装修主题 token：落到 CSS 变量，后台无站点时静默回落默认值 */
  getStorefrontTheme: () =>
    req<any>("/v1/shop/storefront/theme").catch(() => null),

  // ---------- 商家店铺 ----------
  /** 店铺详情（免登录）：店名按当前语种本地化（后端 ?lang=），含在售商品数 */
  getShop: (slug: string): Promise<Shop> =>
    req<any>(`/v1/shop/shops/${encodeURIComponent(slug)}`).then((r) => ({
      id: r?.shop?.id ?? "",
      store_name: r?.shop?.store_name ?? "",
      store_logo: r?.shop?.store_logo ?? "",
      description: r?.shop?.description ?? "",
      product_count: r?.shop?.product_count ?? 0,
    })),

  getProducts: (params?: Record<string, any>): Promise<ProductListResult> =>
    withMock(req<any>("/v1/shop/products", { query: params }).then(toProductList),
             () => mockProducts(params)),

  getProduct: (idOrSlug: string, shop?: string) =>
    withMock(req<Product>(`/v1/shop/products/${encodeURIComponent(idOrSlug)}`, {
      query: shop ? { shop } : undefined,
    }),
             () => mockProduct(idOrSlug)),

  getShippingQuote: (country: string, items: string, shop?: string) =>
    req<{ currency: string; subtotal_cents: number; shipping_fee_cents: number; total_cents: number;
      zone: string; service_level: string; eta_min_business_days: number;
      eta_max_business_days: number; zone_details?: { free_shipping_threshold_cents: number;
        free_shipping_max_weight_g: number }; tax: { payable_cents: number; tax_cents: number;
          duty_cents: number; due_on_delivery_cents: number; collected: boolean;
          incoterm: "DDP" | "DDU" } }>(
      "/v1/shop/quote", { query: { country, items, shop } }),

  getPaymentMethods: (country: string, currency: string, shop?: string) =>
    req<{ methods: Array<{ code: string; display_name: string; kind: string; cod: boolean }> }>(
      "/v1/shop/payment-methods", { query: { country, currency, shop } }),

  getReviews: (idOrSlug: string, shop?: string): Promise<Review[]> =>
    withMock(
      req<any>(`/v1/shop/products/${encodeURIComponent(idOrSlug)}/reviews`, {
        query: shop ? { shop } : undefined,
      })
        .then((r) => pick<any>(r, "reviews").map(toReview)),
      () => mockReviews(idOrSlug),
    ),

  getProductQa: (idOrSlug: string, shop?: string): Promise<{ questions: ProductQuestion[] }> =>
    req<{ questions: ProductQuestion[] }>(
      `/v1/shop/ugc/products/${encodeURIComponent(idOrSlug)}/qa`,
      { query: shop ? { shop } : undefined }),

  askProductQuestion: (payload: { product_id: string; question: string; shop?: string }) =>
    req<{ id: string; status: string }>("/v1/shop/ugc/questions", {
      method: "POST", body: payload, auth: true,
    }),

  /** 待评价清单：只有本人已妥投的订单行才能评价（后端强校验，防刷评） */
  getReviewableItems: () =>
    req<any>("/v1/shop/reviewable", { auth: true }).then((r) => pick<any>(r, "items")),

  createReview: (payload: {
    order_item_id: string; rating: number; title?: string;
    body?: string; display_name?: string; photos?: string[];
  }) => req<any>("/v1/shop/reviews", { method: "POST", body: payload, auth: true }),

  getStorefrontPage: (slug: string, sessionId = analyticsSessionId()) =>
    req<any>(`/v1/shop/storefront/pages/${encodeURIComponent(slug)}`, {
      query: { session_id: sessionId || undefined },
    }),

  // ---------- 合集 / 促销 / 套装 ----------
  getCollection: (handle: string, params?: Record<string, any>): Promise<ProductListResult> =>
    withMock(
      req<any>(`/v1/shop/collections/${encodeURIComponent(handle)}`, { query: params })
        .then(toProductList),
      () => mockCollection(handle, params),
    ),

  getSaleProducts: (params?: Record<string, any>): Promise<ProductListResult> =>
    withMock(req<any>("/v1/shop/collections/sale", { query: params }).then(toProductList),
             () => mockSaleProducts(params)),

  getKits: (params?: Record<string, any>): Promise<ProductListResult> =>
    withMock(req<any>("/v1/shop/collections/kits", { query: params }).then(toProductList),
             () => mockKits(params)),

  // ---------- 晒单 / 内容 ----------
  getAllReviews: (params?: Record<string, any>): Promise<Review[]> =>
    withMock(
      req<any>("/v1/shop/reviews", { query: params })
        .then((r) => pick<any>(r, "reviews").map(toReview)),
      () => mockAllReviews(params),
    ),

  getBlogPosts: (params?: Record<string, any>): Promise<BlogListResult> =>
    withMock(
      req<any>("/v1/shop/blog", { query: params }).then((r) => {
        const items = pick<BlogPost>(r, "posts");
        return { items, total: total(r, items) };
      }),
      () => mockBlogPosts(params),
    ),

  getBlogPost: (slug: string) =>
    withMock(req<BlogPost>(`/v1/shop/blog/${encodeURIComponent(slug)}`),
             () => mockBlogPost(slug)),

  // ---------- 平台内容（banner / 公告 / CMS 页） ----------
  /** 免登录只读：items[]，每项含 id/handle/content_type/title/body/image_url/link_url */
  getContent: (type?: string): Promise<ContentItem[]> =>
    req<any>(`/v1/shop/content${type ? `?type=${encodeURIComponent(type)}` : ""}`).then((r) => r?.items ?? []),

  // ---------- 营销互动 ----------
  subscribeNewsletter: (payload: { email: string; lang?: string }) =>
    req<{ ok: boolean }>("/v1/shop/newsletter/subscribe", { method: "POST", body: payload }),

  unsubscribeNewsletter: (payload: { email: string; lang?: string }) =>
    req<{ ok: boolean }>("/v1/shop/newsletter/unsubscribe", { method: "POST", body: payload }),

  createReferral: (payload: { email: string; friend_email: string }) =>
    req<{ ok: boolean; code?: string }>("/v1/shop/referrals", { method: "POST", body: payload }),

  /** 联系表单：落到客服工单台（免登录，不需要订单号） */
  sendContactMessage: (payload: { name?: string; email: string; subject?: string; message: string }) =>
    req<{ ok: boolean; ticket_id: string }>("/v1/shop/contact", { method: "POST", body: payload }),

  // ---------- 心愿单（登录用户走服务端，游客走 localStorage） ----------
  getWishlist: (): Promise<{ product_ids: string[]; products: Product[] }> =>
    req<any>("/v1/shop/wishlist", { auth: true }).then((r) => ({
      product_ids: r?.product_ids ?? [],
      products: pick<Product>(r, "products"),
    })),

  addToWishlist: (product_id: string) =>
    req<{ ok: boolean }>("/v1/shop/wishlist", { method: "POST", body: { product_id }, auth: true }),

  removeFromWishlist: (product_id: string) =>
    req<{ ok: boolean }>(`/v1/shop/wishlist/${encodeURIComponent(product_id)}`,
                         { method: "DELETE", auth: true }),

  // ---------- 下单 ----------
  createOrder: (payload: unknown, idempotencyKey: string): Promise<CheckoutResult> =>
    req<CheckoutResult>("/v1/shop/orders", {
      method: "POST", body: payload, auth: true, idempotencyKey,
    }),

  getOrders: (): Promise<{ orders: OrderSummary[] }> =>
    req<{ orders: OrderSummary[] }>("/v1/shop/orders", { auth: true }),

  lookupGuestOrder: (order_no: string, token: string): Promise<OrderSummary> =>
    req<OrderSummary>("/v1/shop/guest/orders/lookup", {
      method: "POST", body: { order_no, token },
    }),

  // ---------- 账户 ----------
  login: async (payload: { email: string; password: string }) => {
    const r = await req<any>("/v1/auth/login", { method: "POST", body: payload });
    if (r?.access_token) session.set(r.access_token, payload.email);
    return r;
  },
  register: async (payload: { email: string; password: string; tenant_name?: string }) => {
    const r = await req<any>("/v1/auth/register", { method: "POST", body: payload });
    if (r?.access_token) session.set(r.access_token, payload.email);
    return r;
  },
  requestLoginCode: (email: string) =>
    req<any>("/v1/auth/request-code", { method: "POST", body: { email } }),
  logout: () => session.clear(),
};

/**
 * 游客心愿单：未登录时的本地兜底。登录后由 useWishlist 合并上传到服务端，
 * 否则用户登录前收藏的东西会凭空消失。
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
  set(ids: string[]) {
    try {
      localStorage.setItem(WISH_KEY, JSON.stringify(ids));
    } catch {
      /* ignore */
    }
  },
  toggle(id: string): string[] {
    const cur = wishlistStore.get();
    const next = cur.includes(id) ? cur.filter((x) => x !== id) : [...cur, id];
    wishlistStore.set(next);
    return next;
  },
  has(id: string): boolean {
    return wishlistStore.get().includes(id);
  },
  clear() {
    wishlistStore.set([]);
  },
};
