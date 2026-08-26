/**
 * 买家会话：登录令牌的存取与订阅。
 *
 * 存 localStorage 而不是内存——刷新页面后购物车还在、心愿单却掉登录会让人
 * 以为收藏丢了。令牌过期由后端 401 驱动清理（见 client.ts 的 req）。
 */
const TOKEN_KEY = "mapshop_token";
const EMAIL_KEY = "mapshop_email";
const GUEST_ORDERS_KEY = "mapshop_guest_orders";

export interface GuestOrderAccess {
  order_no: string;
  token: string;
  saved_at: string;
}

type Listener = () => void;
const listeners = new Set<Listener>();

function emit() {
  listeners.forEach((l) => l());
}

export const session = {
  get token(): string {
    try {
      return localStorage.getItem(TOKEN_KEY) || "";
    } catch {
      return "";
    }
  },
  get email(): string {
    try {
      return localStorage.getItem(EMAIL_KEY) || "";
    } catch {
      return "";
    }
  },
  get isLoggedIn(): boolean {
    return !!session.token;
  },
  set(token: string, email = "") {
    try {
      localStorage.setItem(TOKEN_KEY, token);
      if (email) localStorage.setItem(EMAIL_KEY, email);
    } catch {
      /* 隐私模式下 localStorage 不可用：本次会话内仍能下单，只是刷新后要重登 */
    }
    emit();
  },
  clear() {
    try {
      localStorage.removeItem(TOKEN_KEY);
      localStorage.removeItem(EMAIL_KEY);
    } catch {
      /* ignore */
    }
    emit();
  },
  subscribe(fn: Listener) {
    listeners.add(fn);
    return () => {
      listeners.delete(fn);
    };
  },
};

/**
 * A guest token is an order credential, not merely a display value.  Retain it
 * locally immediately after the sole successful create-order response so the
 * buyer can return from hosted payment and view the order without an account.
 */
export const guestOrderStore = {
  get(): GuestOrderAccess[] {
    try {
      const value = JSON.parse(localStorage.getItem(GUEST_ORDERS_KEY) || "[]");
      return Array.isArray(value) ? value.filter((row): row is GuestOrderAccess =>
        typeof row?.order_no === "string" && typeof row?.token === "string") : [];
    } catch {
      return [];
    }
  },
  save(orderNo: string, token: string) {
    if (!orderNo || !token) return;
    const withoutCurrent = guestOrderStore.get().filter((row) => row.order_no !== orderNo);
    const next = [{ order_no: orderNo, token, saved_at: new Date().toISOString() }, ...withoutCurrent].slice(0, 10);
    try { localStorage.setItem(GUEST_ORDERS_KEY, JSON.stringify(next)); } catch { /* ignore */ }
  },
};
