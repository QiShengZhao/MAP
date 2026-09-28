import type { ApiClient } from "./client";
import type { AdminProduct, AdminCategory, AdminOrder, AdminCoupon, AdminBlogPost, AdminContent, BlogProductReference } from "../types";

/** Marketplace operations only; every endpoint still requires platform-admin authorization. */
export function platformCommerceApi(api: ApiClient) {
  return {
    // 平台商城运营（/v1/platform/*，padm）
    platformProducts: () =>
      api.get<{ products: AdminProduct[]; low_stock_threshold: number }>("/v1/platform/products"),
    createPlatformProduct: (body: Partial<AdminProduct>) =>
      api.post<AdminProduct>("/v1/platform/products", body),
    updatePlatformProduct: (id: string, body: Partial<AdminProduct>) =>
      api.put<AdminProduct>(`/v1/platform/products/${id}`, body),
    deletePlatformProduct: (id: string) =>
      api.del<{ ok: boolean }>(`/v1/platform/products/${id}`),
    platformCategories: () =>
      api.get<{ categories: AdminCategory[] }>("/v1/platform/categories"),
    createPlatformCategory: (body: Partial<AdminCategory>) =>
      api.post<AdminCategory>("/v1/platform/categories", body),
    updatePlatformCategory: (id: string, body: Partial<AdminCategory>) =>
      api.put<AdminCategory>(`/v1/platform/categories/${id}`, body),
    deletePlatformCategory: (id: string) =>
      api.del<{ ok: boolean }>(`/v1/platform/categories/${id}`),
    platformOrders: (params?: { status?: string; q?: string; limit?: number; offset?: number }) =>
      api.get<{ orders: AdminOrder[]; total: number }>("/v1/platform/orders", params),
    platformCoupons: () =>
      api.get<{ coupons: AdminCoupon[] }>("/v1/platform/coupons"),
    createPlatformCoupon: (body: Partial<AdminCoupon>) =>
      api.post<AdminCoupon>("/v1/platform/coupons", body),
    updatePlatformCoupon: (id: string, body: Partial<AdminCoupon>) =>
      api.put<AdminCoupon>(`/v1/platform/coupons/${id}`, body),
    deletePlatformCoupon: (id: string) =>
      api.del<{ ok: boolean }>(`/v1/platform/coupons/${id}`),
    platformBlogPosts: () =>
      api.get<{ posts: AdminBlogPost[] }>("/v1/platform/shop/blog"),
    createPlatformBlogPost: (body: Partial<AdminBlogPost>) =>
      api.post<AdminBlogPost>("/v1/platform/shop/blog", body),
    updatePlatformBlogPost: (id: string, body: Partial<AdminBlogPost>) =>
      api.put<AdminBlogPost>(`/v1/platform/shop/blog/${id}`, body),
    platformBlogProductReferences: (id: string) =>
      api.get<{ refs: BlogProductReference[] }>(`/v1/platform/shop/blog/${id}/products`),
    replacePlatformBlogProductReferences: (id: string, refs: BlogProductReference[]) =>
      api.put<{ refs: BlogProductReference[] }>(`/v1/platform/shop/blog/${id}/products`, { refs }),
    deletePlatformBlogPost: (id: string) =>
      api.del<{ ok: boolean }>(`/v1/platform/shop/blog/${id}`),
    // 平台内容（banner / 公告 / CMS 落地页）
    platformContent: (params?: { type?: string; active?: boolean }) =>
      api.get<{ items: AdminContent[] }>("/v1/platform/content", params),
    createPlatformContent: (body: Partial<AdminContent>) =>
      api.post<AdminContent>("/v1/platform/content", body),
    updatePlatformContent: (id: string, body: Partial<AdminContent>) =>
      api.put<AdminContent>(`/v1/platform/content/${id}`, body),
    deletePlatformContent: (id: string) =>
      api.del<{ ok: boolean }>(`/v1/platform/content/${id}`),
  };
}
