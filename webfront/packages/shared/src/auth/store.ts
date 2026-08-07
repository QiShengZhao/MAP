import type { Role, TenantRef } from "../types";

export interface AuthSession {
  accessToken: string;
  refreshToken: string;
  tenantId: string;
  role: Role;
  isPlatformAdmin: boolean;
  tenants: TenantRef[];
  userEmail?: string;
}

type Listener = (s: AuthSession | null) => void;

/**
 * 框架无关的会话存储。持久化到 localStorage，支持订阅（供 React 桥接）。
 * client 与 console 各自实例化（不同 storageKey），互不干扰。
 */
export class SessionStore {
  private session: AuthSession | null = null;
  private listeners = new Set<Listener>();

  constructor(private storageKey: string) {
    this.session = this.load();
  }

  private load(): AuthSession | null {
    try {
      const raw = localStorage.getItem(this.storageKey);
      return raw ? (JSON.parse(raw) as AuthSession) : null;
    } catch {
      return null;
    }
  }

  private persist() {
    try {
      if (this.session) {
        localStorage.setItem(this.storageKey, JSON.stringify(this.session));
      } else {
        localStorage.removeItem(this.storageKey);
      }
    } catch {
      /* 存储不可用时静默降级为内存态 */
    }
  }

  get(): AuthSession | null {
    return this.session;
  }

  set(session: AuthSession | null) {
    this.session = session;
    this.persist();
    this.emit();
  }

  /** 仅更新 token（refresh 轮换后调用），保留租户/角色等其余字段。 */
  updateTokens(accessToken: string, refreshToken: string) {
    if (!this.session) return;
    this.session = { ...this.session, accessToken, refreshToken };
    this.persist();
    this.emit();
  }

  clear() {
    this.set(null);
  }

  subscribe(fn: Listener): () => void {
    this.listeners.add(fn);
    return () => this.listeners.delete(fn);
  }

  private emit() {
    for (const fn of this.listeners) fn(this.session);
  }
}
