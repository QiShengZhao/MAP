import { useQuery } from "@tanstack/react-query";
import { shopApi } from "@/api/client";
import type { CartItem } from "@/api/types";
import { useI18n } from "@/i18n";
import { money } from "@/lib/format";
import { reviewCart } from "@/lib/cart-review";
import { useCart } from "@/state/cart";

export function useCartReview(items: CartItem[]) {
  const { lang } = useI18n();
  return useQuery({
    queryKey: ["cart-review", lang, items.map(i => [i.id, i.qty, i.price_cents])],
    queryFn: () => reviewCart(items, shopApi.getCartProduct),
    enabled: items.length > 0,
    staleTime: 0,
    retry: false,
  });
}
export function CartReviewPanel({ review }: { review: ReturnType<typeof useCartReview> }) {
  const { t } = useI18n();
  const { acceptPrice } = useCart();
  const issues = review.data?.filter(row => row.issue) || [];
  return <section className="my-4 rounded-xl border border-line p-4" aria-label={t("cart.reviewTitle")}>
    <div className="flex flex-wrap items-center justify-between gap-3">
      <h2 className="font-semibold">{t("cart.reviewTitle")}</h2>
      <button type="button" className="link-action text-sm disabled:opacity-50" disabled={review.isFetching} onClick={() => review.refetch()}>{t("common.retry")}</button>
    </div>
    {review.isFetching ? <p role="status" className="mt-2 text-sm">{t("cart.reviewLoading")}</p>
      : review.isError ? <p role="alert" className="mt-2 text-sm text-err">{t("cart.review.error")}</p>
      : issues.length === 0 ? <p className="mt-2 text-sm text-ink-dim">{t("cart.reviewReady")}</p> : null}
    {issues.length > 0 && <ul className="mt-3 space-y-3">{issues.map(row => <li key={row.item.id} className="text-sm">
      <p className="font-medium">{row.item.name} · {row.item.shop || t("cart.platformStore")} · {row.item.currency}</p>
      <p className="text-err">{t(`cart.review.${row.issue}`, { stock: String(row.stock ?? 0) })}</p>
      {row.issue === "price" && <div className="mt-1 flex flex-wrap items-center gap-3">
        <span>{money(row.item.price_cents, row.item.currency)} → {money(row.price!, row.item.currency)}</span>
        <button type="button" className="btn-outline px-3 py-1 text-sm" disabled={review.isFetching} onClick={() => acceptPrice(row)}>{t("cart.acceptPrice")}</button>
      </div>}
    </li>)}</ul>}
  </section>;
}
