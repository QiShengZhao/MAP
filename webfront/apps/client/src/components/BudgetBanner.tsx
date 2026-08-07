import { useQuery } from "@tanstack/react-query";
import { useAuth } from "@map/shared";

/** 预算状态横幅：warning/critical/emergency 时提示。 */
export function BudgetBanner() {
  const { user } = useAuth();
  const { data } = useQuery({
    queryKey: ["budget"],
    queryFn: () => user.budget(),
    refetchInterval: 30_000,
  });

  // 后端不返回 state，用 已用/上限 比例推导告警级别。
  const limit = data?.limit_usd ?? 0;
  const used = data?.used_usd ?? 0;
  const ratio = limit > 0 ? used / limit : 0;
  const state = ratio >= 1 ? "emergency" : ratio >= 0.9 ? "critical" : ratio >= 0.75 ? "warning" : "ok";
  if (state === "ok") return null;

  const cls = state === "warning" ? "bg-warn/15 text-warn" : "bg-err/15 text-err";
  const label =
    state === "warning" ? "预算即将用尽" : state === "critical" ? "预算严重不足" : "预算已耗尽，运行将被熔断";

  return (
    <div className={`px-4 py-2 text-center text-sm ${cls}`}>
      ⚠️ {label}
      {data?.remaining_usd != null && (
        <span className="ml-2 opacity-80">剩余 ${data.remaining_usd.toFixed(2)}</span>
      )}
    </div>
  );
}
