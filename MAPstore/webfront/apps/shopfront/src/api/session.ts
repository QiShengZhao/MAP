/**
 * 买家会话：登录令牌的存取与订阅。
 *
 * 存 localStorage 而不是内存——刷新页面后购物车还在、心愿单却掉登录会让人
 * 以为收藏丢了。令牌过期由后端 401 驱动清理（见 client.ts 的 req）。
 */
const TOKEN_KEY = "mapshop_token";
const EMAIL_KEY = "mapshop_email";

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
