import { useQuery } from "@tanstack/react-query";
import { useAuth } from "@thor/shared";
import { useI18n } from "../i18n";

/** 预算状态横幅：warning/critical/emergency 时提示。 */
export function BudgetBanner() {
  const { user } = useAuth();
  const { t } = useI18n();
  const { data } = useQuery({
    queryKey: ["budget"],
    queryFn: () => user.budget(),
    refetchInterval: 30_000,
  });

  const limit = data?.limit_usd ?? 0;
  const used = data?.used_usd ?? 0;
  const ratio = limit > 0 ? used / limit : 0;
  const state = ratio >= 1 ? "emergency" : ratio >= 0.9 ? "critical" : ratio >= 0.75 ? "warning" : "ok";
  if (state === "ok") return null;

  const cls = state === "warning" ? "bg-warn/15 text-warn" : "bg-err/15 text-err";
  const label =
    state === "warning" ? t("budget.warning") : state === "critical" ? t("budget.critical") : t("budget.emergency");

  return (
    <div className={`px-4 py-2 text-center text-sm ${cls}`}>
      ⚠️ {label}
      {data?.remaining_usd != null && (
        <span className="ml-2 opacity-80">{t("budget.remaining", { n: data.remaining_usd.toFixed(2) })}</span>
      )}
    </div>
  );
}
