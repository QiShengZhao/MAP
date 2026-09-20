import type { RefundSummary } from "@/api/types";

export interface RefundSummaryPanelProps {
  summary: RefundSummary;
  orderCurrency: string;
  formatMoney: (cents: number, currency: string) => string;
  labels: { title: string; request: string; requestedAmount: string; fullOrder: string; providerVerified: string; providerPending: string; verifiedAmount: string; noReceipt: string; currencyMismatch: string };
}

/** Buyer-safe projection: request intent and provider evidence stay separate. */
export function RefundSummaryPanel({ summary, orderCurrency, formatMoney, labels }: RefundSummaryPanelProps) {
  if (summary.currency.toUpperCase() !== orderCurrency.toUpperCase()) {
    return <section className="mb-6 rounded-xl border border-amber-200 bg-amber-50 p-4 text-sm text-amber-900" data-testid="refund-summary">
      <h3 className="font-medium">{labels.title}</h3><p className="mt-2" role="status">{labels.currencyMismatch}</p>
    </section>;
  }
  const hasReceipt = summary.provider_verified.receipt_count > 0;
  const requested = summary.request.full_order_request ? labels.fullOrder : formatMoney(Math.max(0, summary.request.requested_cents), summary.currency);
  return <section className="mb-6 rounded-xl border border-line bg-surface p-4" data-testid="refund-summary">
    <h3 className="font-medium text-ink">{labels.title}</h3>
    <dl className="mt-3 space-y-2 text-sm">
      <div className="flex flex-wrap justify-between gap-2"><dt className="text-ink-dim">{labels.request}</dt><dd className="text-ink" role="status" data-testid="refund-request-status" data-status={summary.request.status} aria-label={`${labels.request}: ${summary.request.status}`}>{summary.request.status}</dd></div>
      <div className="flex flex-wrap justify-between gap-2"><dt className="text-ink-dim">{labels.requestedAmount}</dt><dd className="text-ink">{requested}</dd></div>
      <div className="flex flex-wrap justify-between gap-2"><dt className="text-ink-dim">{hasReceipt ? labels.providerVerified : labels.providerPending}</dt><dd className="text-ink">{hasReceipt ? `${labels.verifiedAmount}: ${formatMoney(Math.max(0, summary.provider_verified.cumulative_refunded_cents), summary.currency)}` : labels.noReceipt}</dd></div>
    </dl>
  </section>;
}
