import {
  createContext,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { ApiClient } from "../api/client";
import { adminApi, userApi } from "../api/endpoints";
import type { LoginResponse } from "../types";
import { SessionStore, type AuthSession } from "./store";
import { decodeJwt } from "./jwt";

export interface AuthContextValue {
  session: AuthSession | null;
  api: ApiClient;
  user: ReturnType<typeof userApi>;
  admin: ReturnType<typeof adminApi>;
  isAdmin: boolean;
  isPlatformAdmin: boolean;
  login: (email: string, password: string, tenantId?: string) => Promise<LoginResponse>;
  loginWithCode: (email: string, code: string) => Promise<LoginResponse>;
  sendEmailCode: (email: string) => Promise<{ sent: boolean; expires_in: number }>;
  register: (email: string, password: string, tenantName: string, code: string) => Promise<LoginResponse>;
  switchTenant: (tenantId: string) => Promise<void>;
  logout: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

function sessionFromLogin(r: LoginResponse, email?: string): AuthSession {
  // Commerce claims are presentation only; the server verifies live authority.
  const claims = decodeJwt(r.access_token);
  const tenants = r.tenants ?? [];
  const activeTenant = tenants.find((t) => t.id === claims?.tid);
  return {
    accessToken: r.access_token,
    refreshToken: r.refresh_token,
    tenantId: claims?.tid ?? activeTenant?.id ?? tenants[0]?.id ?? "",
    role: claims?.role ?? activeTenant?.role ?? tenants[0]?.role ?? "member",
    isPlatformAdmin: claims?.commerce_admin === true,
    tenants,
    userEmail: email,
  };
}

export interface AuthProviderProps {
  children: ReactNode;
  /** localStorage key，client 与 console 用不同值避免串号。 */
  storageKey: string;
  /** 生产环境后端域名；开发留空走 Vite proxy。 */
  baseUrl?: string;
}

export function AuthProvider({ children, storageKey, baseUrl }: AuthProviderProps) {
  const storeRef = useRef<SessionStore>();
  if (!storeRef.current) storeRef.current = new SessionStore(storageKey);
  const store = storeRef.current;

  const [session, setSession] = useState<AuthSession | null>(store.get());

  const api = useMemo(
    () =>
      new ApiClient({
        baseUrl,
        store,
        onUnauthorized: () => setSession(null),
      }),
    [baseUrl, store],
  );

  useEffect(() => store.subscribe(setSession), [store]);

  const value = useMemo<AuthContextValue>(() => {
    const u = userApi(api);
    return {
      session,
      api,
      user: u,
      admin: adminApi(api),
      isAdmin: session?.role === "owner" || session?.role === "admin",
      isPlatformAdmin: !!session?.isPlatformAdmin,
      sendEmailCode: (email) => u.sendEmailCode(email),
      login: async (email, password, tenantId) => {
        const r = await u.login(email, password, tenantId);
        store.set(sessionFromLogin(r, email));
        return r;
      },
      loginWithCode: async (email, code) => {
        const r = await u.loginWithCode(email, code);
        store.set(sessionFromLogin(r, email));
        return r;
      },
      register: async (email, password, tenantName, code) => {
        // 注册不返回 token，注册成功后立即登录。
        await u.register(email, password, tenantName, code);
        const r = await u.login(email, password);
        store.set(sessionFromLogin(r, email));
        return r;
      },
      switchTenant: async (tenantId) => {
        const r = await u.switchTenant(tenantId);
        store.set(sessionFromLogin(r, session?.userEmail));
      },
      logout: async () => {
        try {
          await u.logout();
        } catch {
          /* 即使服务端撤销失败也要清本地 */
        }
        store.clear();
      },
    };
  }, [api, session, store]);

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth 必须在 <AuthProvider> 内使用");
  return ctx;
}
