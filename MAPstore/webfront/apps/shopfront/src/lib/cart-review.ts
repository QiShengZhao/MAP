import type { CartItem, Product } from "../api/types";

const seller = (shop?: string) => shop === "platform" || shop === "self" ? "" : shop || "";
const cartLineKey = (item: Pick<CartItem, "shop" | "currency" | "productId" | "variant_id" | "cart_revision">) =>
  JSON.stringify([seller(item.shop), item.currency, item.productId, item.variant_id || "", ...(item.cart_revision ? [item.cart_revision] : [])]);

export type CartIssue = "unavailable" | "variant" | "currency" | "stock" | "price" | "error";
export interface CartReview { item: CartItem; issue?: CartIssue; price?: number; stock?: number; nextCurrency?: string }
export function reviewCartItem(item: CartItem, product: Product): CartReview {
  if (product.id !== item.productId) return { item, issue: "unavailable" };
  const variants = product.variants || [];
  const variant = item.variant_id ? variants.find(row => row.id === item.variant_id) : undefined;
  if ((item.variant_id && !variant) || (!item.variant_id && (product.has_variants || variants.length))) return { item, issue: "variant" };
  const source = variant || product;
  const price = source.price_cents;
  const stock = ["digital", "subscription"].includes(product.sale_policy?.kind || "") ? product.purchase_limit || 99 : source.stock;
  if ((product.sale_policy?.custom_fields || []).some(f => f.required && !item.customization?.[f.key]?.trim())) return {item, issue:"unavailable"};
  if (!Number.isSafeInteger(price) || price < 0 || !Number.isSafeInteger(stock) || stock! < 0) return { item, issue: "error" };
  if (source.in_stock === false || stock! < item.qty) return { item, price, stock, issue: "stock" };
  if (product.currency !== item.currency) return { item, issue: "currency", price, stock, nextCurrency: product.currency };
  return { item, price, stock, ...(price !== item.price_cents ? { issue: "price" as const } : {}) };
}
/** Bounded reads, deduplicated per seller/product; failures never look like available stock. */
export async function reviewCart(items: CartItem[], fetchProduct: (id: string, shop?: string) => Promise<Product>): Promise<CartReview[]> {
  const requests = new Map<string, CartItem>();
  const key = (item: CartItem) => JSON.stringify([item.shop || "", item.productId]);
  items.forEach(item => requests.set(key(item), item));
  const queue = [...requests.entries()];
  const results = new Map<string, Product | "unavailable" | "error">();
  let cursor = 0;
  await Promise.all(Array.from({length: Math.min(6, queue.length)}, async () => {
    while (cursor < queue.length) {
      const [id, item] = queue[cursor++];
      try { results.set(id, await fetchProduct(item.productId, item.shop || undefined)); }
      catch (error) { results.set(id, (error as {status?: number})?.status === 404 ? "unavailable" : "error"); }
    }
  }));
  return items.map(item => {
    const result = results.get(key(item));
    return result && typeof result === "object" ? reviewCartItem(item, result) : { item, issue: result || "error" };
  });
}
/** Confirmation updates only a server-reviewed price or currency. Never accept stock/SKU/unavailable changes. */
export function acceptReviewedChange(items: CartItem[], review: CartReview): CartItem[] {
  const acceptable = review.issue === "price" || review.issue === "currency";
  if (!acceptable || !Number.isSafeInteger(review.price) || review.price! < 0) return items;
  const currency = review.issue === "currency" ? review.nextCurrency : review.item.currency;
  if (!currency || !/^[A-Z]{3}$/.test(currency)) return items;
  return items.map(item => item.id === review.item.id && item.price_cents === review.item.price_cents
    && item.currency === review.item.currency && item.productId === review.item.productId
    && item.variant_id === review.item.variant_id && item.shop === review.item.shop
    ? { ...item, id: cartLineKey({ ...item, currency }), price_cents: review.price!, currency } : item);
}

/** Backward-compatible name for callers that only expose price confirmation. */
export const acceptReviewedPrice = acceptReviewedChange;
