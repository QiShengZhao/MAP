import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, Button, Card, Spinner, useAuth } from "@thor/shared";

interface TenantRef {
  id: string;
  name: string;
  slug: string;
}

interface ApiKeyRow {
  id: string;
  tenant_id: string;
  tenant_name: string;
  name: string;
  key: string;
  monthly_token_quota: number;
  enabled: boolean;
  created_at: string | null;
}

export function ApiKeysPage() {
  const { api } = useAuth();
  const qc = useQueryClient();
  const [showForm, setShowForm] = useState(false);
  const [tenantId, setTenantId] = useState("");
  const [name, setName] = useState("");
  const [quota, setQuota] = useState("0");
  const [err, setErr] = useState("");

  const keys = useQuery({
    queryKey: ["platform-api-keys"],
    queryFn: () => api.get<{ keys: ApiKeyRow[] }>("/v1/platform/api-keys"),
  });
  const tenants = useQuery({
    queryKey: ["platform-tenants"],
    queryFn: () => api.get<{ tenants: TenantRef[] }>("/v1/platform/tenants"),
  });

  function invalidate() {
    qc.invalidateQueries({ queryKey: ["platform-api-keys"] });
  }
  function onErr(e: unknown) {
    setErr(e instanceof ApiClientError ? e.message : "操作失败");
  }

  const create = useMutation({
    mutationFn: () =>
      api.post<ApiKeyRow>("/v1/platform/api-keys", {
        tenant_id: tenantId,
        name: name.trim(),
        monthly_token_quota: Number(quota) || 0,
      }),
    onSuccess: () => {
      setErr("");
      setShowForm(false);
      setName("");
      setQuota("0");
      invalidate();
    },
    onError: onErr,
  });

  const rotate = useMutation({
    mutationFn: (id: string) =>
      api.post<ApiKeyRow>(`/v1/platform/api-keys/${id}/rotate`, {}),
    onSuccess: () => {
      setErr("");
      invalidate();
    },
    onError: onErr,
  });

  const remove = useMutation({
    mutationFn: (id: string) => api.del<void>(`/v1/platform/api-keys/${id}`),
    onSuccess: () => {
      setErr("");
      invalidate();
    },
    onError: onErr,
  });

  const rows = keys.data?.keys ?? [];

  return (
    <div className="mx-auto max-w-6xl space-y-4 p-6">
      <div className="flex items-center justify-between">
        <h2 className="text-lg font-semibold">API Key 管理</h2>
        <Button onClick={() => setShowForm((v) => !v)}>
          {showForm ? "取消" : "新建 Key"}
        </Button>
      </div>

      {err && <p className="text-sm text-err">{err}</p>}

      {showForm && (
        <Card>
          <div className="grid gap-3 sm:grid-cols-3">
            <label className="block">
              <span className="mb-1 block text-xs text-dim">租户</span>
              <select
                value={tenantId}
                onChange={(e) => setTenantId(e.target.value)}
                className="w-full rounded-md border border-border bg-bg px-3 py-2 outline-none focus:border-accent"
              >
                <option value="">选择租户</option>
                {(tenants.data?.tenants ?? []).map((t) => (
                  <option key={t.id} value={t.id}>{t.name}</option>
                ))}
              </select>
            </label>
            <label className="block">
              <span className="mb-1 block text-xs text-dim">名称</span>
              <input
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="如：ERP 生产 Key"
                className="w-full rounded-md border border-border bg-bg px-3 py-2 outline-none focus:border-accent"
              />
            </label>
            <label className="block">
              <span className="mb-1 block text-xs text-dim">月度配额（0=不限）</span>
              <input
                type="number"
                min={0}
                value={quota}
                onChange={(e) => setQuota(e.target.value)}
                className="w-full rounded-md border border-border bg-bg px-3 py-2 outline-none focus:border-accent"
              />
            </label>
          </div>
          <div className="mt-3 flex justify-end">
            <Button disabled={create.isPending || !tenantId || !name.trim()} onClick={() => create.mutate()}>
              创建
            </Button>
          </div>
        </Card>
      )}

      <Card>
        {keys.isLoading ? (
          <div className="flex justify-center py-10"><Spinner /></div>
        ) : (
          <div className="overflow-hidden rounded-lg border border-border">
            <table className="w-full text-sm">
              <thead className="bg-panel text-dim">
                <tr>
                  <th className="px-4 py-3 text-left">租户</th>
                  <th className="px-4 py-3 text-left">名称</th>
                  <th className="px-4 py-3 text-left">key</th>
                  <th className="px-4 py-3 text-right">配额</th>
                  <th className="px-4 py-3 text-left">创建时间</th>
                  <th className="px-4 py-3 text-right">操作</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((k) => (
                  <tr key={k.id} className="border-t border-border">
                    <td className="px-4 py-3">{k.tenant_name || k.tenant_id}</td>
                    <td className="px-4 py-3 font-medium">{k.name}</td>
                    <td className="px-4 py-3 font-mono text-xs text-dim">{k.key || "—"}</td>
                    <td className="tnum px-4 py-3 text-right">
                      {k.monthly_token_quota ? k.monthly_token_quota : "不限"}
                    </td>
                    <td className="px-4 py-3 text-dim">
                      {k.created_at ? new Date(k.created_at).toLocaleString() : "—"}
                    </td>
                    <td className="px-4 py-3 text-right">
                      <div className="flex justify-end gap-2">
                        <Button variant="ghost" onClick={() => rotate.mutate(k.id)} disabled={rotate.isPending}>
                          旋转
                        </Button>
                        <Button
                          variant="danger"
                          onClick={() => {
                            if (confirm(`确认删除 Key「${k.name}」？`)) remove.mutate(k.id);
                          }}
                          disabled={remove.isPending}
                        >
                          删除
                        </Button>
                      </div>
                    </td>
                  </tr>
                ))}
                {rows.length === 0 && (
                  <tr><td colSpan={6} className="px-4 py-8 text-center text-dim">暂无 API Key</td></tr>
                )}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </div>
  );
}
