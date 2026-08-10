import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, useEffect } from "react";
import { shopApi, wishlistStore } from "./client";

// ---------- 商品 / 分类 ----------
export const useCategories = () =>
  useQuery({ queryKey: ["categories"], queryFn: shopApi.getCategories, staleTime: 5 * 60_000 });

export const useProducts = (params?: Record<string, any>) =>
  useQuery({
    queryKey: ["products", params ?? {}],
    queryFn: () => shopApi.getProducts(params),
    staleTime: 60_000,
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

export const useCreateReview = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ slug, payload }: { slug: string; payload: any }) => shopApi.createReview(slug, payload),
    onSuccess: (_d, { slug }) => qc.invalidateQueries({ queryKey: ["reviews", slug] }),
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
  useMutation({ mutationFn: (email: string) => shopApi.subscribeNewsletter({ email }) });

export const useCreateReferral = () =>
  useMutation({ mutationFn: (payload: { email: string; friend_email: string }) => shopApi.createReferral(payload) });

// ---------- 心愿单（前端 localStorage 实现，后端待补 /v1/shop/wishlist/*） ----------
export const useWishlist = () => {
  const [ids, setIds] = useState<string[]>(() => wishlistStore.get());
  useEffect(() => {
    const onStorage = () => setIds(wishlistStore.get());
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, []);
  const toggle = (id: string) => setIds(wishlistStore.toggle(id));
  return { ids, has: (id: string) => ids.includes(id), toggle };
};
