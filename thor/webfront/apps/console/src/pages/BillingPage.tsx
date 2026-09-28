import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, Button, Card, Spinner, useAuth } from "@thor/shared";
import { QueryError } from "../components/QueryError";

export function BillingPage() {
  const { admin, user, api } = useAuth();
  const qc = useQueryClient();
  const [err, setErr] = useState("");
  const [seats, setSeats] = useState(0);
  const [coupon, setCoupon] = useState("");
  const [quotaDraft, setQuotaDraft] = useState<Record<string, string>>({});

  const { data, isLoading, isError, error, refetch } = useQuery({
    queryKey: ["billing"],
    queryFn: () => user.billing(),
  });
  const tokenUsage = useQuery({
    queryKey: ["platform-token-usage"],
    queryFn: () => api.get<{
      api_base: string;
      rows: Array<{
        type: "tenant";
        tenant_id: string;
        name: string;
        api_key: string;
        tokens_used: number;
        monthly_token_quota: number;
      }>;
      tenants_total_tokens_used: number;
    }>("/v1/platform/token-usage"),
  });
  const setQuota = useMutation({
    mutationFn: ({ tenantId, quota }: { tenantId: string; quota: number }) =>
      api.put<{ ok: boolean; monthly_token_quota: number }>(
        `/v1/platform/token-usage/${tenantId}/quota`,
        { monthly_token_quota: quota },
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["platform-token-usage"] }),
    onError: onErr,
  });
  const generateKey = useMutation({
    mutationFn: (tenantId: string) =>
      api.post<{ ok: boolean; api_key: string }>(
        `/v1/platform/token-usage/${tenantId}/generate-key`,
        {},
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["platform-token-usage"] }),
    onError: onErr,
  });

  useEffect(() => {
    if (data?.seats_purchased != null) setSeats(data.seats_purchased);
  }, [data?.seats_purchased]);

  function invalidate() {
    qc.invalidateQueries({ queryKey: ["billing"] });
  }
  function onErr(e: unknown) {
    setErr(e instanceof ApiClientError ? e.message : "操作失败");
  }

  const setSeatsM = useMutation({
    mutationFn: (n: number) => admin.setSeats(n),
    onSuccess: () => {
      setErr("");
      invalidate();
    },
    onError: onErr,
  });
  const setIntervalM = useMutation({
    mutationFn: (interval: "month" | "year") => admin.setInterval(interval),
    onSuccess: () => {
      setErr("");
      invalidate();
    },
    onError: onErr,
  });
  const applyCouponM = useMutation({
    mutationFn: (code: string) => admin.applyCoupon(code),
    onSuccess: () => {
      setErr("");
      setCoupon("");
      invalidate();
    },
    onError: onErr,
  });
  const checkoutM = useMutation({
    mutationFn: () => admin.checkout(),
    onSuccess: (res) => {
      setErr("");
      if (res.url) window.open(res.url, "_blank", "noopener");
    },
    onError: onErr,
  });
  const portalM = useMutation({
    mutationFn: () => admin.portal(),
    onSuccess: (res) => {
      setErr("");
      if (res.url) window.open(res.url, "_blank", "noopener");
    },
    onError: onErr,
  });

  return (
    <div className="mx-auto max-w-4xl overflow-y-auto p-6">
      <h2 className="mb-4 text-lg font-semibold">计费</h2>

      {err && <p role="alert" className="mb-3 text-sm text-err">{err}</p>}

      {isLoading ? (
        <div className="flex justify-center py-10">
          <Spinner />
        </div>
      ) : isError ? <QueryError error={error} onRetry={() => refetch()} label="Thor 计费信息加载失败" /> : (
        <>
          <div className="grid gap-4 sm:grid-cols-4">
            <Card>
              <p className="text-xs text-dim">套餐</p>
              <p className="tnum mt-1 text-lg font-semibold">{data?.plan ?? "—"}</p>
            </Card>
            <Card>
              <p className="text-xs text-dim">状态</p>
              <p className="tnum mt-1 text-lg font-semibold">{data?.status ?? "—"}</p>
            </Card>
            <Card>
              <p className="text-xs text-dim">席位</p>
              <p className="tnum mt-1 text-lg font-semibold">
                {data?.seats_used ?? "—"} / {data?.seats_purchased ?? "—"}
              </p>
            </Card>
            <Card>
              <p className="text-xs text-dim">计费周期</p>
              <p className="tnum mt-1 text-lg font-semibold">{data?.interval ?? "—"}</p>
            </Card>
          </div>

          <Card className="mt-4">
            <div className="mb-3 flex items-center justify-between">
              <div><h3 className="text-sm font-semibold">Thor 租户 Token 用量与配额</h3><p className="mt-1 text-xs text-dim">租户累计用量：{tokenUsage.data?.tenants_total_tokens_used ?? "—"}</p></div>
              <span className="text-xs text-dim">
                网关地址：{tokenUsage.data?.api_base || "—"}
              </span>
            </div>
            {tokenUsage.isLoading ? (
              <Spinner />
            ) : tokenUsage.isError ? <QueryError error={tokenUsage.error} onRetry={() => tokenUsage.refetch()} label="租户 Token 用量加载失败" /> : (
              <div className="overflow-hidden rounded-lg border border-border">
                <table className="w-full text-sm">
                  <thead className="bg-panel text-dim">
                    <tr>
                      <th className="px-3 py-2 text-left">Thor 租户</th>
                      <th className="px-3 py-2 text-left">api-key</th>
                      <th className="px-3 py-2 text-right">用量</th>
                      <th className="px-3 py-2 text-left">地址</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(tokenUsage.data?.rows ?? []).map((r) => (
                      <tr key={`${r.type}-${r.tenant_id}`} className="border-t border-border">
                        <td className="px-3 py-2">
                          <span className="font-medium">{r.name || r.tenant_id}</span>
                          <span className="ml-2 rounded-full border border-border px-2 py-0.5 text-[11px] text-dim">租户</span>
                        </td>
                        <td className="px-3 py-2">
                          <div className="flex items-center gap-2">
                            <span className="font-mono text-xs text-dim">{r.api_key || "—"}</span>
                            <Button
                              variant="ghost"
                              className="px-2 py-1 text-xs"
                              onClick={() => generateKey.mutate(r.tenant_id)}
                              disabled={generateKey.isPending}
                            >
                              {r.api_key ? "刷新" : "生成"}
                            </Button>
                          </div>
                        </td>
                        <td className="px-3 py-2">
                          <div className="flex items-center justify-end gap-2">
                            <span className="tnum text-xs text-dim">{r.tokens_used}</span>
                            <span className="text-dim">/</span>
                            <input
                              aria-label={`${r.name || r.tenant_id} 月度 Token 配额`}
                              type="number"
                              min={0}
                              value={quotaDraft[r.tenant_id] ?? String(r.monthly_token_quota)}
                              onChange={(e) =>
                                setQuotaDraft((d) => ({ ...d, [r.tenant_id]: e.target.value }))
                              }
                              className="w-24 rounded-md border border-border bg-bg px-2 py-1 text-right text-xs outline-none focus:border-accent"
                            />
                            <Button
                              variant="ghost"
                              className="px-2 py-1 text-xs"
                              onClick={() =>
                                setQuota.mutate({
                                  tenantId: r.tenant_id,
                                  quota: Number(quotaDraft[r.tenant_id] ?? r.monthly_token_quota),
                                })
                              }
                              disabled={setQuota.isPending || (quotaDraft[r.tenant_id] != null && (!quotaDraft[r.tenant_id].trim() || !Number.isSafeInteger(Number(quotaDraft[r.tenant_id])) || Number(quotaDraft[r.tenant_id]) < 0))}
                            >
                              保存
                            </Button>
                          </div>
                        </td>
                        <td className="px-3 py-2 text-xs text-dim">{tokenUsage.data?.api_base || "—"}</td>
                      </tr>
                    ))}
                    {(tokenUsage.data?.rows ?? []).length === 0 && (
                      <tr>
                        <td colSpan={4} className="px-3 py-8 text-center text-dim">
                          暂无 token 数据
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </div>
            )}
          </Card>

          <Card className="mt-4 space-y-4">
            <div className="flex flex-wrap items-end gap-3">
              <label className="block">
                <span className="mb-1 block text-xs text-dim">席位数</span>
                <input
                  type="number"
                  min={0}
                  value={seats}
                  onChange={(e) => setSeats(Number(e.target.value))}
                  className="w-28 rounded-md border border-border bg-bg px-3 py-2 outline-none focus:border-accent"
                />
              </label>
              <Button onClick={() => setSeatsM.mutate(seats)} disabled={setSeatsM.isPending}>
                更新席位
              </Button>
            </div>

            <div className="flex items-center gap-2">
              <span className="text-xs text-dim">计费周期</span>
              <Button
                variant={data?.interval === "month" ? "primary" : "ghost"}
                onClick={() => setIntervalM.mutate("month")}
                disabled={setIntervalM.isPending}
              >
                月付
              </Button>
              <Button
                variant={data?.interval === "year" ? "primary" : "ghost"}
                onClick={() => setIntervalM.mutate("year")}
                disabled={setIntervalM.isPending}
              >
                年付
              </Button>
            </div>

            <div className="flex flex-wrap items-end gap-3">
              <label className="block">
                <span className="mb-1 block text-xs text-dim">优惠码</span>
                <input
                  value={coupon}
                  onChange={(e) => setCoupon(e.target.value)}
                  className="w-48 rounded-md border border-border bg-bg px-3 py-2 outline-none focus:border-accent"
                />
              </label>
              <Button
                variant="ghost"
                onClick={() => applyCouponM.mutate(coupon.trim())}
                disabled={applyCouponM.isPending || !coupon.trim()}
              >
                应用优惠码
              </Button>
            </div>

            <div className="flex gap-3 border-t border-border pt-4">
              <Button onClick={() => checkoutM.mutate()} disabled={checkoutM.isPending}>
                结账
              </Button>
              <Button
                variant="ghost"
                onClick={() => portalM.mutate()}
                disabled={portalM.isPending}
              >
                账单门户
              </Button>
            </div>
          </Card>
        </>
      )}
    </div>
  );
}
