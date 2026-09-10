import type { Product } from "../api/types";
/** One canonical seller key for cards, comparison and cart. */
export function productShop(p: Pick<Product, "seller">, explicitShop?: string) {
  const shop = explicitShop ?? p.seller?.store_slug ?? "";
  return shop === "platform" || shop === "self" ? "" : shop;
}
