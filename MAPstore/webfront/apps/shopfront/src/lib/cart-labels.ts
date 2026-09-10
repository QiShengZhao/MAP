import type { CartItem, Product } from '../api/types';

export type CartLabel = { name: string; variant_label?: string };
/** Refresh display text only. Seller/SKU identity, prices and quantities never change. */
export async function loadCartLabels(items: CartItem[], fetchProduct: (id: string, shop?: string) => Promise<Product>) {
  const keys = new Map<string, CartItem>();
  items.forEach(item => keys.set(JSON.stringify([item.shop || '', item.productId]), item));
  const queue = [...keys.values()];
  const products = new Map<string, Product>();
  let index = 0;
  await Promise.all(Array.from({ length: Math.min(6, queue.length) }, async () => {
    while (index < queue.length) {
      const item = queue[index++];
      try {
        const product = await fetchProduct(item.productId, item.shop || undefined);
        if (product.id === item.productId) products.set(JSON.stringify([item.shop || '', item.productId]), product);
      } catch { /* Existing label stays visible; checkout validation handles availability. */ }
    }
  }));
  const labels: Record<string, CartLabel> = {};
  for (const item of items) {
    const product = products.get(JSON.stringify([item.shop || '', item.productId]));
    if (!product?.name) continue;
    const variant = product.variants?.find(row => row.id === item.variant_id);
    labels[item.id] = { name: product.name, variant_label: variant?.label || item.variant_label };
  }
  return labels;
}
