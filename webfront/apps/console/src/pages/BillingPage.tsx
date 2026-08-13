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
      platform: { tokens_used: number; monthly_token_quota: number };
      merchants_total_tokens_used: number;
      merchants_total_quota: number;
      merchants: Array<{
        tenant_id: string;
        name: string;
        tokens_used: number;
        monthly_token_quota: number;
      }>;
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
            <h3 className="mb-3 text-sm font-semibold">Token 用量（平台 vs 商家）</h3>
            {tokenUsage.isLoading ? (
              <Spinner />
            ) : (
              <div className="space-y-3 text-sm">
                <div className="grid grid-cols-2 gap-3">
                  <div>
                    <p className="text-xs text-dim">平台自营</p>
                    <p className="tnum font-medium">
                      {tokenUsage.data?.platform.tokens_used ?? 0}
                      {tokenUsage.data?.platform.monthly_token_quota
                        ? ` / ${tokenUsage.data.platform.monthly_token_quota}`
                        : ""}
                    </p>
                  </div>
                  <div>
                    <p className="text-xs text-dim">商家合计</p>
                    <p className="tnum font-medium">
                      {tokenUsage.data?.merchants_total_tokens_used ?? 0}
                      {tokenUsage.data?.merchants_total_quota
                        ? ` / ${tokenUsage.data.merchants_total_quota}`
                        : ""}
                    </p>
                  </div>
                </div>
                {(tokenUsage.data?.merchants ?? []).length > 0 && (
                  <div className="max-h-48 overflow-y-auto rounded-lg border border-border">
                    <table className="w-full text-sm">
                      <thead className="bg-panel text-dim">
                        <tr>
                          <th className="px-3 py-2 text-left">商家</th>
                          <th className="px-3 py-2 text-right">已用 / 配额</th>
                        </tr>
                      </thead>
                      <tbody>
                        {tokenUsage.data!.merchants.map((m) => (
                          <tr key={m.tenant_id} className="border-t border-border">
                            <td className="px-3 py-2">{m.name || m.tenant_id}</td>
                            <td className="tnum px-3 py-2 text-right">
                              {m.tokens_used}
                              {m.monthly_token_quota ? ` / ${m.monthly_token_quota}` : ""}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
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
