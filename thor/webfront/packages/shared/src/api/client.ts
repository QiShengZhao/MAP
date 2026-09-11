import type { ApiError, RefreshResponse } from "../types";
import { SessionStore } from "../auth/store";

export interface ApiClientOptions {
  /** API 基础地址。开发时留空走 Vite proxy，生产传后端域名。 */
  baseUrl?: string;
  store: SessionStore;
  /** 会话彻底失效（refresh 也失败）时回调，用于跳登录页。 */
  onUnauthorized?: () => void;
}

export class ApiClientError extends Error implements ApiError {
  status: number;
  code?: string;
  detail?: unknown;
  constructor(e: ApiError) {
    super(e.message);
    this.name = "ApiClientError";
    this.status = e.status;
    this.code = e.code;
    this.detail = e.detail;
  }
}

export interface RequestOptions {
  method?: string;
  body?: unknown;
  query?: Record<string, string | number | boolean | undefined>;
  signal?: AbortSignal;
  /** 跳过 Authorization（登录/注册等公开端点）。 */
  anonymous?: boolean;
}

export class ApiClient {
  readonly baseUrl: string;
  private store: SessionStore;
  private onUnauthorized?: () => void;
  private refreshing: Promise<boolean> | null = null;

  constructor(opts: ApiClientOptions) {
    this.baseUrl = (opts.baseUrl ?? "").replace(/\/$/, "");
    this.store = opts.store;
    this.onUnauthorized = opts.onUnauthorized;
  }

  /** 供 SSE / WS 拼 URL 用（EventSource 无法带 header）。 */
  url(path: string, query?: RequestOptions["query"]): string {
    const u = new URL(
      this.baseUrl + path,
      this.baseUrl ? undefined : window.location.origin,
    );
    if (query) {
      for (const [k, v] of Object.entries(query)) {
        if (v !== undefined) u.searchParams.set(k, String(v));
      }
    }
    return u.toString();
  }

  accessToken(): string | undefined {
    return this.store.get()?.accessToken;
  }

  async request<T>(path: string, opts: RequestOptions = {}): Promise<T> {
    return this.parse<T>(await this.response(path, opts));
  }

  /** 带会话认证的原始响应；二进制/流式调用同样复用 401 刷新与错误脱敏。 */
  async response(path: string, opts: RequestOptions = {}): Promise<Response> {
    let res = await this.raw(path, opts);
    // 401 → 尝试 refresh 一次后重放。
    if (res.status === 401 && !opts.anonymous) {
      const ok = await this.tryRefresh();
      if (ok) res = await this.raw(path, opts);
      else {
        this.store.clear();
        this.onUnauthorized?.();
      }
    }
    if (!res.ok) await this.throwResponseError(res);
    return res;
  }

  async blob(path: string, opts: RequestOptions = {}): Promise<{ blob: Blob; response: Response }> {
    const response = await this.response(path, opts);
    return { blob: await response.blob(), response };
  }

  private async raw(path: string, opts: RequestOptions): Promise<Response> {
    const headers: Record<string, string> = {};
    if (opts.body !== undefined) headers["Content-Type"] = "application/json";
    if (!opts.anonymous) {
      const token = this.store.get()?.accessToken;
      if (token) headers["Authorization"] = `Bearer ${token}`;
    }
    return fetch(this.url(path, opts.query), {
      method: opts.method ?? "GET",
      headers,
      body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
      signal: opts.signal,
    });
  }

  private async parse<T>(res: Response): Promise<T> {
    if (res.status === 204) return undefined as T;
    const text = await res.text();
    let data: unknown = undefined;
    if (text) {
      try {
        data = JSON.parse(text);
      } catch {
        data = text;
      }
    }
    return data as T;
  }

  private async throwResponseError(res: Response): Promise<never> {
    const text = await res.text();
    let data: unknown = undefined;
    if (text) {
      try { data = JSON.parse(text); } catch { data = text; }
    }
    const d = data as { detail?: unknown; code?: string } | undefined;
    const proxyHtml = typeof data === "string" && /<!doctype html|<html[\s>]/i.test(data);
    const message =
      (typeof d?.detail === "string" && d.detail) ||
      (typeof data === "string" && !proxyHtml && data.length <= 500 && data) ||
      (proxyHtml && res.status >= 500 && "服务暂时不可用，请稍后重试") ||
      `请求失败 (${res.status})`;
    throw new ApiClientError({
      status: res.status,
      code: d?.code,
      message,
      // 代理错误页可能包含上游实现、请求 ID 或服务器路径；不要透传给 UI/日志。
      detail: proxyHtml ? undefined : (d?.detail ?? data),
    });
  }

  /** 单飞 refresh：并发 401 只触发一次刷新。 */
  private tryRefresh(): Promise<boolean> {
    if (this.refreshing) return this.refreshing;
    this.refreshing = (async () => {
      const s = this.store.get();
      if (!s?.refreshToken) return false;
      try {
        const res = await fetch(this.url("/v1/auth/refresh"), {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ refresh_token: s.refreshToken }),
        });
        if (!res.ok) return false;
        const data = (await res.json()) as RefreshResponse;
        this.store.updateTokens(data.access_token, data.refresh_token);
        return true;
      } catch {
        return false;
      } finally {
        this.refreshing = null;
      }
    })();
    return this.refreshing;
  }

  // ── 便捷方法 ──
  get<T>(path: string, query?: RequestOptions["query"], signal?: AbortSignal) {
    return this.request<T>(path, { method: "GET", query, signal });
  }
  post<T>(path: string, body?: unknown, opts?: Partial<RequestOptions>) {
    return this.request<T>(path, { method: "POST", body, ...opts });
  }
  put<T>(path: string, body?: unknown) {
    return this.request<T>(path, { method: "PUT", body });
  }
  patch<T>(path: string, body?: unknown) {
    return this.request<T>(path, { method: "PATCH", body });
  }
  del<T>(path: string) {
    return this.request<T>(path, { method: "DELETE" });
  }
}
