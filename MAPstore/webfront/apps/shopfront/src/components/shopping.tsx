import { Link } from "react-router-dom";
import { useState } from "react";
import { ChevronDown, MapPin, RotateCw } from "lucide-react";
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
import { hasKnownShippingFee, hasKnownTaxQuote, hasServerQuoteId, isShippingQuoteReady, isShippingUnavailableError } from "@/lib/shipping-quote";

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

export function DeliveryEstimate({ productId, variantId, quantity, shop, inStock, currency }: { productId: string; variantId?: string; quantity: number; shop?: string; inStock: boolean; currency?: string }) {
  const { t } = useI18n();
  const { country } = useShopping();
  const quote = useShippingQuote({ country, shop, lines: [{ productId, variantId, quantity }], currency, enabled: inStock });
  const quoteReady = hasServerQuoteId(quote.data?.quote_id) && isShippingQuoteReady(quote.isCurrent, quote.data?.currency, currency || quote.data?.currency || "", quote.data?.shipping_fee_cents, quote.data?.tax, quote.data?.charges);
  const shippingReady = quote.isCurrent && quote.data?.currency === (currency || quote.data?.currency) && hasKnownShippingFee(quote.data?.shipping_fee_cents);
  const brokerage = quote.data?.brokerage;
  const brokerageConfirmed = brokerage?.status === "confirmed" && typeof brokerage.amount_cents === "number" && Number.isInteger(brokerage.amount_cents) && brokerage.amount_cents >= 0;
  return <section className="my-4 rounded-lg border border-line bg-surface-50 p-4" aria-label={t("policy.shipping")}>
    <DestinationPicker />
      {!country ? <p className="mt-2 text-sm text-ink-dim">{t("market.deliveryHint")}</p> : !inStock ? <p className="mt-2 text-sm">{t("common.outOfStock")}</p> : !quote.isCurrent && !quote.isError ? <p className="mt-2 text-sm" role="status">{t("common.loading")}</p> : quote.isError || !shippingReady ? <div className="mt-2 text-sm" role="alert" data-status={isShippingUnavailableError(quote.error) ? "destination-unavailable" : "quote-unavailable"} data-quote-reason={isShippingUnavailableError(quote.error) ? "shipping-unavailable" : undefined}><p>{isShippingUnavailableError(quote.error) && quote.error instanceof Error ? quote.error.message : t("market.quoteError")}</p><button className="mt-2 underline" onClick={() => quote.refetch()}>{t("common.retry")}</button></div> : quote.data ? <div className="mt-3 space-y-2 text-sm" aria-live="polite">
      <div className="flex justify-between gap-3"><span>{t("policy.shipping")}</span><strong>{money(quote.data.shipping_fee_cents, quote.data.currency)}</strong></div>
      {quote.data.eta_min_business_days > 0 && quote.data.eta_max_business_days >= quote.data.eta_min_business_days && <p>{t("market.eta", { min: quote.data.eta_min_business_days, max: quote.data.eta_max_business_days })}</p>}
      {quote.data.tax.status === "confirmed" ? <p className="text-xs text-ink-dim">Tax: {quote.data.tax.tax_cents == null ? "—" : money(quote.data.tax.tax_cents, quote.data.currency)} · Duty: {quote.data.tax.duty_cents == null ? "—" : money(quote.data.tax.duty_cents, quote.data.currency)}</p> : <p className="text-xs text-ink-dim">Import tax and duty are not quoted.</p>}
      <p className="text-xs text-ink-dim" data-charge-kind="brokerage" data-charge-status={brokerage?.status || "unknown"} data-charge-source={brokerage?.source || "none"} data-charge-currency={brokerage?.currency || quote.data.currency}>
        {brokerageConfirmed && brokerage.amount_cents != null ? <>Brokerage: {money(brokerage.amount_cents, brokerage.currency || quote.data.currency)}.</> : <>Brokerage is not quoted.</>} {t("market.estimateOnly")}
      </p>
      {quote.data.tax?.collected === false && quote.data.tax.status === "confirmed" && <p className="text-xs text-ink-dim">{t("price.taxOnDelivery")}</p>}
    </div> : null}
  </section>;
}

export function CartDeliveryEstimate({ items, shop, currency }: { items: CartItem[]; shop?: string; currency: string }) {
  const { t } = useI18n();
  const { country } = useShopping();
  const lines: ShippingQuoteLine[] = items.map((item) => ({ productId: item.productId, variantId: item.variant_id, quantity: item.qty }));
  const subtotal = items.reduce((total, item) => total + item.price_cents * item.qty, 0);
  const quote = useShippingQuote({ country, shop, lines, revision: `${currency}:${subtotal}` });
  const quoteData = quote.isCurrent && quote.data?.currency === currency && hasKnownShippingFee(quote.data.shipping_fee_cents) && hasKnownTaxQuote(quote.data.tax) ? quote.data : undefined;
  return <div className="mt-4 border-t border-line pt-4 text-sm">
    {!country ? <p className="text-ink-dim" role="status">{t("market.deliveryHint")}</p>
      : !quote.isCurrent && !quote.isError ? <p className="text-ink-dim" role="status">{t("common.loading")}</p>
      : quote.isError || !quoteData ? <div role="alert" data-status={isShippingUnavailableError(quote.error) ? "destination-unavailable" : "quote-unavailable"} data-quote-reason={isShippingUnavailableError(quote.error) ? "shipping-unavailable" : undefined}><p className="text-err">{isShippingUnavailableError(quote.error) && quote.error instanceof Error ? quote.error.message : t("market.quoteError")}</p><button type="button" className="mt-2 underline" onClick={() => quote.refetch()}>{t("common.retry")}</button></div>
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
