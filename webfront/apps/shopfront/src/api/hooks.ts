import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, useEffect } from "react";
import { shopApi, wishlistStore } from "./client";
import { session } from "./session";

/** 当前界面语种：订阅时一并登记，后续发信按语种投递 */
function currentLang(): string {
  try {
    return localStorage.getItem("mapshop_lang") || navigator.language || "";
  } catch {
    return "";
  }
}

// ---------- 商品 / 分类 ----------
export const useCategories = () =>
  useQuery({ queryKey: ["categories"], queryFn: shopApi.getCategories, staleTime: 5 * 60_000 });

export const useProducts = (params?: Record<string, any>, enabled = true) =>
  useQuery({
    queryKey: ["products", params ?? {}],
    queryFn: () => shopApi.getProducts(params),
    staleTime: 60_000,
    enabled,
  });

export const useProduct = (idOrSlug?: string) =>
  useQuery({
    queryKey: ["product", idOrSlug],
    queryFn: () => shopApi.getProduct(idOrSlug as string),
    enabled: !!idOrSlug,
  });

export const useReviews = (idOrSlug?: string) =>
  useQuery({
    queryKey: ["reviews", idOrSlug],
    queryFn: () => shopApi.getReviews(idOrSlug as string),
    enabled: !!idOrSlug,
  });

/** 待评价清单（需登录）：后端只放行本人已妥投的订单行 */
export const useReviewableItems = () => {
  const loggedIn = useSession().isLoggedIn;
  return useQuery({
    queryKey: ["reviewable", loggedIn],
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
      body?: string; display_name?: string;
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
    queryKey: ["collection", handle, params ?? {}],
    queryFn: () => shopApi.getCollection(handle, params),
    staleTime: 60_000,
  });

export const useSaleProducts = (params?: Record<string, any>) =>
  useQuery({ queryKey: ["sale", params ?? {}], queryFn: () => shopApi.getSaleProducts(params), staleTime: 60_000 });

export const useKits = (params?: Record<string, any>) =>
  useQuery({ queryKey: ["kits", params ?? {}], queryFn: () => shopApi.getKits(params), staleTime: 60_000 });

// [后端待补] 全站评价流
export const useAllReviews = (params?: Record<string, any>) =>
  useQuery({ queryKey: ["allReviews", params ?? {}], queryFn: () => shopApi.getAllReviews(params), retry: false });

// ---------- 博客 / 资讯 ----------
export const useBlogPosts = (params?: Record<string, any>) =>
  useQuery({ queryKey: ["blog", params ?? {}], queryFn: () => shopApi.getBlogPosts(params), retry: false });

export const useBlogPost = (slug?: string) =>
  useQuery({
    queryKey: ["blogPost", slug],
    queryFn: () => shopApi.getBlogPost(slug as string),
    enabled: !!slug,
    retry: false,
  });

// ---------- 营销互动 ----------
export const useSubscribeNewsletter = () =>
  useMutation({
    mutationFn: (email: string) =>
      shopApi.subscribeNewsletter({ email, lang: currentLang() }),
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
    queryKey: ["wishlist"],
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
