import { useEffect } from "react";
import { useSearchParams } from "react-router-dom";
import { useCategories } from "@/api/hooks";
import { useI18n } from "@/i18n";

import { CATALOG_PAGE_SIZE, catalogParams } from "@/lib/catalog-query";
export { catalogParams } from "@/lib/catalog-query";
const priceRanges = [
  { key: "0-1999", min: 0, max: 1999 },
  { key: "2000-4999", min: 2000, max: 4999 },
  { key: "5000-9999", min: 5000, max: 9999 },
  { key: "10000+", min: 10000 },
];
export function CatalogControls({ total, category = true, currencies, brands, attributes }: { total?: number; category?: boolean; currencies?: string[]; brands?: string[]; attributes?: Array<{ key: string; label?: string; values?: string[] }> }) {
  const { t } = useI18n();
  const [params, setParams] = useSearchParams();
  const categories = useCategories();
  const parsed = catalogParams(params);
  useEffect(() => {
    if (total === undefined) return;
    const lastPage = Math.max(1, Math.ceil(total / CATALOG_PAGE_SIZE));
    if (parsed.page <= lastPage) return;
    const next = new URLSearchParams(params);
    if (lastPage === 1) next.delete("page"); else next.set("page", String(lastPage));
    setParams(next, { replace: true });
  }, [total, parsed.page, params, setParams]);
  const update = (key: string, value: string) => {
    const next = new URLSearchParams(params);
    if (value) next.set(key, value); else next.delete(key);
    if (key !== "page") next.delete("page");
    setParams(next);
  };
  const selectedPriceRange = priceRanges.find((range) =>
    parsed.min_price_cents === range.min && parsed.max_price_cents === range.max,
  )?.key || (parsed.min_price_cents === 10000 && parsed.max_price_cents === undefined ? "10000+" : "");
  const formatPrice = (cents: number) => new Intl.NumberFormat(undefined, {
    style: "currency", currency: parsed.currency || "USD", maximumFractionDigits: 2,
  }).format(cents / 100);
  const updatePrice = (key: string) => {
    const range = priceRanges.find((item) => item.key === key);
    const next = new URLSearchParams(params);
    ["min_price_cents", "max_price_cents", "page"].forEach((name) => next.delete(name));
    if (range) {
      next.set("min_price_cents", String(range.min));
      if (range.max !== undefined) next.set("max_price_cents", String(range.max));
    }
    setParams(next);
  };
  return <div className="mb-5 flex flex-wrap items-center gap-3">
    {category && <label htmlFor="catalog-category" className="flex items-center gap-2 text-sm"><span>{t("nav.categories")}</span><select id="catalog-category" className="input max-w-60" value={params.get("category") || ""} onChange={e => update("category", e.target.value)}>
      <option value="">{t("common.viewAll")}</option>
      {(categories.data ?? []).map(c => <option key={c.id} value={c.id}>{c.parent_id ? "— " : ""}{c.name}</option>)}
    </select></label>}
    {(brands?.length || params.get("brand")) ? <label htmlFor="catalog-brand" className="flex items-center gap-2 text-sm"><span>{t("market.brand")}</span><select id="catalog-brand" className="input max-w-60" value={params.get("brand") || ""} onChange={e => update("brand", e.target.value)}><option value="">{t("market.allBrands")}</option>{Array.from(new Set(brands || [])).sort((a, b) => a.localeCompare(b)).map(brand => <option key={brand} value={brand}>{brand}</option>)}</select></label> : null}
    {(attributes?.length || params.get("attribute_key")) ? <div className="flex flex-wrap items-center gap-2 text-sm">
      <label htmlFor="catalog-attribute" className="flex items-center gap-2"><span>{t("market.attribute")}</span><select id="catalog-attribute" className="input max-w-60" value={params.get("attribute_key") || ""} onChange={e => { const next = new URLSearchParams(params); if (e.target.value) next.set("attribute_key", e.target.value); else next.delete("attribute_key"); next.delete("attribute_value"); next.delete("page"); setParams(next); }}>
        <option value="">{t("market.allAttributes")}</option>
        {params.get("attribute_key") && !(attributes || []).some(attribute => attribute.key === params.get("attribute_key")) ? <option value={params.get("attribute_key") || ""}>{params.get("attribute_key")}</option> : null}
        {(attributes || []).map(attribute => <option key={attribute.key} value={attribute.key}>{attribute.label || attribute.key}</option>)}
      </select></label>
      {params.get("attribute_key") ? <label htmlFor="catalog-attribute-value" className="flex items-center gap-2"><span>{t("market.value")}</span><select id="catalog-attribute-value" className="input max-w-60" value={params.get("attribute_value") || ""} onChange={e => update("attribute_value", e.target.value)}>
        <option value="">{t("market.allValues")}</option>
        {((attributes || []).find(attribute => attribute.key === params.get("attribute_key"))?.values || []).map(value => <option key={value} value={value}>{value}</option>)}
      </select></label> : null}
    </div> : null}
    {currencies && <label htmlFor="catalog-currency" className="flex min-h-11 items-center gap-2 text-sm"><span>{t("market.currency")}</span><select id="catalog-currency" className="input w-auto" value={parsed.currency || "USD"} onChange={e => update("currency", e.target.value)}>{Array.from(new Set([parsed.currency || "USD", ...currencies])).map(code => <option key={code} value={code}>{code}</option>)}</select></label>}
    {currencies && <>
      <label htmlFor="catalog-in-stock" className="flex min-h-11 items-center gap-2 text-sm"><input id="catalog-in-stock" className="h-5 w-5" type="checkbox" checked={parsed.in_stock === true} onChange={e => update("in_stock", e.target.checked ? "true" : "")} />{t("market.inStockOnly")}</label>
      <label htmlFor="catalog-rating" className="flex min-h-11 items-center gap-2 text-sm"><span>{t("market.minimumRating")}</span><select id="catalog-rating" className="input w-auto" value={parsed.min_rating || ""} onChange={e => update("min_rating", e.target.value)}>
        <option value="">{t("market.anyRating")}</option>
        {[5, 4, 3, 2, 1].map(rating => <option key={rating} value={rating}>{t("market.ratingAtLeast", { rating: String(rating) })}</option>)}
      </select></label>
      <label htmlFor="catalog-price-range" className="flex min-h-11 items-center gap-2 text-sm"><span>{t("market.priceRange")}</span><select id="catalog-price-range" className="input w-auto" value={selectedPriceRange} onChange={e => updatePrice(e.target.value)}>
        <option value="">{t("market.anyPrice")}</option>
        {priceRanges.map((range) => <option key={range.key} value={range.key}>{range.max === undefined ? `${formatPrice(range.min)}+` : `${formatPrice(range.min)} – ${formatPrice(range.max)}`}</option>)}
      </select></label>
      {(parsed.brand || params.get("attribute_key") || parsed.in_stock || parsed.min_rating || parsed.min_price_cents !== undefined || parsed.max_price_cents !== undefined) && <button type="button" className="btn-outline px-3" onClick={() => { const next = new URLSearchParams(params); ["brand", "attribute_key", "attribute_value", "in_stock", "min_rating", "min_price_cents", "max_price_cents", "page"].forEach(key => next.delete(key)); setParams(next); }}>{t("market.clearAllFilters")}</button>}
    </>}
    {!currencies && (parsed.brand || params.get("attribute_key")) && <button type="button" className="btn-outline px-3" onClick={() => { const next = new URLSearchParams(params); ["brand", "attribute_key", "attribute_value", "page"].forEach(key => next.delete(key)); setParams(next); }}>{t("market.clearAllFilters")}</button>}
    <label htmlFor="catalog-sort" className="flex min-h-11 items-center gap-2 text-sm"><span>{t("shop.sortBy")}</span><select id="catalog-sort" className="input w-auto" aria-label={t("shop.sortBy")} value={parsed.sort || ""} onChange={e => update("sort", e.target.value)}>
      <option value="">{t("shop.sortDefault")}</option><option value="new">{t("shop.sortNew")}</option><option value="rating">{t("shop.sortRating")}</option><option value="price_asc">{t("shop.sortPriceAsc")}</option><option value="price_desc">{t("compare.price")} ↓</option>
    </select></label>
    {total !== undefined && <div className="marketplace-catalog-pagination ms-auto flex items-center gap-3 text-sm" aria-live="polite"><span>{total.toLocaleString()}</span>
      <button className="marketplace-pagination-button btn-outline px-3" aria-label={t("market.previous")} disabled={parsed.page === 1} onClick={() => update("page", String(parsed.page - 1))}>←</button>
      <span>{parsed.page} / {Math.max(1, Math.ceil(total / CATALOG_PAGE_SIZE))}</span>
      <button className="marketplace-pagination-button btn-outline px-3" aria-label={t("market.next")} disabled={parsed.page * CATALOG_PAGE_SIZE >= total} onClick={() => update("page", String(parsed.page + 1))}>→</button>
    </div>}
  </div>;
}
