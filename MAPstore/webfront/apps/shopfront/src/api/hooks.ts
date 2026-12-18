import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, useEffect } from "react";
import { shopApi, currentLang, wishlistStore } from "./client";
import type { MarketplaceProductsParams } from "./types";
import { session } from "./session";

// ---------- 商品 / 分类 ----------
export function useSellerShop(shop: string | undefined, lang: string) {
  // The cart represents the platform as an empty slug. Its public shop uses "platform".
  const slug = shop === "" || shop === "self" ? "platform" : shop;
  return useQuery({
    queryKey: ["product-seller-shop", slug, lang],
    queryFn: () => shopApi.getShop(slug!),
    enabled: Boolean(slug), staleTime: 60_000, retry: false,
  });
}

export const useMarketplaceProducts = (params?: MarketplaceProductsParams, enabled = true) =>
  useQuery({ queryKey: ["marketplace-products", currentLang(), params ?? {}],
    queryFn: () => shopApi.getMarketplaceProducts(params), enabled, staleTime: 0, retry: false });

export const useCategories = () =>
  useQuery({ queryKey: ["categories", currentLang()], queryFn: shopApi.getCategories, staleTime: 5 * 60_000, retry: false });

export const useProducts = (params?: Record<string, any>, enabled = true) =>
  useQuery({
    queryKey: ["products", currentLang(), params ?? {}],
    queryFn: () => shopApi.getProducts(params),
    staleTime: 60_000,
    enabled,
    retry: false,
  });

/** Bound storefront modules are tenant-specific published content.  These
 * hooks deliberately bypass the development-only mock fallback used by broad
 * shopping pages so an unavailable catalog remains an explicit error. */
export const useStorefrontCategories = (shop: string, enabled = true) =>
  useQuery({
    queryKey: ["storefront-categories", currentLang(), shop],
    queryFn: () => shopApi.getStorefrontCategories(shop),
    enabled: enabled && !!shop,
    staleTime: 5 * 60_000,
    retry: false,
  });

export const useStorefrontProducts = (params: Record<string, string | number | undefined>, enabled = true) =>
  useQuery({
    queryKey: ["storefront-products", currentLang(), params],
    queryFn: () => shopApi.getStorefrontProducts(params),
    enabled,
    staleTime: 60_000,
    retry: false,
  });

export const useStorefrontActivities = (shop: string, collection: string,
                                        country = "", enabled = true) =>
  useQuery({
    queryKey: ["storefront-activities", shop, collection, country,
      currentLang(), session.token ? "authenticated" : "guest"],
    queryFn: () => shopApi.getStorefrontActivities(shop, collection, country),
    enabled: enabled && !!shop && !!collection,
    staleTime: 30_000,
    retry: false,
  });

export const useProduct = (idOrSlug?: string, shop?: string) =>
  useQuery({
    queryKey: ["product", idOrSlug, shop, currentLang()],
    queryFn: () => shopApi.getProduct(idOrSlug as string, shop),
    enabled: !!idOrSlug,
    retry: false,
  });

export const useReviews = (idOrSlug?: string, shop?: string) =>
  useQuery({
    queryKey: ["reviews", idOrSlug, shop, currentLang()],
    queryFn: () => shopApi.getReviews(idOrSlug as string, shop),
    enabled: !!idOrSlug,
    retry: false,
  });

export const useProductQa = (idOrSlug?: string, shop?: string) =>
  useQuery({
    queryKey: ["product-qa", idOrSlug, shop, currentLang()],
    queryFn: () => shopApi.getProductQa(idOrSlug as string, shop),
    enabled: !!idOrSlug,
    retry: false,
  });

export const useAskProductQuestion = (idOrSlug?: string, shop?: string) => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (payload: { product_id: string; question: string; shop?: string }) =>
      shopApi.askProductQuestion(payload),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["product-qa", idOrSlug, shop] });
    },
  });
};

/** 待评价清单（需登录）：后端只放行本人已妥投的订单行 */
export const useReviewableItems = () => {
  const loggedIn = useSession().isLoggedIn;
  return useQuery({
    queryKey: ["reviewable", loggedIn, currentLang()],
    queryFn: shopApi.getReviewableItems,
    enabled: loggedIn,
    retry: false,
  });
};

export const useCreateReview = (productId?: string) => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (payload: {
      order_item_id: string; rating: number; title?: string;
      body?: string; display_name?: string; photos?: string[];
    }) => shopApi.createReview(payload),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["reviewable"] });
      if (productId) qc.invalidateQueries({ queryKey: ["reviews", productId] });
    },
  });
};

// ---------- 合集 / 促销 / 套装 ----------
export const useCollection = (handle: string, params?: Record<string, any>) =>
  useQuery({
    queryKey: ["collection", handle, currentLang(), params ?? {}],
    queryFn: () => shopApi.getCollection(handle, params),
    staleTime: 60_000,
    retry: false,
  });

export const useSaleProducts = (params?: Record<string, any>) =>
  useQuery({ queryKey: ["sale", currentLang(), params ?? {}], queryFn: () => shopApi.getSaleProducts(params), staleTime: 60_000, retry: false });

export const useKits = (params?: Record<string, any>) =>
  useQuery({ queryKey: ["kits", currentLang(), params ?? {}], queryFn: () => shopApi.getKits(params), staleTime: 60_000, retry: false });

// [后端待补] 全站评价流
export const useAllReviews = (params?: Record<string, any>) =>
  useQuery({ queryKey: ["allReviews", params ?? {}, currentLang()], queryFn: () => shopApi.getAllReviews(params), retry: false });

// ---------- 博客 / 资讯 ----------
export const useBlogPosts = (params?: Record<string, any>) =>
  useQuery({ queryKey: ["blog", currentLang(), params ?? {}], queryFn: () => shopApi.getBlogPosts(params), retry: false });

export const useBlogPost = (slug?: string) =>
  useQuery({
    queryKey: ["blogPost", slug, currentLang()],
    queryFn: () => shopApi.getBlogPost(slug as string),
    enabled: !!slug,
    retry: false,
  });

// ---------- 平台内容（banner / 公告 / CMS 页） ----------
export const useContent = (type?: string) =>
  useQuery({
    queryKey: ["content", type, currentLang()],
    queryFn: () => shopApi.getContent(type),
    staleTime: 60_000,
    retry: false,
  });

/** 店铺装修主题只在服务端明确返回配置时应用；失败必须让调用方可见。 */
export const useStorefrontTheme = () =>
  useQuery({
    queryKey: ["storefront-theme"],
    queryFn: shopApi.getStorefrontTheme,
    staleTime: 5 * 60_000,
    retry: false,
  });

export const useStorefrontPage = (slug?: string) =>
  useQuery({
    queryKey: ["storefront-page", slug, currentLang()],
    queryFn: () => shopApi.getStorefrontPage(slug as string),
    enabled: !!slug,
    retry: false,
  });

// ---------- 营销互动 ----------
export const useSubscribeNewsletter = () =>
  useMutation({
    mutationFn: (email: string) =>
      shopApi.subscribeNewsletter({ email, lang: currentLang() }),
  });

export const useUnsubscribeNewsletter = () =>
  useMutation({
    mutationFn: (email: string) =>
      shopApi.unsubscribeNewsletter({ email, lang: currentLang() }),
  });

export const useCreateReferral = () =>
  useMutation({ mutationFn: (payload: { email: string; friend_email: string }) => shopApi.createReferral(payload) });

export const useSendContactMessage = () =>
  useMutation({
    mutationFn: (payload: { name?: string; email: string; subject?: string; message: string }) =>
      shopApi.sendContactMessage(payload),
  });

// ---------- 会话 ----------
/** 登录态订阅：令牌变化（登录/登出/401 过期）时组件跟着刷新 */
export const useSession = () => {
  const [token, setToken] = useState(session.token);
  useEffect(() => session.subscribe(() => setToken(session.token)), []);
  return { token, isLoggedIn: !!token, email: session.email, logout: shopApi.logout };
};

export const useSavedSearches = () => {
  const { isLoggedIn } = useSession();
  const query = useQuery({
    queryKey: ["saved-searches", currentLang(), session.token ? "authenticated" : "guest"],
    queryFn: () => shopApi.getSavedSearches(), enabled: isLoggedIn, retry: false,
  });
  return { ...query, isLoggedIn, searches: query.data?.saved_searches ?? [] };
};

export const useSavedSearchMutations = () => {
  const qc = useQueryClient();
  const refresh = () => qc.invalidateQueries({ queryKey: ["saved-searches"] });
  return {
    save: useMutation({ mutationFn: shopApi.saveSavedSearch, onSuccess: refresh }),
    rename: useMutation({ mutationFn: ({ id, query }: { id: string; query: string }) => shopApi.renameSavedSearch(id, query), onSuccess: refresh }),
    remove: useMutation({ mutationFn: shopApi.removeSavedSearch, onSuccess: refresh }),
  };
};

// ---------- 心愿单 ----------
/**
 * 登录用户走服务端，游客走 localStorage。
 *
 * 首次登录时把本地收藏合并上传——不合并的话，用户登录前挑的东西会在
 * 登录那一刻凭空消失，看起来就是「收藏丢了」。
 */
export const useWishlist = () => {
  const { isLoggedIn } = useSession();
  const qc = useQueryClient();
  const [localIds, setLocalIds] = useState<string[]>(() => wishlistStore.get());

  useEffect(() => {
    const onStorage = () => setLocalIds(wishlistStore.get());
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, []);

  const server = useQuery({
    queryKey: ["wishlist", currentLang()],
    queryFn: shopApi.getWishlist,
    enabled: isLoggedIn,
    retry: false,
  });

  // 登录后一次性把游客期的收藏迁到服务端，成功后清本地，避免重复上传
  useEffect(() => {
    if (!isLoggedIn || !server.isSuccess) return;
    const pending = wishlistStore.get();
    if (!pending.length) return;
    const known = new Set(server.data?.product_ids ?? []);
    const todo = pending.filter((id) => !known.has(id));
    Promise.allSettled(todo.map((id) => shopApi.addToWishlist(id))).then(() => {
      wishlistStore.clear();
      setLocalIds([]);
      qc.invalidateQueries({ queryKey: ["wishlist"] });
    });
  }, [isLoggedIn, server.isSuccess, server.data, qc]);

  const ids = isLoggedIn ? (server.data?.product_ids ?? []) : localIds;

  const toggle = async (id: string) => {
    if (!isLoggedIn) {
      setLocalIds(wishlistStore.toggle(id));
      return;
    }
    const has = ids.includes(id);
    try {
      await (has ? shopApi.removeFromWishlist(id) : shopApi.addToWishlist(id));
    } finally {
      qc.invalidateQueries({ queryKey: ["wishlist"] });
    }
  };

  return {
    ids,
    products: server.data?.products ?? [],
    isLoggedIn,
    has: (id: string) => ids.includes(id),
    toggle,
  };
};
