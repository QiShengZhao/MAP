import { useQuery } from "@tanstack/react-query";
import { useI18n } from "@/i18n";
import { shopApi } from "@/api/client";
import { loadCartLabels } from "@/lib/cart-labels";
import { createContext, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { productShop } from "@/lib/product-seller";
import type { CartItem, Product, ProductVariant } from "@/api/types";
import { trackFunnel } from "@/api/track";

import { addCartItem, cartQuantity, consumePurchased, groupCart, readCart, type CartGroup } from "@/lib/cart-groups";
import type { PendingCheckoutItem } from "./pendingCheckout";

import { acceptReviewedChange, type CartReview } from "@/lib/cart-review";
import { pendingCheckoutStore } from "./pendingCheckout";

const KEY = "mapshop_cart";

interface CartValue {
  items: CartItem[];
  count: number;
  groups: CartGroup[];
  acceptReview: (review: CartReview) => void;
  consume: (purchased: PendingCheckoutItem[]) => void;
  /** Add to the seller/currency group; checkout selects one group explicitly. */
  add: (p: Product, qty?: number, variant?: ProductVariant, shop?: string, customization?: Record<string, string>, contentSourceToken?: string) => boolean;
  remove: (id: string) => void;
  setQty: (id: string, qty: number) => void;
  clear: () => void;
  notice: string;
  clearNotice: () => void;
}

const CartCtx = createContext<CartValue | null>(null);

export function CartProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<CartItem[]>(() => {
    try {
      const raw = localStorage.getItem(KEY);
      return readCart(raw);
    } catch {
      return [];
    }
  });
  const [notice, setNotice] = useState("");

  useEffect(() => {
    try {
      localStorage.setItem(KEY, JSON.stringify(items));
    } catch {
      /* ignore */
    }
  }, [items]);

  const add = (p: Product, qty = 1, variant?: ProductVariant, shop?: string, customization: Record<string, string> = {}, contentSourceToken = "") => {
    shop = productShop(p, shop);
    qty = cartQuantity(qty);
    const variantId = variant?.id || "";
    if (((p.has_variants || p.variants?.length) && !variantId)
      || (variantId && !p.variants?.some(row => row.id === variantId))) {
      setNotice(t("offers.variantUnavailable"));
      return false;
    }
    const fields = p.sale_policy?.custom_fields || [];
    if (fields.some(f => (f.required && !customization[f.key]?.trim())
      || (customization[f.key]?.length || 0) > f.max_length
      || (f.kind === 'choice' && customization[f.key] && !f.choices.includes(customization[f.key])))) {
      setNotice(t('sale.customRequired')); return false;
    }
    const relevant = items.filter(i => i.shop === shop && i.currency === p.currency);
    if (relevant.some(i => (i.sale_policy?.kind === 'subscription' || p.sale_policy?.kind === 'subscription') && i.productId !== p.id)) {
      setNotice(t('sale.separateSubscription')); return false;
    }
    setNotice("");
    const custom = Object.fromEntries(fields.map(f => [f.key, (customization[f.key] || '').trim()]));
    const fingerprint = JSON.stringify(Object.entries(custom).sort());
    const matching = items.find(i => i.productId === p.id && i.shop === shop && i.variant_id === (variantId || undefined)
      && JSON.stringify(Object.entries(i.customization || {}).sort()) === fingerprint);
    const revision = fields.length ? matching?.cart_revision || crypto.randomUUID() : undefined;
    // 埋点放在 setItems 外：StrictMode 下 updater 会被调用两次，放进去会把
    // 每次加购记成两条。四个加购入口（详情页按钮/立即购买/吸底栏/卡片快加）
    // 都汇到这里，所以这一处就覆盖全部。
    trackFunnel("add_to_cart", {
      product_id: p.id,
      variant_id: variantId,
      contentSourceToken,
    });
    setItems(prev => addCartItem(prev, {
      id: "", productId: p.id, name: p.name, slug: p.slug,
      sale_policy: p.sale_policy, customization: custom, cart_revision: revision,
      image_url: variant?.image_url || p.image_url,
      price_cents: variant?.price_cents ?? p.price_cents, currency: p.currency, qty,
      variant_id: variantId || undefined, variant_sku: variant?.sku, variant_label: variant?.label, shop,
      content_source_token: contentSourceToken || undefined,
    }));
    return true;
  };

  const remove = (id: string) => setItems((prev) => prev.filter((i) => i.id !== id));
  const setQty = (id: string, qty: number) =>
    setItems((prev) => prev.map((i) => (i.id === id ? { ...i, qty: cartQuantity(qty) } : i)));
  const clear = () => {
    setItems([]);
    setNotice("");
  };

  const acceptReview = (review: CartReview) => {
    setItems(prev => acceptReviewedChange(prev, review));
    const pending = pendingCheckoutStore.get();
    if (pending.idempotency_key && !pending.order_no) pendingCheckoutStore.clear();
  };
  const { lang, t } = useI18n();
  const labels = useQuery({
    queryKey: ["cart-labels", lang, items.map(i => [i.id, i.productId, i.shop, i.variant_id])],
    queryFn: () => loadCartLabels(items, shopApi.getCartProduct),
    enabled: items.length > 0, staleTime: 60_000, retry: false,
  });
  const displayItems = useMemo(() => items.map(item => ({ ...item, ...(labels.data?.[item.id] || {}) })), [items, labels.data]);
  const groups = useMemo(() => groupCart(displayItems), [displayItems]);
  const count = items.reduce((sum, item) => sum + item.qty, 0);
  const consume = (purchased: PendingCheckoutItem[]) => setItems(prev => consumePurchased(prev, purchased));

  return (
    <CartCtx.Provider value={{ items: displayItems, count, groups, consume, acceptReview, add, remove, setQty, clear, notice, clearNotice: () => setNotice("") }}>
      {children}
    </CartCtx.Provider>
  );
}

export function useCart() {
  const ctx = useContext(CartCtx);
  if (!ctx) throw new Error("useCart must be used within CartProvider");
  return ctx;
}
