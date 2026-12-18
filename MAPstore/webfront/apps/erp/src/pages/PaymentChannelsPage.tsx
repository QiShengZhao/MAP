import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, Button, Card, EmptyState, Spinner, commerceFinanceApi, type PaymentChannel } from "@shop/shared";
import { useCommerceAuth } from "../commerceAuth";
import { QueryError } from "../components/QueryError";

const emptyForm = {
  provider: "",
  display_name: "",
  enabled: false,
  countries: "",
  currencies: "",
  priority: "100",
  capabilities: {} as PaymentChannel["capabilities"],
  secret: "",
};

export function PaymentChannelsPage() {
  const { api, isPlatformAdmin } = useCommerceAuth();
  const admin = commerceFinanceApi(api);
  const qc = useQueryClient();
  const [err, setErr] = useState("");
  const [editing, setEditing] = useState<string | "new" | null>(null);
  const [form, setForm] = useState(emptyForm);

  const q = useQuery({
    queryKey: ["payment-channels"],
    queryFn: () => admin.listPaymentChannels(),
    enabled: isPlatformAdmin,
  });
  const channels = q.data?.channels ?? [];
  const boxOk = q.data?.secret_box_configured ?? false;

  const invalidate = () => qc.invalidateQueries({ queryKey: ["payment-channels"] });
  const onErr = (e: unknown) => setErr(e instanceof ApiClientError ? e.message : "操作失败");

  const save = useMutation({
    mutationFn: () => {
      const body = {
        provider: form.provider.trim().toLowerCase(),
        display_name: form.display_name.trim(),
        enabled: form.enabled,
        countries: form.countries.split(/[,\s]+/).filter(Boolean),
        currencies: form.currencies.split(/[,\s]+/).filter(Boolean),
        priority: form.priority.trim() ? Number(form.priority) : 100,
        capabilities: form.capabilities,
        secret: form.secret,
      };
      return editing && editing !== "new"
        ? admin.updatePaymentChannel(editing, body)
        : admin.createPaymentChannel(body);
    },
    onSuccess: () => {
      setErr("");
      setEditing(null);
      setForm(emptyForm);
      invalidate();
    },
    onError: onErr,
  });

  const toggle = useMutation({
    mutationFn: (c: PaymentChannel) =>
      admin.updatePaymentChannel(c.provider, {
        provider: c.provider,
        display_name: c.display_name,
        enabled: !c.enabled,
        countries: c.countries,
        currencies: c.currencies,
        priority: c.priority,
        capabilities: c.capabilities,
      }),
    onSuccess: () => { setErr(""); invalidate(); },
    onError: onErr,
  });

  const probe = useMutation({
    mutationFn: (provider: string) => admin.probePaymentChannel(provider),
    onSuccess: (row) => {
      setErr(row.ok ? "" : (row.error || row.last_error || "连通性自测失败"));
      invalidate();
    },
    onError: onErr,
  });

  const remove = useMutation({
    mutationFn: (provider: string) => admin.deletePaymentChannel(provider),
    onSuccess: () => { setErr(""); invalidate(); },
    onError: onErr,
  });

  const startEdit = (c: PaymentChannel) => {
    setEditing(c.provider);
    setForm({
      provider: c.provider,
      display_name: c.display_name,
      enabled: c.enabled,
      countries: c.countries.join(", "),
      currencies: c.currencies.join(", "),
      priority: String(c.priority),
      capabilities: c.capabilities,
      secret: "",
    });
  };

  if (!isPlatformAdmin) return <p role="alert" className="p-6">仅 Commerce 管理员可管理支付通道。</p>;
  return (
    <div className="mx-auto max-w-5xl space-y-4 overflow-y-auto p-6">
      <div className="flex items-center justify-between">
        <div>
          <h2 className="text-lg font-semibold">支付通道</h2>
          <p className="text-sm text-dim">平台收单配置 · 密钥加密入库，免重新部署即可加通道</p>
        </div>
        <Button onClick={() => { setEditing("new"); setForm(emptyForm); }}>新建通道</Button>
      </div>

      {q.isSuccess && !boxOk && (
        <p className="rounded-md border border-yellow-500/40 bg-yellow-500/10 px-3 py-2 text-sm text-yellow-600">
          Commerce 未配置凭据加密主密钥（COMMERCE_SECRET_ENCRYPTION_KEYS），密钥录入已禁用。
        </p>
      )}
      {err && <p className="text-sm text-err">{err}</p>}

      {editing && (
        <Card>
          <div className="grid gap-3 sm:grid-cols-2">
            <label className="block">
              <span className="mb-1 block text-xs text-dim">Provider</span>
              <input
                value={form.provider}
                disabled={editing !== "new"}
                onChange={(e) => setForm({ ...form, provider: e.target.value })}
                placeholder="stripe / adyen / paypal"
                className="w-full rounded-md border border-border bg-bg px-3 py-2 font-mono text-sm outline-none focus:border-accent disabled:opacity-60"
              />
            </label>
            <label className="block">
              <span className="mb-1 block text-xs text-dim">显示名</span>
              <input
                value={form.display_name}
                onChange={(e) => setForm({ ...form, display_name: e.target.value })}
                className="w-full rounded-md border border-border bg-bg px-3 py-2 text-sm outline-none focus:border-accent"
              />
            </label>
            <label className="block">
              <span className="mb-1 block text-xs text-dim">国家（ISO2，逗号分隔，空=不限）</span>
              <input
                value={form.countries}
                onChange={(e) => setForm({ ...form, countries: e.target.value })}
                placeholder="DE, FR, US"
                className="w-full rounded-md border border-border bg-bg px-3 py-2 font-mono text-sm outline-none focus:border-accent"
              />
            </label>
            <label className="block">
              <span className="mb-1 block text-xs text-dim">币种（ISO3，逗号分隔，空=不限）</span>
              <input
                value={form.currencies}
                onChange={(e) => setForm({ ...form, currencies: e.target.value })}
                placeholder="EUR, USD"
                className="w-full rounded-md border border-border bg-bg px-3 py-2 font-mono text-sm outline-none focus:border-accent"
              />
            </label>
            <label className="block">
              <span className="mb-1 block text-xs text-dim">优先级（小者先）</span>
              <input
                type="number"
                value={form.priority}
                onChange={(e) => setForm({ ...form, priority: e.target.value })}
                className="w-full rounded-md border border-border bg-bg px-3 py-2 text-sm outline-none focus:border-accent"
              />
            </label>
            <label className="block">
              <span className="mb-1 block text-xs text-dim">密钥（只进不出，空=保持原密文）</span>
              <input
                type="password"
                value={form.secret}
                disabled={!boxOk}
                onChange={(e) => setForm({ ...form, secret: e.target.value })}
                placeholder={boxOk ? "sk_live_…" : q.isSuccess ? "主密钥未配置" : "凭据配置尚不可用"}
                className="w-full rounded-md border border-border bg-bg px-3 py-2 font-mono text-sm outline-none focus:border-accent disabled:opacity-60"
              />
            </label>
          </div>
          <label className="mt-3 flex items-center gap-2 text-sm">
            <input
              type="checkbox"
              checked={form.enabled}
              onChange={(e) => setForm({ ...form, enabled: e.target.checked })}
            />
            启用（未配置凭据的通道不会参与选路）
          </label>
          <div className="mt-3 flex justify-end gap-2">
            <Button variant="ghost" onClick={() => setEditing(null)}>取消</Button>
            <Button
              disabled={save.isPending || !form.provider.trim()}
              onClick={() => save.mutate()}
            >
              保存
            </Button>
          </div>
        </Card>
      )}

      {q.isLoading ? (
        <div className="flex justify-center py-10"><Spinner /></div>
      ) : q.isError ? (
        <QueryError error={q.error} onRetry={() => q.refetch()} label="支付通道加载失败" />
      ) : channels.length === 0 && !editing ? (
        <EmptyState title="还没有支付通道" hint="新建一条，粘贴密钥后无需重新部署即可下单" />
      ) : (
        <div className="overflow-hidden rounded-lg border border-border">
          <table className="w-full text-sm">
            <thead>
              <tr>
                <th className="px-4 py-3 text-left">通道</th>
                <th className="px-4 py-3 text-left">路由</th>
                <th className="px-4 py-3 text-left">密钥</th>
                <th className="px-4 py-3 text-left">状态</th>
                <th className="px-4 py-3 text-left">操作</th>
              </tr>
            </thead>
            <tbody>
              {channels.map((c) => (
                <tr key={c.provider} className="border-t border-border/60">
                  <td className="px-4 py-3">
                    <div className="font-medium">{c.display_name || c.provider}</div>
                    <div className="font-mono text-xs text-dim">{c.provider} · p{c.priority}</div>
                  </td>
                  <td className="px-4 py-3 text-xs text-dim">
                    <div>{c.countries.length ? c.countries.join(" ") : "全部国家"}</div>
                    <div>{c.currencies.length ? c.currencies.join(" ") : "全部币种"}</div>
                  </td>
                  <td className="px-4 py-3 font-mono text-xs">
                    {c.secret_masked || "未录入"}
                    {c.key_version && <span className="ml-1 text-dim">{c.key_version}</span>}
                  </td>
                  <td className="px-4 py-3">
                    <span className={`rounded-full px-2 py-0.5 text-xs ${c.enabled ? "bg-ok/15 text-ok" : "bg-surface text-dim"}`}>
                      {c.enabled ? "启用" : "停用"}
                    </span>
                    {c.last_error && <div className="mt-1 max-w-xs truncate text-xs text-err" title={c.last_error}>{c.last_error}</div>}
                  </td>
                  <td className="px-4 py-3">
                    <div className="flex flex-wrap gap-1">
                      <Button variant="ghost" onClick={() => toggle.mutate(c)}>{c.enabled ? "停用" : "启用"}</Button>
                      <Button variant="ghost" onClick={() => startEdit(c)}>编辑</Button>
                      <Button variant="ghost" onClick={() => probe.mutate(c.provider)} disabled={probe.isPending}>自测</Button>
                      <Button
                        variant="ghost"
                        onClick={() => {
                          if (window.confirm(`删除通道 ${c.provider}？须先停用。`)) remove.mutate(c.provider);
                        }}
                      >
                        删除
                      </Button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
