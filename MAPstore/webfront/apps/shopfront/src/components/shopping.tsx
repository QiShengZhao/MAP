import { Link } from "react-router-dom";
import { useQueries, useQuery } from "@tanstack/react-query";
import { useI18n } from "@/i18n";
import { shopApi } from "@/api/client";
import { useShippingQuote, type ShippingQuoteLine } from "@/api/shipping-quote";
import { shoppingStore, useShopping } from "@/state/shopping";
import type { CartItem } from "@/api/types";
import { ProductCard, Skeleton } from "./ui";
import { money } from "@/lib/format";

export function DestinationPicker() {
  const { t, lang } = useI18n();
  const { country } = useShopping();
  const zones = useQuery({ queryKey: ["checkout-shipping-zones"], queryFn: shopApi.getShippingZones, staleTime: 300_000, retry: false });
  const countries = [...new Set((zones.data?.zones ?? []).flatMap(z => z.countries.map(c => c.toUpperCase())))].filter(c => /^[A-Z]{2}$/.test(c));
  let names: Intl.DisplayNames | undefined;
  try { names = new Intl.DisplayNames([lang], { type: "region" }); } catch { /* ISO codes remain readable. */ }
  return <label className="flex min-w-0 items-center gap-2 text-xs text-ink-dim">
    <span className="shrink-0">{t("checkout.country")}</span>
    <select aria-label={t("checkout.country")} value={country} onChange={e => shoppingStore.setCountry(e.target.value)} className="min-h-9 min-w-0 max-w-48 rounded-md border border-line bg-white px-2 text-ink" disabled={zones.isLoading || zones.isError}>
      <option value="">{t("market.destination")}</option>
      {country && !countries.includes(country) && <option value={country}>{names?.of(country) || country}</option>}
      {countries.map(code => <option key={code} value={code}>{names?.of(code) || code}</option>)}
    </select>
    {zones.isError && <button type="button" onClick={() => zones.refetch()} className="underline">{t("common.retry")}</button>}
  </label>;
}

export function DeliveryEstimate({ productId, variantId, quantity, shop, inStock }: { productId: string; variantId?: string; quantity: number; shop?: string; inStock: boolean }) {
  const { t } = useI18n();
  const { country } = useShopping();
  const quote = useShippingQuote({ country, shop, lines: [{ productId, variantId, quantity }], enabled: inStock });
  return <section className="my-4 rounded-lg border border-line bg-surface-50 p-4" aria-label={t("policy.shipping")}>
    <DestinationPicker />
    {!country ? <p className="mt-2 text-sm text-ink-dim">{t("market.deliveryHint")}</p> : !inStock ? <p className="mt-2 text-sm">{t("common.outOfStock")}</p> : !quote.isCurrent && !quote.isError ? <p className="mt-2 text-sm" role="status">{t("common.loading")}</p> : quote.isError ? <div className="mt-2 text-sm" role="alert"><p>{t("market.quoteError")}</p><button className="mt-2 underline" onClick={() => quote.refetch()}>{t("common.retry")}</button></div> : quote.isCurrent && quote.data ? <div className="mt-3 space-y-2 text-sm" aria-live="polite">
      <div className="flex justify-between gap-3"><span>{t("policy.shipping")}</span><strong>{money(quote.data.shipping_fee_cents, quote.data.currency)}</strong></div>
      {quote.data.eta_min_business_days > 0 && quote.data.eta_max_business_days >= quote.data.eta_min_business_days && <p>{t("market.eta", { min: quote.data.eta_min_business_days, max: quote.data.eta_max_business_days })}</p>}
      <p className="text-xs text-ink-dim">{t("market.estimateOnly")}</p>
      {quote.data.tax?.collected === false && <p className="text-xs text-ink-dim">{t("price.taxOnDelivery")}</p>}
    </div> : null}
  </section>;
}

export function CartDeliveryEstimate({ items, shop, currency }: { items: CartItem[]; shop?: string; currency: string }) {
  const { t } = useI18n();
  const { country } = useShopping();
  const lines: ShippingQuoteLine[] = items.map((item) => ({ productId: item.productId, variantId: item.variant_id, quantity: item.qty }));
  const subtotal = items.reduce((total, item) => total + item.price_cents * item.qty, 0);
  const quote = useShippingQuote({ country, shop, lines, revision: `${currency}:${subtotal}` });
  const quoteData = quote.isCurrent && quote.data?.currency === currency ? quote.data : undefined;
  return <div className="mt-4 border-t border-line pt-4 text-sm">
    {!country ? <p className="text-ink-dim" role="status">{t("market.deliveryHint")}</p>
      : !quote.isCurrent && !quote.isError ? <p className="text-ink-dim" role="status">{t("common.loading")}</p>
        : quote.isError || !quoteData ? <div role="alert"><p className="text-err">{t("market.quoteError")}</p><button type="button" className="mt-2 underline" onClick={() => quote.refetch()}>{t("common.retry")}</button></div>
          : <div className="space-y-1 text-ink-dim" aria-live="polite">
            <div className="flex justify-between gap-3"><span>{t("policy.shipping")}</span><strong className="text-ink">{money(quoteData.shipping_fee_cents, quoteData.currency)}</strong></div>
            {quoteData.tax?.collected === false && <p className="text-xs">{t("price.taxOnDelivery")}</p>}
            <p className="text-xs">{t("market.estimateOnly")}</p>
          </div>}
  </div>;
}

export function RecentlyViewed() {
  const { t, lang } = useI18n();
  const { recent } = useShopping();
  const results = useQueries({ queries: recent.map(ref => ({ queryKey: ["product", ref.id, ref.shop, lang], queryFn: () => shopApi.getProduct(ref.id, ref.shop), staleTime: 60_000, retry: false })) });
  if (!recent.length) return null;
  return <section className="marketplace-shelf" aria-label={t("market.recent")}>
    <div className="mb-3 flex items-center justify-between gap-3"><h2 className="text-xl font-semibold">{t("market.recent")}</h2><button className="text-sm link-action" onClick={() => shoppingStore.clearRecent()}>{t("market.clear")}</button></div>
    <p className="mb-4 text-xs text-ink-dim">{t("market.localOnly")}</p>
    <div className="marketplace-products">{results.map((result, i) => result.data ? <ProductCard key={`${recent[i].shop}:${recent[i].id}`} p={result.data} shop={recent[i].shop} /> : result.isLoading ? <Skeleton key={i} className="h-72" /> : <div key={i} className="rounded-lg border border-line p-4 text-sm"><p>{t("common.loadError")}</p><button className="mt-2 underline" onClick={() => result.refetch()}>{t("common.retry")}</button></div>)}</div>
  </section>;
}

export function SavedSearches() {
  const { t } = useI18n();
  const { searches } = useShopping();
  if (!searches.length) return null;
  return <section className="marketplace-shelf" aria-label={t("market.savedSearches")}>
    <h2 className="text-xl font-semibold">{t("market.savedSearches")}</h2><p className="mb-4 mt-2 text-xs text-ink-dim">{t("market.localOnly")}</p>
    <ul className="flex flex-wrap gap-2">{searches.map(s => <li key={s.search} className="flex max-w-full items-center rounded-lg border border-line"><Link className="min-w-0 truncate px-3 py-2 text-sm link-action" to={`/search?${s.search}`}>{s.query}</Link><button type="button" className="min-h-11 min-w-11" aria-label={`${t("market.removeSearch")}: ${s.query}`} onClick={() => shoppingStore.removeSearch(s.search)}>×</button></li>)}</ul>
  </section>;
}
