import { isStoreShop, STORE_SLUG } from "./single-store.ts";
import { isStoreProduct } from "./product-seller.ts";
import type { CartItem, Product } from '../api/types';

export type CartLabel = { name: string; variant_label?: string };
/** Refresh display text only. Seller/SKU identity, prices and quantities never change. */
export async function loadCartLabels(items: CartItem[], fetchProduct: (id: string, shop?: string) => Promise<Product>) {
  const keys = new Map<string, CartItem>();
  items.filter(item => isStoreShop(item.shop)).forEach(item => keys.set(item.productId, item));
  const queue = [...keys.values()];
  const products = new Map<string, Product>();
  let index = 0;
  await Promise.all(Array.from({ length: Math.min(6, queue.length) }, async () => {
    while (index < queue.length) {
      const item = queue[index++];
      try {
        const product = await fetchProduct(item.productId, STORE_SLUG);
        if (product.id === item.productId && isStoreProduct(product)) products.set(item.productId, product);
      } catch { /* Existing label stays visible; checkout validation handles availability. */ }
    }
  }));
  const labels: Record<string, CartLabel> = {};
  for (const item of items) {
    if (!isStoreShop(item.shop)) continue;
    const product = products.get(item.productId);
    if (!product?.name) continue;
    const variant = product.variants?.find(row => row.id === item.variant_id);
    labels[item.id] = { name: product.name, variant_label: variant?.label || item.variant_label };
  }
  return labels;
}
