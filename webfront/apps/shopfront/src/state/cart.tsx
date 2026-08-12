import { createContext, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import type { CartItem, Product } from "@/api/types";
import { trackFunnel } from "@/api/track";

const KEY = "mapshop_cart";

interface CartValue {
  items: CartItem[];
  count: number;
  subtotalCents: number;
  currency: string;
  add: (p: Product, qty?: number) => void;
  remove: (id: string) => void;
  setQty: (id: string, qty: number) => void;
  clear: () => void;
}

const CartCtx = createContext<CartValue | null>(null);

export function CartProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<CartItem[]>(() => {
    try {
      const raw = localStorage.getItem(KEY);
      return raw ? (JSON.parse(raw) as CartItem[]) : [];
    } catch {
      return [];
    }
  });

  useEffect(() => {
    try {
      localStorage.setItem(KEY, JSON.stringify(items));
    } catch {
      /* ignore */
    }
  }, [items]);

  const add = (p: Product, qty = 1) => {
    // 埋点放在 setItems 外：StrictMode 下 updater 会被调用两次，放进去会把
    // 每次加购记成两条。四个加购入口（详情页按钮/立即购买/吸底栏/卡片快加）
    // 都汇到这里，所以这一处就覆盖全部。
    trackFunnel("add_to_cart", {
      product_id: p.id,
      meta: { qty, price_cents: p.price_cents, currency: p.currency },
    });
    setItems((prev) => {
      const existing = prev.find((i) => i.productId === p.id);
      if (existing) {
        return prev.map((i) => (i.productId === p.id ? { ...i, qty: i.qty + qty } : i));
      }
      return [
        ...prev,
        {
          id: p.id + (p.variants?.[0]?.id ?? ""),
          productId: p.id,
          name: p.name,
          slug: p.slug,
          image_url: p.image_url,
          price_cents: p.price_cents,
          currency: p.currency,
          qty,
        },
      ];
    });
  };

  const remove = (id: string) => setItems((prev) => prev.filter((i) => i.id !== id));
  const setQty = (id: string, qty: number) =>
    setItems((prev) => prev.map((i) => (i.id === id ? { ...i, qty: Math.max(1, qty) } : i)));
  const clear = () => setItems([]);

  const { count, subtotalCents, currency } = useMemo(() => {
    const c = items.reduce((s, i) => s + i.qty, 0);
    const sub = items.reduce((s, i) => s + i.qty * i.price_cents, 0);
    return { count: c, subtotalCents: sub, currency: items[0]?.currency ?? "USD" };
  }, [items]);

  return (
    <CartCtx.Provider value={{ items, count, subtotalCents, currency, add, remove, setQty, clear }}>
      {children}
    </CartCtx.Provider>
  );
}

export function useCart() {
  const ctx = useContext(CartCtx);
  if (!ctx) throw new Error("useCart must be used within CartProvider");
  return ctx;
}
