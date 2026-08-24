export type AgentEnv = "sim" | "prod";

export interface Scope {
  tenant_id: string;
  env: AgentEnv;
}

export type ResourceKey =
  | "applications"
  | "data-sources"
  | "connectors"
  | "bindings"
  | "policies"
  | "health"
  | "audit";

export { redactErrorBody, redactForDisplay } from "./redaction";
import { redactErrorBody, redactForDisplay } from "./redaction";

export interface ResourceResponse {
  items?: unknown[];
  [key: string]: unknown;
}

export class AgentApiError extends Error {
  readonly status: number;
  readonly endpoint: string;

  constructor(status: number, endpoint: string, message: string) {
    super(redactErrorBody(message));
    this.name = "AgentApiError";
    this.status = status;
    this.endpoint = endpoint;
  }
}

export class AgentUnavailableError extends AgentApiError {
  constructor(status: number, endpoint: string, message: string) {
    super(status, endpoint, message);
    this.name = "AgentUnavailableError";
  }
}

const RESOURCE_ENDPOINTS: Record<ResourceKey, string> = {
  applications: "/v1/agent-control/applications",
  "data-sources": "/v1/agent-control/data-sources",
  connectors: "/v1/agent-control/connectors",
  bindings: "/v1/agent-control/bindings",
  // AccessPolicy is an explicit control-plane resource; keep this path in
  // lockstep with the backend router (there is no legacy /policies alias).
  policies: "/v1/agent-control/access-policies",
  health: "/v1/agent-control/health",
  audit: "/v1/agent-control/audit",
};

function apiBase(): string {
  return (import.meta.env.VITE_AGENT_API_BASE ?? "").replace(/\/$/, "");
}

function query(scope: Scope): string {
  return new URLSearchParams({ tenant_id: scope.tenant_id, env: scope.env }).toString();
}

async function responseMessage(response: Response): Promise<string> {
  const raw = await response.text();
  if (!raw) return `Agent API request failed (${response.status})`;
  try {
    const body = redactForDisplay(JSON.parse(raw)) as { detail?: unknown };
    return typeof body.detail === "string" ? body.detail : redactErrorBody(body);
  } catch {
    return redactErrorBody(raw);
  }
}

/** The only network boundary for Agent Console; it never talks to a database. */
export class AgentApiClient {
  readonly baseUrl: string;

  constructor(baseUrl = apiBase()) {
    this.baseUrl = baseUrl;
  }

  endpoint(resource: ResourceKey): string {
    return RESOURCE_ENDPOINTS[resource];
  }

  async list(resource: ResourceKey, scope: Scope): Promise<ResourceResponse> {
    const endpoint = `${this.endpoint(resource)}?${query(scope)}`;
    return this.request<ResourceResponse>(endpoint);
  }

  async registerConnector(scope: Scope, connector: Record<string, unknown>, idempotency_key: string) {
    return this.request(`${this.endpoint("connectors")}`, {
      method: "POST",
      body: JSON.stringify({ ...scope, connector, idempotency_key }),
    });
  }

  async registerBinding(scope: Scope, binding: Record<string, unknown>, idempotency_key: string) {
    return this.request(`${this.endpoint("bindings")}`, {
      method: "POST",
      body: JSON.stringify({ ...scope, binding, idempotency_key }),
    });
  }

  private async request<T>(endpoint: string, init: RequestInit = {}): Promise<T> {
    const response = await fetch(`${this.baseUrl}${endpoint}`, {
      ...init,
      credentials: "include",
      headers: { Accept: "application/json", ...(init.body ? { "Content-Type": "application/json" } : {}), ...init.headers },
    });
    if (!response.ok) {
      const message = await responseMessage(response);
      if ([404, 405, 501].includes(response.status)) {
        throw new AgentUnavailableError(response.status, endpoint, message);
      }
      throw new AgentApiError(response.status, endpoint, message);
    }
    if (response.status === 204) return undefined as T;
    return (await response.json()) as T;
  }
}

export const agentApi = new AgentApiClient();
