import { Link } from "react-router-dom";
import { useState } from "react";
import { ChevronDown, MapPin, RotateCw, Truck } from "lucide-react";
import { useQueries, useQuery } from "@tanstack/react-query";
import { useI18n } from "@/i18n";
import { shopApi } from "@/api/client";
import { useSavedSearchMutations, useSavedSearches, useSession } from "@/api/hooks";
import { useShippingQuote, type ShippingQuoteLine } from "@/api/shipping-quote";
import { shoppingStore, useShopping } from "@/state/shopping";
import type { CartItem } from "@/api/types";
import { ProductCard, Skeleton } from "./ui";
import { money } from "@/lib/format";
import { STOREFRONT_MARKETS } from "@/i18n/markets";
import { hasConfirmedCharge, hasKnownShippingFee, hasKnownTaxQuote, hasServerQuoteId, isShippingQuoteReady, isShippingUnavailableError } from "@/lib/shipping-quote";

export function DestinationPicker({ compact = false }: { compact?: boolean }) {
  const { t } = useI18n();
  const { country } = useShopping();
  const zones = useQuery({ queryKey: ["checkout-shipping-zones"], queryFn: shopApi.getShippingZones, staleTime: 300_000, retry: false });
  const selected = STOREFRONT_MARKETS.find(market => market.code === country);
  const label = t("market.destination");
  return <div className={compact ? "shop-destination" : "flex min-w-0 items-center gap-2 text-xs text-ink-dim"}>
    <label className={compact ? "shop-destination-control" : "flex min-w-0 items-center gap-2"} title={selected?.name || label}>
      {compact ? <>
        <MapPin size={17} aria-hidden="true" />
        <span aria-hidden="true" className="hidden sm:inline">{selected?.name || country || label}</span>
        {country && <span aria-hidden="true" className="sm:hidden">{country}</span>}
        <ChevronDown size={14} aria-hidden="true" />
      </> : country && <span className="shrink-0">{label}</span>}
      <select aria-label={label} autoComplete="country" value={country} onChange={e => shoppingStore.setCountry(e.target.value)} className={compact ? undefined : "min-h-11 min-w-0 max-w-48 rounded-md border border-line bg-white px-2 text-ink"} disabled={zones.isLoading}>
        <option value="">{label}</option>
        {country && !selected && <option value={country}>{country}</option>}
        {STOREFRONT_MARKETS.map((destination) => <option key={destination.code} value={destination.code}>{destination.name}</option>)}
      </select>
    </label>
    {zones.isError && <button type="button" onClick={() => zones.refetch()} aria-label={t("common.retry")} title={t("common.retry")} className="flex min-h-11 min-w-11 items-center justify-center underline">{compact ? <RotateCw size={18} aria-hidden="true" /> : t("common.retry")}</button>}
  </div>;
}

export function DeliveryEstimate({ productId, variantId, quantity, shop, inStock, currency }: { productId: string; variantId?: string; quantity: number; shop?: string; inStock: boolean; currency: string }) {
  const { t } = useI18n();
  const { country } = useShopping();
  const quote = useShippingQuote({ country, shop, lines: [{ productId, variantId, quantity }], currency, enabled: inStock });
  const delivery = quote.isCurrent && hasServerQuoteId(quote.data?.quote_id)
    && quote.data?.currency === currency && hasKnownShippingFee(quote.data?.shipping_fee_cents)
    ? quote.data : undefined;
  const unavailable = isShippingUnavailableError(quote.error);
  const tax = delivery?.tax;
  const taxConfirmed = tax?.status === "confirmed" && hasKnownTaxQuote(tax);
  const brokerage = delivery?.brokerage;
  const brokerageConfirmed = hasConfirmedCharge(brokerage) && brokerage?.currency === delivery?.currency;
  const feesComplete = delivery && brokerageConfirmed && taxConfirmed && isShippingQuoteReady(
    quote.isCurrent, delivery.currency, currency, delivery.shipping_fee_cents, tax, delivery.charges,
  );
  const fee = (confirmed: boolean, cents?: number | null) => confirmed && delivery && hasKnownShippingFee(cents)
    ? money(cents, delivery.currency) : t("offers.notQuoted");
  return (
    <section className="pdp-delivery" aria-label={t("policy.shipping")}>
      <div className="pdp-destination">
        <Truck size={19} aria-hidden="true" />
        <DestinationPicker />
      </div>
      {!country ? <p role="status" data-status="destination-required">{t("market.deliveryHint")}</p>
        : !inStock ? <p role="status">{t("common.outOfStock")}</p>
        : !quote.isCurrent && !quote.isError ? <p role="status" data-status="quote-refreshing">{t("common.loading")}</p>
        : !delivery ? (
          <div role="alert" data-status={unavailable ? "destination-unavailable" : "quote-unavailable"}
            data-quote-reason={unavailable ? "shipping-unavailable" : undefined}>
            <p>{t(unavailable ? "market.destinationUnavailable" : "market.quoteError")}</p>
            {!unavailable && <button type="button" className="link-action underline" onClick={() => quote.refetch()}>{t("common.retry")}</button>}
          </div>
        ) : (
          <div data-status="quote-current" aria-live="polite">
            <div className="pdp-fee-row">
              <strong>{t("pdp.available")}</strong>
              <span>{t("offers.shipping")} <strong data-shipping-fee>{money(delivery.shipping_fee_cents, delivery.currency)}</strong></span>
            </div>
            {Number.isInteger(delivery.eta_min_business_days) && delivery.eta_min_business_days > 0
              && Number.isInteger(delivery.eta_max_business_days) && delivery.eta_max_business_days >= delivery.eta_min_business_days
              && <p data-delivery-estimate>{t("market.eta", { min: delivery.eta_min_business_days, max: delivery.eta_max_business_days })}</p>}
            <details>
              <summary>{t("fees.details")}{!feesComplete && <span> · {t("offers.notQuoted")}</span>}</summary>
              <dl>
                <div className="pdp-fee-row"><dt>{t("offers.tax")}</dt><dd>{fee(taxConfirmed, tax?.tax_cents)}</dd></div>
                <div className="pdp-fee-row"><dt>{t("fees.duty")}</dt><dd>{fee(taxConfirmed, tax?.duty_cents)}</dd></div>
                <div className="pdp-fee-row" data-charge-kind="brokerage" data-charge-status={brokerage?.status || "unknown"}
                  data-charge-source={brokerage?.source || "none"} data-charge-currency={brokerage?.currency || delivery.currency}>
                  <dt>{t("fees.brokerage")}</dt><dd>{fee(brokerageConfirmed, brokerage?.amount_cents)}</dd>
                </div>
              </dl>
              {taxConfirmed && tax.collected === false && <p>{t("price.taxOnDelivery")}</p>}
            </details>
            <p className="text-xs text-ink-dim">{t("market.estimateOnly")}</p>
          </div>
        )}
    </section>
  );
}

export function CartDeliveryEstimate({ items, shop, currency }: { items: CartItem[]; shop?: string; currency: string }) {
  const { t } = useI18n();
  const { country } = useShopping();
  const lines: ShippingQuoteLine[] = items.map((item) => ({ productId: item.productId, variantId: item.variant_id, quantity: item.qty }));
  const subtotal = items.reduce((total, item) => total + item.price_cents * item.qty, 0);
  const quote = useShippingQuote({ country, shop, lines, currency, revision: `${currency}:${subtotal}` });
  const quoteData = quote.isCurrent && hasServerQuoteId(quote.data?.quote_id)
    && quote.data?.currency === currency && quote.data.subtotal_cents === subtotal
    && hasKnownShippingFee(quote.data.shipping_fee_cents) ? quote.data : undefined;
  return <div className="mt-4 border-t border-line pt-4 text-sm">
    {!country ? <p className="text-ink-dim" role="status">{t("market.deliveryHint")}</p>
      : !quote.isCurrent && !quote.isError ? <p className="text-ink-dim" role="status">{t("common.loading")}</p>
      : quote.isError || !quoteData ? <div role="alert" data-status={isShippingUnavailableError(quote.error) ? "destination-unavailable" : "quote-unavailable"} data-quote-reason={isShippingUnavailableError(quote.error) ? "shipping-unavailable" : undefined}>
            <p className="text-err">{t(isShippingUnavailableError(quote.error) ? "market.destinationUnavailable" : "market.quoteError")}</p>
            {!isShippingUnavailableError(quote.error) && <button type="button" className="min-h-11 underline" onClick={() => quote.refetch()}>{t("common.retry")}</button>}
          </div>
          : <div className="space-y-1 text-ink-dim" aria-live="polite">
            <div className="flex justify-between gap-3"><span>{t("policy.shipping")}</span><strong className="text-ink">{money(quoteData.shipping_fee_cents, quoteData.currency)}</strong></div>
            {!hasKnownTaxQuote(quoteData.tax)
              ? <p className="text-xs">{t("offers.tax")} · {t("offers.notQuoted")}</p>
              : quoteData.tax?.collected === false && <p className="text-xs">{t("price.taxOnDelivery")}</p>}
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
  const { t, lang } = useI18n();
  const { searches: localSearches, country } = useShopping();
  const { isLoggedIn } = useSession();
  const server = useSavedSearches();
  const actions = useSavedSearchMutations();
  const [editingId, setEditingId] = useState("");
  const [draft, setDraft] = useState("");
  const [error, setError] = useState("");
  const searches = isLoggedIn ? server.searches : localSearches;
  if (isLoggedIn && server.isLoading) return <section className="marketplace-shelf" aria-label={t("market.savedSearches")}><p role="status">{t("common.loading")}</p></section>;
  if (isLoggedIn && server.isError) return <section className="marketplace-shelf" aria-label={t("market.savedSearches")}><h2 className="text-xl font-semibold">{t("market.savedSearches")}</h2><div className="marketplace-state" role="alert"><p>{lang.startsWith("zh") ? "无法确认账号中的保存搜索，未显示本机替代数据。" : "Saved searches are unavailable; local data was not shown as an account result."}</p><button type="button" className="btn-outline mt-3" onClick={() => server.refetch()}>{t("common.retry")}</button></div></section>;
  if (!searches.length) return null;
  const renameLabel = lang.startsWith("zh") ? "重命名" : "Rename";
  const saveLabel = lang.startsWith("zh") ? "保存" : "Save";
  return <section className="marketplace-shelf" aria-label={t("market.savedSearches")}>
    <h2 className="text-xl font-semibold">{t("market.savedSearches")}</h2><p className="mb-4 mt-2 text-xs text-ink-dim">{isLoggedIn ? (lang.startsWith("zh") ? "已保存到买家账号，可在其他标签页和设备恢复。" : "Saved to your buyer account and available in other tabs and devices.") : t("market.localOnly")}</p>
    {error && <p className="mb-3 text-sm text-err" role="alert">{error}</p>}
    <ul className="flex flex-wrap gap-2">{searches.map(s => <li key={s.id || s.search} className="flex max-w-full items-center rounded-lg border border-line">
      {editingId === s.id ? <form className="flex items-center gap-1 p-1" onSubmit={async event => { event.preventDefault(); if (!s.id || !draft.trim()) return; setError(""); try { await actions.rename.mutateAsync({ id: s.id, query: draft.trim() }); setEditingId(""); } catch { setError(lang.startsWith("zh") ? "重命名失败，保存搜索未改变。" : "Rename failed; the saved search was unchanged."); } }}><input className="input min-w-0 max-w-48" aria-label={`${renameLabel}: ${s.query}`} value={draft} onChange={event => setDraft(event.target.value)} /><button type="submit" className="btn-outline px-2">{saveLabel}</button></form> : <Link className="min-w-0 truncate px-3 py-2 text-sm link-action" to={`/search?${s.search}`} onClick={() => { const destination = new URLSearchParams(s.search).get("country"); if (destination) shoppingStore.setCountry(destination); }}>{s.query}</Link>}
      {isLoggedIn && s.id && editingId !== s.id && <button type="button" className="px-2 text-xs link-action" aria-label={`${renameLabel}: ${s.query}`} onClick={() => { setEditingId(s.id!); setDraft(s.query); }}>{renameLabel}</button>}
      <button type="button" className="min-h-11 min-w-11" aria-label={`${t("market.removeSearch")}: ${s.query}`} onClick={async () => { setError(""); try { if (isLoggedIn && s.id) await actions.remove.mutateAsync(s.id); else shoppingStore.removeSearch(s.search); } catch { setError(lang.startsWith("zh") ? "删除失败，保存搜索未改变。" : "Removal failed; the saved search was unchanged."); } }}>×</button>
    </li>)}</ul>
  </section>;
}
