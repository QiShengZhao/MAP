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
export function CatalogControls({ total, category = true, currencies }: { total?: number; category?: boolean; currencies?: string[] }) {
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
    {category && <label className="flex items-center gap-2 text-sm"><span>{t("nav.categories")}</span><select className="input max-w-60" value={params.get("category") || ""} onChange={e => update("category", e.target.value)}>
      <option value="">{t("common.viewAll")}</option>
      {(categories.data ?? []).map(c => <option key={c.id} value={c.id}>{c.parent_id ? "— " : ""}{c.name}</option>)}
    </select></label>}
    {currencies && <label className="flex items-center gap-2 text-sm"><span>{t("market.currency")}</span><select className="input w-auto" value={parsed.currency || "USD"} onChange={e => update("currency", e.target.value)}>{Array.from(new Set([parsed.currency || "USD", ...currencies])).map(code => <option key={code} value={code}>{code}</option>)}</select></label>}
    {currencies && <>
      <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={parsed.in_stock === true} onChange={e => update("in_stock", e.target.checked ? "true" : "")} />{t("market.inStockOnly")}</label>
      <label className="flex items-center gap-2 text-sm"><span>{t("market.minimumRating")}</span><select className="input w-auto" value={parsed.min_rating || ""} onChange={e => update("min_rating", e.target.value)}>
        <option value="">{t("common.viewAll")}</option>
        {[5, 4, 3, 2, 1].map(rating => <option key={rating} value={rating}>{t("market.ratingAtLeast", { rating: String(rating) })}</option>)}
      </select></label>
      <label className="flex items-center gap-2 text-sm"><span>{t("compare.price")}</span><select className="input w-auto" value={selectedPriceRange} onChange={e => updatePrice(e.target.value)}>
        <option value="">{t("common.viewAll")}</option>
        {priceRanges.map((range) => <option key={range.key} value={range.key}>{range.max === undefined ? `${formatPrice(range.min)}+` : `${formatPrice(range.min)} – ${formatPrice(range.max)}`}</option>)}
      </select></label>
      {(parsed.in_stock || parsed.min_rating || parsed.min_price_cents !== undefined || parsed.max_price_cents !== undefined) && <button type="button" className="btn-outline px-3" onClick={() => { const next = new URLSearchParams(params); ["in_stock", "min_rating", "min_price_cents", "max_price_cents", "page"].forEach(key => next.delete(key)); setParams(next); }}>{t("common.viewAll")}</button>}
    </>}
    <select className="input w-auto" aria-label={t("shop.sortDefault")} value={parsed.sort || ""} onChange={e => update("sort", e.target.value)}>
      <option value="">{t("shop.sortDefault")}</option><option value="new">{t("shop.sortNew")}</option><option value="rating">{t("shop.sortRating")}</option><option value="price_asc">{t("shop.sortPriceAsc")}</option><option value="price_desc">{t("compare.price")} ↓</option>
    </select>
    {total !== undefined && <div className="ms-auto flex items-center gap-3 text-sm" aria-live="polite"><span>{total.toLocaleString()}</span>
      <button className="btn-outline px-3" aria-label={t("market.previous")} disabled={parsed.page === 1} onClick={() => update("page", String(parsed.page - 1))}>←</button>
      <span>{parsed.page} / {Math.max(1, Math.ceil(total / CATALOG_PAGE_SIZE))}</span>
      <button className="btn-outline px-3" aria-label={t("market.next")} disabled={parsed.page * CATALOG_PAGE_SIZE >= total} onClick={() => update("page", String(parsed.page + 1))}>→</button>
    </div>}
  </div>;
}
