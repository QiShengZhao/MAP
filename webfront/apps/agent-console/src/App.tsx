import { FormEvent, useEffect, useMemo, useState } from "react";
import { NavLink, Navigate, Route, Routes, useLocation } from "react-router-dom";
import {
  AgentApiError,
  AgentUnavailableError,
  agentApi,
  redactForDisplay,
  type AgentEnv,
  type ResourceKey,
  type ResourceResponse,
  type Scope,
} from "./api";

const NAV: Array<{ key: ResourceKey; label: string; icon: string }> = [
  { key: "applications", label: "Applications", icon: "◈" },
  { key: "data-sources", label: "Data Sources", icon: "⌁" },
  { key: "connectors", label: "Connectors", icon: "↗" },
  { key: "bindings", label: "Bindings", icon: "⊙" },
  { key: "policies", label: "Policies", icon: "◇" },
  { key: "health", label: "Health", icon: "♥" },
  { key: "audit", label: "Audit", icon: "≡" },
];

const labels: Record<ResourceKey, string> = Object.fromEntries(
  NAV.map((item) => [item.key, item.label]),
) as Record<ResourceKey, string>;

function initialScope(): Scope {
  const stored = localStorage.getItem("map.agent-console.scope");
  if (stored) {
    try {
      const parsed = JSON.parse(stored) as Partial<Scope>;
      if (typeof parsed.tenant_id === "string" && (parsed.env === "sim" || parsed.env === "prod")) {
        return { tenant_id: parsed.tenant_id, env: parsed.env };
      }
    } catch {
      // A malformed local context is never trusted.
    }
  }
  return { tenant_id: import.meta.env.VITE_AGENT_TENANT ?? "", env: "sim" };
}

function ScopeBar({ scope, onChange }: { scope: Scope; onChange: (next: Scope) => void }) {
  const update = (next: Scope) => {
    onChange(next);
    localStorage.setItem("map.agent-console.scope", JSON.stringify(next));
  };
  return (
    <div className="scope-bar">
      <label>
        Tenant
        <input value={scope.tenant_id} onChange={(event) => update({ ...scope, tenant_id: event.target.value })} placeholder="tenant-id" />
      </label>
      <label>
        Environment
        <select value={scope.env} onChange={(event) => update({ ...scope, env: event.target.value as AgentEnv })}>
          <option value="sim">sim</option>
          <option value="prod">prod</option>
        </select>
      </label>
      <span className="scope-note">Every request is scoped by tenant and environment.</span>
    </div>
  );
}

function Shell({ scope, onScopeChange }: { scope: Scope; onScopeChange: (next: Scope) => void }) {
  const location = useLocation();
  return (
    <div className="shell">
      <aside className="sidebar">
        <div className="brand"><span className="brand-mark">M</span><div><strong>MAP</strong><small>Agent Console</small></div></div>
        <nav aria-label="Agent control plane">
          {NAV.map((item) => (
            <NavLink key={item.key} to={`/${item.key}`} className={({ isActive }) => isActive ? "nav-item active" : "nav-item"}>
              <span>{item.icon}</span>{item.label}
            </NavLink>
          ))}
        </nav>
        <div className="sidebar-foot">API-only control plane<br /><span>fail-closed by default</span></div>
      </aside>
      <main className="main">
        <header className="topbar"><div><span className="eyebrow">CONTROL PLANE</span><h1>{labels[location.pathname.slice(1) as ResourceKey] ?? "Agent Console"}</h1></div><span className="status-dot">● scoped</span></header>
        <ScopeBar scope={scope} onChange={onScopeChange} />
        <div className="content"><Routes><Route path="/" element={<Navigate to="/applications" replace />} />{NAV.map((item) => <Route key={item.key} path={`/${item.key}`} element={<ResourcePage resource={item.key} scope={scope} />} />)}</Routes></div>
      </main>
    </div>
  );
}

function readItems(response: ResourceResponse): unknown[] {
  if (Array.isArray(response.items)) return response.items;
  for (const value of Object.values(response)) if (Array.isArray(value)) return value;
  return response ? [response] : [];
}

function safeValue(value: unknown): string {
  const safe = redactForDisplay(value);
  if (safe === null || safe === undefined) return "—";
  if (typeof safe === "object") return JSON.stringify(safe);
  return String(safe);
}

function safeEntries(row: unknown): Array<[string, string]> {
  if (!row || typeof row !== "object" || Array.isArray(row)) return [["value", safeValue(row)]];
  const safe = redactForDisplay(row) as Record<string, unknown>;
  return Object.entries(safe).map(([key, value]) => [key, safeValue(value)] as [string, string]);
}

function ResourcePage({ resource, scope }: { resource: ResourceKey; scope: Scope }) {
  const [state, setState] = useState<{ loading: boolean; response?: ResourceResponse; error?: AgentApiError }>({ loading: true });
  const [reload, setReload] = useState(0);
  useEffect(() => {
    let live = true;
    setState({ loading: true });
    if (!scope.tenant_id.trim()) {
      setState({ loading: false, error: new AgentUnavailableError(422, agentApi.endpoint(resource), "tenant context is not configured") });
      return () => { live = false; };
    }
    agentApi.list(resource, scope).then((response) => { if (live) setState({ loading: false, response }); }).catch((error: unknown) => {
      if (live) setState({ loading: false, error: error instanceof AgentApiError ? error : new AgentApiError(500, agentApi.endpoint(resource), "Agent API request failed") });
    });
    return () => { live = false; };
  }, [resource, scope, reload]);

  const items = useMemo(() => state.response ? readItems(state.response) : [], [state.response]);
  const expectedGap = resource === "applications" || resource === "policies";
  return <section className="page"><div className="page-head"><div><p className="kicker">AGENT API · {scope.env.toUpperCase()}</p><h2>{labels[resource]}</h2><p className="muted">Tenant-scoped records from the Agent Control Plane.</p>{expectedGap && <p className="gap-note">Expected gap: this Agent API currently has no list endpoint for {labels[resource]}; unavailable is shown fail-closed.</p>}</div><button className="secondary" onClick={() => setReload((value) => value + 1)} disabled={state.loading}>Refresh</button></div>
    {resource === "connectors" && <ConnectorForm scope={scope} onDone={() => setReload((value) => value + 1)} />}
    {resource === "bindings" && <BindingForm scope={scope} onDone={() => setReload((value) => value + 1)} />}
    {state.loading ? <div className="panel loading">Loading scoped data…</div> : state.error ? <Unavailable error={state.error} /> : <RecordTable items={items} />}
  </section>;
}

function Unavailable({ error }: { error: AgentApiError }) {
  const unavailable = error instanceof AgentUnavailableError;
  return <div className="panel unavailable"><div className="warning">{unavailable ? "UNAVAILABLE" : "REQUEST BLOCKED"}</div><h3>{unavailable ? "Agent API capability is unavailable" : "Agent API request was rejected"}</h3><p>{error.message}</p><code>{error.status} · {error.endpoint}</code><p className="muted">No local fallback or direct backend access is attempted.</p></div>;
}

function RecordTable({ items }: { items: unknown[] }) {
  if (!items.length) return <div className="panel empty"><strong>No records in this scope.</strong><span>The API returned an empty result; nothing was synthesized locally.</span></div>;
  return <div className="record-grid">{items.map((item, index) => <article className="record" key={index}><div className="record-index">{String(index + 1).padStart(2, "0")}</div>{safeEntries(item).map(([key, value]) => <div className="record-row" key={key}><span>{key === "secret_ref" ? "secret_ref" : key}</span><strong>{key === "secret_ref" ? <em className="ref">reference present</em> : value}</strong></div>)}</article>)}</div>;
}

function MutationFeedback({ error }: { error?: AgentApiError }) { return error ? <Unavailable error={error} /> : null; }

function ConnectorForm({ scope, onDone }: { scope: Scope; onDone: () => void }) {
  const [fields, setFields] = useState({ connector_id: "", version: "1.0.0", protocol: "http_api", endpoint: "", secret_ref: "", idempotency_key: "" });
  const [feedback, setFeedback] = useState<AgentApiError>();
  const submit = async (event: FormEvent) => { event.preventDefault(); setFeedback(undefined); if (!/^\w[\w.-]*:\/\/[^\s]+$/.test(fields.secret_ref)) { setFeedback(new AgentApiError(422, "/v1/agent-control/connectors", "secret_ref must be a reference URI; plaintext credentials are not accepted")); return; } try { const { idempotency_key, ...connector } = fields; await agentApi.registerConnector(scope, { ...connector, tenant_id: scope.tenant_id, env: scope.env }, idempotency_key); onDone(); } catch (error) { setFeedback(error instanceof AgentApiError ? error : new AgentApiError(500, "/v1/agent-control/connectors", "connector registration failed")); } };
  return <details className="panel mutation"><summary>Register connector <span>write requires idempotency key · secret_ref only</span></summary><form onSubmit={submit}><div className="form-grid">{(["connector_id", "version", "protocol", "endpoint", "secret_ref", "idempotency_key"] as const).map((key) => <label key={key}>{key === "secret_ref" ? "secret_ref (reference only)" : key}<input required value={fields[key]} onChange={(event) => setFields({ ...fields, [key]: event.target.value })} placeholder={key === "secret_ref" ? "vault://scope/name" : key} /></label>)}</div><button className="primary" type="submit">Register via Agent API</button></form><MutationFeedback error={feedback} /></details>;
}

function BindingForm({ scope, onDone }: { scope: Scope; onDone: () => void }) {
  const [fields, setFields] = useState({ binding_id: "", application_id: "", capability_name: "", capability_version: "1.0.0", data_source_id: "", operation_scope: "", expires_at: "", approval_ref: "", idempotency_key: "" });
  const [feedback, setFeedback] = useState<AgentApiError>();
  const submit = async (event: FormEvent) => { event.preventDefault(); setFeedback(undefined); try { const { idempotency_key, operation_scope, ...rest } = fields; await agentApi.registerBinding(scope, { ...rest, tenant_id: scope.tenant_id, env: scope.env, operation_scope: operation_scope.split(",").map((value) => value.trim()).filter(Boolean) }, idempotency_key); onDone(); } catch (error) { setFeedback(error instanceof AgentApiError ? error : new AgentApiError(500, "/v1/agent-control/bindings", "binding registration failed")); } };
  return <details className="panel mutation"><summary>Register binding <span>approval_ref is forwarded as evidence reference, never as a secret</span></summary><form onSubmit={submit}><div className="form-grid">{(["binding_id", "application_id", "capability_name", "capability_version", "data_source_id", "operation_scope", "expires_at", "approval_ref", "idempotency_key"] as const).map((key) => <label key={key}>{key}<input required={key !== "approval_ref"} value={fields[key]} onChange={(event) => setFields({ ...fields, [key]: event.target.value })} placeholder={key === "operation_scope" ? "orders:read" : key === "expires_at" ? "2026-12-31T00:00:00Z" : key} /></label>)}</div><button className="primary" type="submit">Register via Agent API</button></form><MutationFeedback error={feedback} /></details>;
}

export function App() {
  const [scope, setScope] = useState<Scope>(initialScope);
  return <Shell scope={scope} onScopeChange={setScope} />;
}
