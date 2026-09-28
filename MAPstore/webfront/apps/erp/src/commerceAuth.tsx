import { useQueryClient } from "@tanstack/react-query";
import {
  createContext,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import {
  ApiClient,
  SessionStore,
  decodeJwt,
  type AuthSession as SharedAuthSession,
  type LoginResponse,
} from "@shop/shared";

type AccountType = "platform_manager" | "self_operated" | "merchant";
interface AuthSession extends SharedAuthSession { accountType?: AccountType; storeAccess?: boolean }
type ErpSessionResponse = LoginResponse & { account_type: AccountType; store_access: boolean };

interface CommerceAuthContextValue {
  session: AuthSession | null;
  api: ApiClient;
  isAdmin: boolean;
  isPlatformAdmin: boolean;
  login: (email: string, password: string, tenantId?: string) => Promise<LoginResponse>;
  loginWithCode: (email: string, code: string) => Promise<LoginResponse>;
  sendEmailCode: (email: string) => Promise<{ sent: boolean; expires_in: number }>;
  register: (email: string, password: string, tenantName: string, code: string) => Promise<LoginResponse>;
  switchTenant: (tenantId: string) => Promise<void>;
  logout: () => Promise<void>;
}

const CommerceAuthContext = createContext<CommerceAuthContextValue | null>(null);

function sessionFromLogin(response: LoginResponse, email?: string): AuthSession {
  const claims = decodeJwt(response.access_token);
  const tenants = response.tenants ?? [];
  const activeTenant = tenants.find((tenant) => tenant.id === claims?.tid);
  return {
    accessToken: response.access_token,
    refreshToken: response.refresh_token,
    tenantId: claims?.tid ?? activeTenant?.id ?? tenants[0]?.id ?? "",
    role: claims?.role ?? activeTenant?.role ?? tenants[0]?.role ?? "member",
    // Commerce authority is independent of Thor's legacy platform-admin claim.
    isPlatformAdmin: claims?.commerce_admin === true,
    tenants,
    userEmail: email,
  };
}

interface CommerceAuthProviderProps {
  children: ReactNode;
  storageKey: string;
  baseUrl?: string;
}

export function CommerceAuthProvider({ children, storageKey, baseUrl }: CommerceAuthProviderProps) {
  const queryClient = useQueryClient();
  const storeRef = useRef<SessionStore>();
  if (!storeRef.current) storeRef.current = new SessionStore(storageKey);
  const store = storeRef.current;
  const [session, setSession] = useState<AuthSession | null>(store.get());

  const api = useMemo(
    () => new ApiClient({ baseUrl, store, onUnauthorized: () => setSession(null) }),
    [baseUrl, store],
  );

  useEffect(() => store.subscribe(next => {
    if (!next) { queryClient.clear(); verifiedToken.current = ""; verifiedIdentity.current = ""; }
    setSession(next);
  }), [store, queryClient]);

  const verifiedToken = useRef("");
  const verifiedIdentity = useRef("");
  const verifiedAccountType = useRef<AccountType>();
  const verifiedStoreAccess = useRef<boolean>();
  const claims = session ? decodeJwt(session.accessToken) : null;
  const identityKey = claims ? JSON.stringify([claims.sub, claims.tid, claims.role, claims.commerce_admin === true]) : "";
  const [identityError, setIdentityError] = useState(false);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    if (!session || verifiedToken.current === session.accessToken) return;
    let cancelled = false;
    setIdentityError(false);
    api.post<ErpSessionResponse>("/v1/auth/erp-session", {}).then(response => {
      if (cancelled) return;
      const next = { ...sessionFromLogin(response, session.userEmail), accountType: response.account_type, storeAccess: response.store_access === true };
      const nextClaims = decodeJwt(next.accessToken);
      const nextKey = nextClaims ? JSON.stringify([nextClaims.sub, nextClaims.tid, nextClaims.role, nextClaims.commerce_admin === true]) : "";
      if (verifiedIdentity.current !== nextKey || verifiedAccountType.current !== next.accountType || verifiedStoreAccess.current !== next.storeAccess) queryClient.clear();
      verifiedIdentity.current = nextKey;
      verifiedAccountType.current = next.accountType;
      verifiedStoreAccess.current = next.storeAccess;
      verifiedToken.current = next.accessToken;
      store.set(next);
    }).catch(() => { if (!cancelled) setIdentityError(true); });
    return () => { cancelled = true; };
  }, [api, store, queryClient, session?.accessToken, attempt]);

  const value = useMemo<CommerceAuthContextValue>(() => ({
    session,
    api,
    isAdmin: session?.role === "owner" || session?.role === "admin",
    isPlatformAdmin: !!session?.isPlatformAdmin,
    sendEmailCode: (email) => api.post("/v1/auth/email-code", { email }, { anonymous: true }),
    login: async (email, password, tenantId) => {
      const response = await api.post<LoginResponse>(
        "/v1/auth/login",
        { email, password, tenant_id: tenantId },
        { anonymous: true },
      );
      store.set(sessionFromLogin(response, email));
      return response;
    },
    loginWithCode: async (email, code) => {
      const response = await api.post<LoginResponse>(
        "/v1/auth/login-code",
        { email, code },
        { anonymous: true },
      );
      store.set(sessionFromLogin(response, email));
      return response;
    },
    register: async (email, password, tenantName, code) => {
      await api.post(
        "/v1/auth/register",
        { email, password, tenant_name: tenantName, code },
        { anonymous: true },
      );
      const response = await api.post<LoginResponse>(
        "/v1/auth/login",
        { email, password },
        { anonymous: true },
      );
      store.set(sessionFromLogin(response, email));
      return response;
    },
    switchTenant: async (tenantId) => {
      const response = await api.post<ErpSessionResponse>("/v1/auth/erp-session", { tenant_id: tenantId });
      store.set(sessionFromLogin(response, session?.userEmail));
    },
    logout: async () => {
      try {
        await api.post("/v1/auth/logout");
      } catch {
        // A remote logout failure must not retain a local authenticated session.
      }
      store.clear();
    },
  }), [api, session, store]);

  if (session && (identityError || (verifiedToken.current !== session.accessToken && !(identityKey && verifiedIdentity.current === identityKey)))) return <div className="flex min-h-screen flex-col items-center justify-center gap-4" role={identityError ? "alert" : "status"}>
    <p>{identityError ? "无法核验账号权限，请重试或重新登录。" : "正在核验账号身份与店铺权限…"}</p>
    {identityError && <><button onClick={() => setAttempt(value => value + 1)}>重新核验</button><button onClick={() => store.clear()}>退出登录</button></>}
  </div>;
  return <CommerceAuthContext.Provider value={value}>{children}</CommerceAuthContext.Provider>;
}

export function useCommerceAuth(): CommerceAuthContextValue {
  const context = useContext(CommerceAuthContext);
  if (!context) throw new Error("useCommerceAuth 必须在 <CommerceAuthProvider> 内使用");
  return context;
}
