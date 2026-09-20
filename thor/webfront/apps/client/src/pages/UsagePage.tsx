import { useQuery } from "@tanstack/react-query";
import { Card, Spinner, useAuth } from "@thor/shared";
import { useI18n } from "../i18n";
import { CountUp } from "../components/CountUp";

export function UsagePage() {
  const { user } = useAuth();
  const { t } = useI18n();
  const summary = useQuery({ queryKey: ["usage-summary"], queryFn: () => user.usageSummary() });
  const budget = useQuery({ queryKey: ["budget"], queryFn: () => user.budget() });
  const forecast = useQuery({ queryKey: ["budget-forecast"], queryFn: () => user.budgetForecast() });
  const billing = useQuery({ queryKey: ["billing"], queryFn: () => user.billing() });

  return (
    <div className="mx-auto max-w-4xl overflow-y-auto p-4 sm:p-6">
      <h2 className="mb-4 font-serif text-lg font-semibold">{t("usage.title")}</h2>

      <div className="grid gap-4 sm:grid-cols-3">
        <Card>
          <p className="text-xs text-ink-dim">{t("usage.used")}</p>
          <p className="mt-1 text-2xl font-semibold text-cobalt-700">
            <CountUp to={budget.data?.used_usd ?? 0} decimals={3} prefix="$" />
          </p>
        </Card>
        <Card>
          <p className="text-xs text-ink-dim">{t("usage.limit")}</p>
          <p className="mt-1 text-2xl font-semibold">
            {budget.data?.limit_usd != null ? (
              <CountUp to={budget.data.limit_usd} decimals={2} prefix="$" />
            ) : (
              t("usage.unlimited")
            )}
          </p>
        </Card>
        <Card>
          <p className="text-xs text-ink-dim">{t("usage.forecast")}</p>
          <p className="mt-1 text-2xl font-semibold capitalize">{forecast.data?.forecast?.level ?? "—"}</p>
        </Card>
      </div>

      {billing.data && (
        <Card className="mt-4">
          <p className="text-xs text-ink-dim">{t("usage.plan")}</p>
          <p className="mt-1 text-lg font-medium">
            {billing.data.plan} · <span className="text-ink-dim">{billing.data.status}</span>
          </p>
        </Card>
      )}

      <h3 className="mb-2 mt-6 text-xs uppercase tracking-wide text-ink-faint">{t("usage.byType")}</h3>
      {summary.isLoading ? (
        <Spinner />
      ) : summary.data && Object.keys(summary.data).length ? (
        <div className="overflow-hidden rounded-lg border border-line shadow-card">
          <table className="w-full text-sm">
            <thead className="bg-porcelain-100 text-ink-dim">
              <tr>
                <th className="px-3 py-2 text-left font-normal">{t("usage.type")}</th>
                <th className="px-3 py-2 text-right font-normal">{t("usage.promptTokens")}</th>
                <th className="px-3 py-2 text-right font-normal">{t("usage.completionTokens")}</th>
                <th className="px-3 py-2 text-right font-normal">{t("usage.cost")}</th>
              </tr>
            </thead>
            <tbody>
              {Object.entries(summary.data).map(([kind, u]) => (
                <tr key={kind} className="border-t border-line">
                  <td className="px-3 py-2">{kind}</td>
                  <td className="px-3 py-2 text-right">{u.tokens?.prompt ?? 0}</td>
                  <td className="px-3 py-2 text-right">{u.tokens?.completion ?? 0}</td>
                  <td className="px-3 py-2 text-right">${(u.cost_usd ?? 0).toFixed(4)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="text-sm text-ink-dim">{t("usage.empty")}</p>
      )}
    </div>
  );
}
