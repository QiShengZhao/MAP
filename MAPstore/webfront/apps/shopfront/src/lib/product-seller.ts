import type { Product } from "../api/types";
import { isStoreShop } from "./single-store.ts";

/** A route override cannot make a product from another store eligible. */
export function isStoreProduct(p: Pick<Product, "seller">, explicitShop?: string) {
  return isStoreShop(explicitShop) && isStoreShop(p.seller?.store_slug);
}
