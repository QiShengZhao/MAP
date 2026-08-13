import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, Button, Card, Spinner, useAuth } from "@map/shared";

export function BillingPage() {
  const { admin, user, api } = useAuth();
  const qc = useQueryClient();
  const [err, setErr] = useState("");
  const [seats, setSeats] = useState(0);
  const [coupon, setCoupon] = useState("");

  const { data, isLoading } = useQuery({
    queryKey: ["billing"],
    queryFn: () => user.billing(),
  });
  const tokenUsage = useQuery({
    queryKey: ["platform-token-usage"],
    queryFn: () => api.get<{
      api_base: string;
      rows: Array<{
        type: "platform" | "merchant";
        tenant_id: string;
        name: string;
        api_key: string;
        tokens_used: number;
        monthly_token_quota: number;
      }>;
      platform_tokens_used: number;
      merchants_total_tokens_used: number;
    }>("/v1/platform/token-usage"),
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

      {err && <p className="mb-3 text-sm text-err">{err}</p>}

      {isLoading ? (
        <div className="flex justify-center py-10">
          <Spinner />
        </div>
      ) : (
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
                {data?.seats_used ?? 0} / {data?.seats_purchased ?? 0}
              </p>
            </Card>
            <Card>
              <p className="text-xs text-dim">计费周期</p>
              <p className="tnum mt-1 text-lg font-semibold">{data?.interval ?? "—"}</p>
            </Card>
          </div>

          <Card className="mt-4">
            <div className="mb-3 flex items-center justify-between">
              <h3 className="text-sm font-semibold">Token 计费（平台 / 商户）</h3>
              <span className="text-xs text-dim">
                网关地址：{tokenUsage.data?.api_base || "—"}
              </span>
            </div>
            {tokenUsage.isLoading ? (
              <Spinner />
            ) : (
              <div className="overflow-hidden rounded-lg border border-border">
                <table className="w-full text-sm">
                  <thead className="bg-panel text-dim">
                    <tr>
                      <th className="px-3 py-2 text-left">租户（平台/商户）</th>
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
                          <span
                            className={
                              r.type === "platform"
                                ? "ml-2 rounded-full bg-accent/15 px-2 py-0.5 text-[11px] text-accent"
                                : "ml-2 rounded-full border border-border px-2 py-0.5 text-[11px] text-dim"
                            }
                          >
                            {r.type === "platform" ? "平台" : "商户"}
                          </span>
                        </td>
                        <td className="px-3 py-2 font-mono text-xs text-dim">{r.api_key || "—"}</td>
                        <td className="tnum px-3 py-2 text-right">
                          {r.tokens_used}
                          {r.monthly_token_quota ? ` / ${r.monthly_token_quota}` : ""}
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
