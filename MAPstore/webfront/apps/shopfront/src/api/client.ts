import { currentLang } from "../i18n/locale";
export { currentLang } from "../i18n/locale";
import type { Category, Product, ProductListResult, Review, BlogPost, BlogListResult, ContentItem, ProductQuestion, CheckoutResult, CreateOrderPayload, OrderSummary, OrderDetail, ReturnRequest, MarketplaceProductsParams, ShippingQuote } from "./types";
import { session } from "./session";
import { STORE_SLUG, isStoreShop } from "@/lib/single-store";
import { isStoreProduct } from "@/lib/product-seller";
import { analyticsSessionId } from "@/lib/analytics";

export class ShopApiError extends Error {
  status?: number;
  code?: string;
  details?: Record<string, unknown>;
}

export interface StorefrontThemeResponse {
  site?: null;
  theme: Partial<Record<"primary" | "font" | "radius", string>> | null;
}

export interface StorefrontActivity {
  id: string;
  name: string;
  kind: string;
  version: number;
  starts_at: string;
  ends_at: string;
  collection_handle: string;
  market_countries: string[];
  eligibility: { requires_login?: boolean; member_tiers?: string[] };
  discount_payload: Record<string, unknown>;
}

export interface SavedSearchRecord {
  id: string;
  query: string;
  search: string;
  created_at: string;
  updated_at: string;
}

/**
 * 演示数据开关。
 *
 * 只在开发模式且显式设置 VITE_USE_MOCK=1 时生效。生产环境一律不回落——
 * 接口挂了就该显式报错，拿假商品把故障盖住会让人以为站点是好的，
 * 直到用户下单才发现商品根本不存在。
 */
// This expression is intentionally compile-time friendly: Vite replaces both
// env values during a production build, so the fallback branch is unreachable
// even if a deployment environment accidentally exports VITE_USE_MOCK=1.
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

/**
 * Demo can cover a disconnected local backend, but must never rewrite a real
 * server decision. `fetch` only rejects with TypeError when no HTTP response
 * was available (for example DNS, connection refused, or CORS); every HTTP
 * status, including 5xx, is represented by ShopApiError and stays visible.
 */
function isDemoTransportFailure(error: unknown): boolean {
  return error instanceof TypeError;
}

/** 开发演示仅在无 HTTP 响应的传输失败时回落本地 fixtures；其余错误原样抛出。 */
async function withMock<T>(real: Promise<T>, mock: (fixtures: typeof import("./mock")) => T): Promise<T> {
  if (!USE_MOCK) return real;
  try {
    return await real;
  } catch (error) {
    if (!isDemoTransportFailure(error)) throw error;
    // Vite statically removes this entire branch for production builds, so the
    // mock module and its catalog data are not emitted into production chunks.
    const fixtures = await import("./mock");
    mockState.set(true);
    return mock(fixtures);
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

export async function req<T>(
  path: string,
  opts: { method?: string; query?: Record<string, any>; body?: unknown; auth?: boolean; idempotencyKey?: string; signal?: AbortSignal } = {},
): Promise<T> {
  const { method = "GET", query, body, auth, idempotencyKey, signal } = opts;
  const lang = currentLang();
  const fullQuery: Record<string, unknown> = { ...query, lang };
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
  headers["Accept-Language"] = lang;
  if (idempotencyKey) headers["Idempotency-Key"] = idempotencyKey;
  // 只在需要鉴权的接口带令牌：公开接口带上无效令牌会被后端判为「凭据无效」
  // 直接 401，比不带更糟
  const token = auth ? session.token : "";
  if (token) headers.Authorization = `Bearer ${token}`;
  const res = await fetch(url, {
    method,
    headers: Object.keys(headers).length ? headers : undefined,
    body: body !== undefined ? JSON.stringify(body) : undefined,
    signal,
  });
  if (!res.ok) {
    if (res.status === 401 && token && token === session.token) session.clear();
    let msg = res.statusText;
    let ecode: unknown;
    let edetails: Record<string, unknown> | undefined;
    try {
      const j = await res.json();
      const detail = j.detail;
      if (detail && typeof detail === "object" && !Array.isArray(detail)) {
        msg = detail.message || detail.code || j.message || msg;
        ecode = detail.code;
        edetails = detail;
      } else {
        msg = detail || j.error?.message || j.message || msg;
        ecode = j.error?.code;
        edetails = j.error?.details;
      }
    } catch {
      /* ignore */
    }
    const e = new ShopApiError(String(msg));
    e.status = res.status;
    if (ecode) e.code = String(ecode);
    if (edetails) e.details = edetails;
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
        // Only an explicit zero identifies an empty department.
        product_count: n.product_count,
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

type ReviewSummary = { average: number; count: number };
export type ReviewFeed = { reviews: Review[]; summary?: ReviewSummary };

function toReviewFeed(response: unknown): ReviewFeed {
  if (!response || typeof response !== "object" || Array.isArray(response)) {
    throw new ShopApiError("Invalid reviews response");
  }
  const payload = response as Record<string, unknown>;
  if (!Array.isArray(payload.reviews)) throw new ShopApiError("Invalid reviews response");
  const reviews = payload.reviews.map((review) => {
    if (!review || typeof review !== "object") throw new ShopApiError("Invalid reviews response");
    const row = review as Record<string, unknown>;
    if (typeof row.id !== "string" || !Number.isInteger(row.rating) || Number(row.rating) < 1 || Number(row.rating) > 5) {
      throw new ShopApiError("Invalid reviews response");
    }
    return toReview(review);
  });
  const rawSummary = payload.summary;
  if (rawSummary === undefined || rawSummary === null) return { reviews };
  if (!rawSummary || typeof rawSummary !== "object" || Array.isArray(rawSummary)) {
    throw new ShopApiError("Invalid reviews response");
  }
  const summary = rawSummary as Record<string, unknown>;
  const average = Number(summary.average);
  const count = Number(summary.count);
  if (!Number.isFinite(average) || average < 0 || average > 5 || !Number.isInteger(count) || count < 0) {
    throw new ShopApiError("Invalid reviews response");
  }
  return { reviews, ...(count > 0 ? { summary: { average, count } } : {}) };
}

function storeParams(params?: Record<string, any>) {
  if (!isStoreShop(params?.shop)) throw new ShopApiError("Invalid store");
  return { ...params, shop: STORE_SLUG };
}

function storeProduct(p: Product) {
  if (!p || !isStoreProduct(p)) throw new ShopApiError("Invalid store product");
  return p;
}

function toProductList(r: any): ProductListResult {
  const items = pick<Product>(r, "products").map(storeProduct);
  return {
    items,
    total: total(r, items),
    fallback: r?.fallback === true,
    suggestions: pick<Product>(r, "suggestions").map(storeProduct),
    did_you_mean: typeof r?.did_you_mean === "string" ? r.did_you_mean : null,
    facets: r?.facets,
    currencies: r?.currencies,
  };
}

/** Published storefronts must receive the catalog's real product envelope.
 * A malformed 200 response is an outage, not an empty merchant catalog, and
 * a server-side fallback marker must never be rendered as published stock.
 */
function toStorefrontProductList(response: unknown): ProductListResult {
  if (!response || typeof response !== "object" || Array.isArray(response)) {
    throw new ShopApiError("Invalid storefront products response");
  }
  const payload = response as Record<string, unknown>;
  if (!Array.isArray(payload.products) || payload.fallback === true) {
    throw new ShopApiError("Invalid storefront products response");
  }
  // ERP previews use the preview token's shop, independently of the public store.
  const items = pick<Product>(payload, "products");
  return { items, total: total(payload, items) };
}

/** Public storefront theme contract: only 200 with `theme: null` means base design. */
function toStorefrontThemeResponse(response: unknown): StorefrontThemeResponse {
  if (!response || typeof response !== "object" || Array.isArray(response)) {
    throw new ShopApiError("Invalid storefront theme response");
  }
  const payload = response as Record<string, unknown>;
  if (!("theme" in payload)) throw new ShopApiError("Invalid storefront theme response");
  const site = payload.site === null ? { site: null } : {};
  const value = payload.theme;
  if (value === null) return { theme: null, ...site };
  if (typeof value !== "object" || Array.isArray(value)) {
    throw new ShopApiError("Invalid storefront theme response");
  }
  const source = value as Record<string, unknown>;
  const theme: NonNullable<StorefrontThemeResponse["theme"]> = {};
  for (const key of ["primary", "font", "radius"] as const) {
    if (source[key] === undefined) continue;
    if (typeof source[key] !== "string") throw new ShopApiError("Invalid storefront theme response");
    theme[key] = source[key];
  }
  return { theme, ...site };
}

function toContentItems(response: unknown): ContentItem[] {
  if (!response || typeof response !== "object" || Array.isArray(response)) {
    throw new ShopApiError("Invalid content response");
  }
  const items = (response as Record<string, unknown>).items;
  if (!Array.isArray(items)) throw new ShopApiError("Invalid content response");
  return items as ContentItem[];
}

/** This public batch lookup only resolves current cards, without accessing or changing saved items. */
async function getProductCards(ids: string[], signal?: AbortSignal): Promise<Product[]> {
  const unique = [...new Set(ids)];
  const products: Product[] = [];
  for (let i = 0; i < unique.length; i += 100) {
    const product_ids = unique.slice(i, i + 100);
    const data = await req<{ products: Product[] }>("/v1/shop/wishlist/products", {
      method: "POST", query: storeParams(), body: { product_ids }, signal,
    });
    if (!Array.isArray(data?.products)) throw new ShopApiError("Invalid wishlist products");
    products.push(...wishlistProducts(product_ids, data.products));
  }
  return products;
}

/**
 * 全部前端数据访问函数。路径与后端 /v1/shop/*、/v1/auth/* 对齐，
 * 响应形状在这一层归一化，页面组件只面对 types.ts 里的类型。
 */
export const shopApi = {
  subscriptionAction: (id: string, action: string, guest_token = ''): Promise<any> => req(`/v1/shop/orders/${encodeURIComponent(id)}/subscription${action ? '/' + action : ''}`, {method:'POST', body:{guest_token}, auth:true}),
  downloadOrderFile: async (orderId: string, itemId: string, guest_token: string, name: string) => {
    const response = await fetch(`/v1/shop/orders/${encodeURIComponent(orderId)}/items/${encodeURIComponent(itemId)}/download`, {
      method:'POST', headers:{'Content-Type':'application/json', ...(session.token ? {Authorization:`Bearer ${session.token}`} : {})}, body:JSON.stringify({guest_token})});
    if (!response.ok) throw new Error((await response.json()).detail || 'Download unavailable');
    const url = URL.createObjectURL(await response.blob());
    const anchor = document.createElement('a'); anchor.href=url; anchor.download=name; document.body.appendChild(anchor); anchor.click(); anchor.remove();
    setTimeout(()=>URL.revokeObjectURL(url),1000);
  },
  getCatalogSource: (shop:string,product_id:string,variant_id:string):Promise<any> => req("/v1/shop/marketplace/admin/source",{query:{shop,product_id,variant_id},auth:true}),
  getCatalogAdmin: ():Promise<any> => req('/v1/shop/marketplace/admin/products',{auth:true}),
  getCatalogOffers: (page=1, active?:boolean):Promise<any> => req('/v1/shop/marketplace/admin/offers',{query:{page,page_size:25,active},auth:true}),
  getCatalogOfferHistory: (id:string, page=1):Promise<any> => req(`/v1/shop/marketplace/admin/offers/${encodeURIComponent(id)}/history`,{query:{page,page_size:25},auth:true}),
  createCatalogMaster: (body:Record<string,unknown>) => req('/v1/shop/marketplace/admin/products',{method:'POST',body,auth:true}),
  approveCatalogOffer: (body:Record<string,unknown>) => req('/v1/shop/marketplace/admin/offers',{method:'POST',body,auth:true}),
  revokeCatalogOffer: (id:string, reason:string) => req(`/v1/shop/marketplace/admin/offers/${encodeURIComponent(id)}/revoke`,{method:'POST',body:{reason},auth:true}),
  validateCatalogOffers: (offer_ids:string[]):Promise<any> => req('/v1/shop/marketplace/admin/offers/validate',{method:'POST',body:{offer_ids},auth:true}),
  // ---------- 商品 ----------
  getCategories: (): Promise<Category[]> =>
    withMock(req<any>("/v1/shop/categories", { query: storeParams() }).then(flattenCategories), (mock) => mock.mockCategories),

  /** Storefront modules are published commerce content: never mask a transport
   * failure with development fixtures, and always scope category lookup to the
   * displayed merchant storefront. */
  getStorefrontCategories: (shop: string): Promise<Category[]> =>
    req<any>("/v1/shop/categories", { query: { shop } }).then(flattenCategories),

  /**
   * C5 店铺装修主题 token。无主题配置由成功响应的 `theme: null` 表示；
   * 网络、权限或服务错误必须拒绝，调用方据此明确标示基础主题回退。
   */
  getStorefrontTheme: (): Promise<StorefrontThemeResponse> =>
    req<unknown>("/v1/shop/storefront/theme").then(toStorefrontThemeResponse),

  getMarketplaceProducts: (params?: MarketplaceProductsParams): Promise<ProductListResult> =>
    req<any>("/v1/shop/marketplace/products", { query: { ...storeParams(params), page_size: params?.limit ?? params?.page_size ?? 24, currency: params?.currency || "USD" } }).then(toProductList),

  getProducts: (params?: Record<string, any>): Promise<ProductListResult> =>
    withMock(req<any>("/v1/shop/products", { query: storeParams(params) }).then(toProductList),
             (mock) => mock.mockProducts(params)),

  /** Published storefront collection data must fail visibly instead of using
   * mock products when its real merchant catalog is unavailable. */
  getStorefrontProducts: (params: Record<string, string | number | undefined>): Promise<ProductListResult> =>
    req<unknown>("/v1/shop/products", { query: params }).then(toStorefrontProductList),

  getProduct: (idOrSlug: string, shop?: string) =>
    withMock(req<Product>(`/v1/shop/products/${encodeURIComponent(idOrSlug)}`, {
      query: storeParams({ shop }),
    }).then(storeProduct),
             (mock) => mock.mockProduct(idOrSlug)),

  // Checkout verification must fail closed even in an explicitly enabled demo session.
  getCartProduct: (id: string, shop?: string) =>
    req<Product>(`/v1/shop/products/${encodeURIComponent(id)}`, { query: storeParams({ shop }) }).then(storeProduct),

  getShippingQuote: (country: string, items: string, shop?: string, signal?: AbortSignal, currency?: string) =>
    req<ShippingQuote>(
      "/v1/shop/quote", { query: storeParams({ country, items, shop, currency }), signal }),

  getShippingZones: () =>
    req<{ zones: Array<{ name: string; countries: string[] }> }>("/v1/shop/zones"),

  getPaymentMethods: (country: string, currency: string, shop?: string,
                      items?: string) =>
    req<{ methods: Array<{ code: string; display_name: string; kind: string; cod: boolean }> }>(
      "/v1/shop/payment-methods", { query: storeParams({ country, currency, shop, items }) }),

  getReviews: (idOrSlug: string, shop?: string): Promise<ReviewFeed> =>
    withMock(
      req<any>(`/v1/shop/products/${encodeURIComponent(idOrSlug)}/reviews`, {
        query: storeParams({ shop }),
      })
        .then(toReviewFeed),
      (mock) => ({ reviews: mock.mockReviews(idOrSlug).map(toReview) }),
    ),

  getProductQa: (idOrSlug: string, shop?: string): Promise<{ questions: ProductQuestion[] }> =>
    req<{ questions: ProductQuestion[] }>(
      `/v1/shop/ugc/products/${encodeURIComponent(idOrSlug)}/qa`,
      { query: storeParams({ shop }) }),

  askProductQuestion: (payload: { product_id: string; question: string; shop?: string }) =>
    req<{ id: string; status: string }>("/v1/shop/ugc/questions", {
      method: "POST", body: storeParams(payload), auth: true,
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
  getStorefrontActivities: (shop: string, collection: string, country = "") =>
    req<{ activities: StorefrontActivity[] }>("/v1/shop/storefront/activities", {
      query: { shop, collection, country }, auth: true,
    }),

  // ---------- 合集 / 促销 / 套装 ----------
  getCollection: (handle: string, params?: Record<string, any>): Promise<ProductListResult> =>
    withMock(
      req<any>(`/v1/shop/collections/${encodeURIComponent(handle)}`, { query: storeParams(params) })
        .then(toProductList),
      (mock) => mock.mockCollection(handle, params),
    ),

  getSaleProducts: (params?: Record<string, any>): Promise<ProductListResult> =>
    withMock(req<any>("/v1/shop/collections/sale", { query: storeParams(params) }).then(toProductList),
             (mock) => mock.mockSaleProducts(params)),

  getKits: (params?: Record<string, any>): Promise<ProductListResult> =>
    withMock(req<any>("/v1/shop/collections/kits", { query: storeParams(params) }).then(toProductList),
             (mock) => mock.mockKits(params)),

  // ---------- 晒单 / 内容 ----------
  getAllReviews: (params?: Record<string, any>): Promise<Review[]> =>
    withMock(
      req<any>("/v1/shop/reviews", { query: storeParams(params) })
        .then((r) => toReviewFeed(r).reviews),
      (mock) => mock.mockAllReviews(params),
    ),

  getBlogPosts: (params?: Record<string, any>): Promise<BlogListResult> =>
    withMock(
      req<any>("/v1/shop/blog", { query: storeParams(params) }).then((r) => {
        const items = pick<BlogPost>(r, "posts");
        return { items, total: total(r, items) };
      }),
      (mock) => mock.mockBlogPosts(params),
    ),

  getBlogPost: (slug: string) =>
    withMock(req<BlogPost>(`/v1/shop/blog/${encodeURIComponent(slug)}`, { query: storeParams() }),
             (mock) => mock.mockBlogPost(slug)),

  // ---------- 平台内容（banner / 公告 / CMS 页） ----------
  /** 免登录只读：items[]，每项含 id/handle/content_type/title/body/image_url/link_url */
  getContent: (type?: string): Promise<ContentItem[]> =>
    req<unknown>(`/v1/shop/content${type ? `?type=${encodeURIComponent(type)}` : ""}`).then(toContentItems),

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
  getWishlist: async (signal?: AbortSignal) => {
    const data = await req<{ user_id: string; product_ids: string[]; products: Product[] }>(
      "/v1/shop/wishlist", { query: storeParams(), auth: true, signal },
    );
    if (!data?.user_id || !Array.isArray(data.product_ids) || !Array.isArray(data.products)) {
      throw new ShopApiError("Invalid wishlist response");
    }
    return { ...data, products: wishlistProducts(data.product_ids, data.products) };
  },

  getProductCards,
  getWishlistProducts: getProductCards,

  addToWishlist: (product_id: string) =>
    req<{ ok: boolean }>("/v1/shop/wishlist", { method: "POST", query: storeParams(), body: { product_id }, auth: true }),

  removeFromWishlist: (product_id: string) =>
    req<{ ok: boolean }>(`/v1/shop/wishlist/${encodeURIComponent(product_id)}`,
                         { method: "DELETE", query: storeParams(), auth: true }),

  // ---------- 保存搜索（登录用户服务端持久化，游客仍走 localStorage） ----------
  getSavedSearches: (page = 1, page_size = 12): Promise<{ saved_searches: SavedSearchRecord[]; total: number; page: number; page_size: number; has_more: boolean }> =>
    req("/v1/shop/saved-searches", { query: { page, page_size }, auth: true }),
  saveSavedSearch: (payload: { query: string; search: string }) =>
    req<{ saved_search: SavedSearchRecord }>("/v1/shop/saved-searches", { method: "POST", body: payload, auth: true }),
  renameSavedSearch: (id: string, query: string) =>
    req<{ saved_search: SavedSearchRecord }>(`/v1/shop/saved-searches/${encodeURIComponent(id)}`, { method: "PATCH", body: { query }, auth: true }),
  removeSavedSearch: (id: string) =>
    req<{ ok: boolean }>(`/v1/shop/saved-searches/${encodeURIComponent(id)}`, { method: "DELETE", auth: true }),

  // ---------- 下单 ----------
  createOrder: (payload: CreateOrderPayload, idempotencyKey: string): Promise<CheckoutResult> =>
    req<CheckoutResult>("/v1/shop/orders", {
      method: "POST", body: storeParams(payload), auth: true, idempotencyKey,
    }),

  getOrders: (): Promise<{ orders: OrderSummary[] }> =>
    req<{ orders: OrderSummary[] }>("/v1/shop/orders", { auth: true }),

  getOrder: (orderId: string): Promise<OrderDetail> =>
    req<OrderDetail>(`/v1/shop/orders/${encodeURIComponent(orderId)}`, { auth: true }),

  payOrder: (orderId: string): Promise<{ order_no: string; checkout_url: string; paid?: boolean }> =>
    req<{ order_no: string; checkout_url: string; paid?: boolean }>(
      `/v1/shop/orders/${encodeURIComponent(orderId)}/pay`, { method: "POST", auth: true }),

  cancelOrder: (orderId: string): Promise<{ ok: boolean; status: string }> =>
    req<{ ok: boolean; status: string }>(
      `/v1/shop/orders/${encodeURIComponent(orderId)}/cancel`, { method: "POST", auth: true }),

  requestRefund: (orderId: string, payload: { reason: string; amount_cents?: number }): Promise<{ ok: boolean; refund_request_id: string; status: string; amount_cents: number; partial: boolean }> =>
    req<{ ok: boolean; refund_request_id: string; status: string; amount_cents: number; partial: boolean }>(
      `/v1/shop/orders/${encodeURIComponent(orderId)}/refund-request`, { method: "POST", body: payload, auth: true }),

  cancelRefund: (orderId: string): Promise<{ ok: boolean; status: string }> =>
    req<{ ok: boolean; status: string }>(
      `/v1/shop/orders/${encodeURIComponent(orderId)}/refund-request/cancel`, { method: "POST", auth: true }),

  confirmReceipt: (orderId: string): Promise<{ ok: boolean; status: string }> =>
    req<{ ok: boolean; status: string }>(
      `/v1/shop/orders/${encodeURIComponent(orderId)}/confirm-receipt`, { method: "POST", auth: true }),

  createReturn: (orderId: string, payload: { reason: string; items?: Array<{ order_item_id: string; qty: number }> }): Promise<ReturnRequest> =>
    req<ReturnRequest>(`/v1/shop/orders/${encodeURIComponent(orderId)}/returns`, {
      method: "POST", body: payload, auth: true,
    }),

  getReturns: (): Promise<{ returns: ReturnRequest[] }> =>
    req<{ returns: ReturnRequest[] }>("/v1/shop/returns", { auth: true }),

  lookupGuestOrder: (order_no: string, token: string): Promise<OrderDetail> =>
    req<OrderDetail>("/v1/shop/guest/orders/lookup", {
      method: "POST", body: { order_no, token },
    }),

  // ---------- 账户 ----------
  login: async (payload: { email: string; password: string }) => {
    const r = await req<any>("/v1/auth/login", { method: "POST", body: payload });
    if (r?.access_token) session.set(r.access_token, payload.email);
    return r;
  },
  // 注册只创建账号和租户，不签发会话；页面必须在成功后明确转回登录。
  register: (payload: { email: string; password: string; tenant_name?: string; code: string }) =>
    req<{ user_id: string; tenant_id: string }>("/v1/auth/register", { method: "POST", body: payload }),
  requestEmailCode: (email: string) =>
    req<{ sent: boolean; expires_in: number }>("/v1/auth/email-code", { method: "POST", body: { email } }),
  logout: () => session.clear(),
};

// A bare product slug cannot identify a merchant. Never link an incomplete card to the platform.
function wishlistProducts(ids: string[], products: Product[]) {
  const byId = new Map(products.map(p => [p.id, p]));
  return ids.flatMap(id => {
    const product = byId.get(id);
    if (!product || !isStoreProduct(product)) return [];
    if (!product.seller?.store_slug?.trim()) throw new ShopApiError("Missing wishlist seller");
    return [product];
  });
}

export { wishlistStore } from "./wishlist";
