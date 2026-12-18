import { createContext } from "react";
import type { CartItem, Product, ProductVariant } from "@/api/types";
import type { CartGroup } from "@/lib/cart-groups";
import type { CartReview } from "@/lib/cart-review";
import type { PendingCheckoutItem } from "./pendingCheckout";

// Keep the context identity stable when Vite refreshes the API client or translations.
interface CartValue {
  items: CartItem[];
  count: number;
  groups: CartGroup[];
  acceptReview: (review: CartReview) => void;
  consume: (purchased: PendingCheckoutItem[]) => void;
  /** Add to the seller/currency group; checkout selects one group explicitly. */
  add: (p: Product, qty?: number, variant?: ProductVariant, shop?: string, customization?: Record<string, string>, contentSourceToken?: string, shopName?: string) => boolean;
  remove: (id: string) => void;
  setQty: (id: string, qty: number) => void;
  clear: () => void;
  notice: string;
  clearNotice: () => void;
}

export const CartCtx = createContext<CartValue | null>(null);
