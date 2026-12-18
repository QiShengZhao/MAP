import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { SlidersHorizontal, X } from "lucide-react";
import { useCategories } from "@/api/hooks";
import { useI18n } from "@/i18n";
import { CATALOG_PAGE_SIZE, catalogParams } from "@/lib/catalog-query";
import "@/styles/discovery.css";

export { catalogParams } from "@/lib/catalog-query";

const priceRanges = [
  { key: "0-1999", min: 0, max: 1999 },
  { key: "2000-4999", min: 2000, max: 4999 },
  { key: "5000-9999", min: 5000, max: 9999 },
  { key: "10000+", min: 10000 },
];

interface CatalogControlsProps {
  total?: number;
  category?: boolean;
  currencies?: string[];
  brands?: string[];
  attributes?: Array<{ key: string; label?: string; values?: string[] }>;
}

export function withoutCatalogFilters(params: URLSearchParams, includeCategory = true) {
  const next = new URLSearchParams(params);
  ["brand", "attribute_key", "attribute_value", "in_stock", "min_rating", "min_price_cents", "max_price_cents", "page"].forEach(key => next.delete(key));
  if (includeCategory) next.delete("category");
  return next;
}

export function CatalogControls({ total, category = true, currencies, brands, attributes }: CatalogControlsProps) {
  const { t, lang } = useI18n();
  const [params, setParams] = useSearchParams();
  const categories = useCategories();
  const parsed = catalogParams(params);
  const lastPage = Math.max(1, Math.ceil((total ?? 0) / CATALOG_PAGE_SIZE));
  const [draft, setDraft] = useState<URLSearchParams | null>(null);
  const dialog = useRef<HTMLDialogElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const sort = useRef<HTMLSelectElement>(null);
  const chips = useRef<HTMLDivElement>(null);
  const focusAfterRemoval = useRef<number | null>(null);
  const expanded = draft !== null;
  const editing = draft ?? params;
  const values = catalogParams(editing);

  useEffect(() => {
    if (total === undefined || parsed.page <= lastPage) return;
    const next = new URLSearchParams(params);
    if (lastPage === 1) next.delete("page"); else next.set("page", String(lastPage));
    setParams(next, { replace: true });
  }, [total, parsed.page, lastPage, params, setParams]);

  // Render the draft controls before the native modal takes focus and
  // makes the rest of the document inert.
  useLayoutEffect(() => {
    const sheet = dialog.current;
    if (!expanded || !sheet || sheet.open) return;
    sheet.showModal();
    sheet.querySelector<HTMLButtonElement>(".catalog-dialog-close")?.focus();
  }, [expanded]);

  const focusToolbar = () => {
    const button = trigger.current;
    if (button && window.getComputedStyle(button).display !== "none") button.focus({ preventScroll: true });
    else sort.current?.focus({ preventScroll: true });
  };
  const closeSheet = () => {
    if (!dialog.current?.open) return;
    dialog.current.close();
    setDraft(null);
    focusToolbar();
  };
  useLayoutEffect(() => {
    // Back/forward invalidates unsubmitted edits. A removed chip should leave
    // focus on the next condition, or on the toolbar when none remain.
    closeSheet();
    const index = focusAfterRemoval.current;
    if (index === null) return;
    focusAfterRemoval.current = null;
    const remaining = chips.current?.querySelectorAll<HTMLButtonElement>("[data-remove-filter]");
    if (remaining?.length) remaining[Math.min(index, remaining.length - 1)].focus();
    else focusToolbar();
  }, [params]);

  const commit = (next: URLSearchParams) => {
    if (draft) setDraft(next);
    else setParams(next);
  };
  const update = (key: string, value: string) => {
    const next = new URLSearchParams(editing);
    if (value) next.set(key, value); else next.delete(key);
    if (key === "attribute_key") next.delete("attribute_value");
    if (key !== "page") next.delete("page");
    commit(next);
  };
  const updatePrice = (key: string) => {
    const range = priceRanges.find((item) => item.key === key);
    const next = new URLSearchParams(editing);
    ["min_price_cents", "max_price_cents", "page"].forEach((name) => next.delete(name));
    if (range) {
      next.set("min_price_cents", String(range.min));
      if (range.max !== undefined) next.set("max_price_cents", String(range.max));
    }
    commit(next);
  };
  const priceText = (currency: string | null | undefined, min?: number, max?: number) => {
    const money = new Intl.NumberFormat(lang, { style: "currency", currency: currency || "USD", maximumFractionDigits: 2 });
    return max === undefined ? `${money.format((min ?? 0) / 100)}+` : `${money.format((min ?? 0) / 100)} – ${money.format(max / 100)}`;
  };
  const selectedPrice = priceRanges.find((range) => values.min_price_cents === range.min && values.max_price_cents === range.max);
  const customPrice = !selectedPrice && (values.min_price_cents !== undefined || values.max_price_cents !== undefined);
  const selectedAttribute = editing.get("attribute_key");
  const attribute = attributes?.find(item => item.key === selectedAttribute);
  const attributeValues = attribute?.values || [];
  const attributeValue = editing.get("attribute_value");
  const active: Array<{ keys: string[]; label: string }> = [];
  if (category && parsed.category) active.push({ keys: ["category"], label: categories.data?.find(item => item.id === parsed.category)?.name || parsed.category });
  if (parsed.brand) active.push({ keys: ["brand"], label: parsed.brand });
  const currentAttribute = params.get("attribute_key");
  if (currentAttribute) {
    const name = attributes?.find(item => item.key === currentAttribute)?.label || currentAttribute;
    active.push({ keys: ["attribute_key", "attribute_value"], label: [name, parsed.attribute_value].filter(Boolean).join(" · ") });
  }
  if (parsed.in_stock) active.push({ keys: ["in_stock"], label: t("market.inStockOnly") });
  if (parsed.min_rating) active.push({ keys: ["min_rating"], label: t("market.ratingAtLeast", { rating: parsed.min_rating }) });
  if (parsed.min_price_cents !== undefined || parsed.max_price_cents !== undefined) {
    active.push({ keys: ["min_price_cents", "max_price_cents"], label: priceText(parsed.currency, parsed.min_price_cents, parsed.max_price_cents) });
  }

  const hasFilters = Boolean(category || currencies || brands?.length || attributes?.length || active.length);
  // Keep one set of labelled controls. Desktop changes are immediate, while the
  // mobile dialog edits a URL snapshot and applies the whole selection at once.
  const fields = (
    <div className="catalog-fields">
      {category && <label htmlFor="catalog-category"><span>{t("nav.categories")}</span>
        <select id="catalog-category" className="input" value={values.category || ""} onChange={e => update("category", e.target.value)}>
          <option value="">{t("common.viewAll")}</option>
          {values.category && !categories.data?.some(c => c.id === values.category) && <option value={values.category}>{values.category}</option>}
          {(categories.data ?? []).map(c => <option key={c.id} value={c.id}>{c.parent_id ? "— " : ""}{c.name}</option>)}
        </select>
      </label>}
      {Boolean(brands?.length || values.brand) && <label htmlFor="catalog-brand"><span>{t("market.brand")}</span>
        <select id="catalog-brand" className="input" value={values.brand || ""} onChange={e => update("brand", e.target.value)}>
          <option value="">{t("market.allBrands")}</option>
          {Array.from(new Set([...(brands || []), ...(values.brand ? [values.brand] : [])])).sort((a, b) => a.localeCompare(b, lang)).map(brand => <option key={brand} value={brand}>{brand}</option>)}
        </select>
      </label>}
      {Boolean(attributes?.length || selectedAttribute) && <label htmlFor="catalog-attribute"><span>{t("market.attribute")}</span>
        <select id="catalog-attribute" className="input" value={selectedAttribute || ""} onChange={e => update("attribute_key", e.target.value)}>
          <option value="">{t("market.allAttributes")}</option>
          {selectedAttribute && !attribute && <option value={selectedAttribute}>{selectedAttribute}</option>}
          {(attributes || []).map(item => <option key={item.key} value={item.key}>{item.label || item.key}</option>)}
        </select>
      </label>}
      {selectedAttribute && <label htmlFor="catalog-attribute-value"><span>{t("market.value")}</span>
        <select id="catalog-attribute-value" className="input" value={attributeValue || ""} onChange={e => update("attribute_value", e.target.value)}>
          <option value="">{t("market.allValues")}</option>
          {attributeValue && !attributeValues.includes(attributeValue) && <option value={attributeValue}>{attributeValue}</option>}
          {attributeValues.map(value => <option key={value} value={value}>{value}</option>)}
        </select>
      </label>}
      {currencies && <>
        <label htmlFor="catalog-currency"><span>{t("market.currency")}</span>
          <select id="catalog-currency" className="input" value={values.currency || "USD"} onChange={e => update("currency", e.target.value)}>
            {Array.from(new Set([values.currency || "USD", ...currencies])).map(code => <option key={code} value={code}>{code}</option>)}
          </select>
        </label>
        <label htmlFor="catalog-price-range"><span>{t("market.priceRange")}</span>
          <select id="catalog-price-range" className="input" value={customPrice ? "custom" : selectedPrice?.key || ""} onChange={e => updatePrice(e.target.value)}>
            <option value="">{t("market.anyPrice")}</option>
            {customPrice && <option value="custom">{priceText(values.currency, values.min_price_cents, values.max_price_cents)}</option>}
            {priceRanges.map(range => <option key={range.key} value={range.key}>{priceText(values.currency, range.min, range.max)}</option>)}
          </select>
        </label>
        <label htmlFor="catalog-rating"><span>{t("market.minimumRating")}</span>
          <select id="catalog-rating" className="input" value={values.min_rating || ""} onChange={e => update("min_rating", e.target.value)}>
            <option value="">{t("market.anyRating")}</option>
            {[5, 4, 3, 2, 1].map(rating => <option key={rating} value={rating}>{t("market.ratingAtLeast", { rating })}</option>)}
          </select>
        </label>
        <label htmlFor="catalog-in-stock" className="catalog-stock">
          <input id="catalog-in-stock" type="checkbox" checked={values.in_stock === true} onChange={e => update("in_stock", e.target.checked ? "true" : "")} />
          {t("market.inStockOnly")}
        </label>
      </>}
    </div>
  );

  return <div className="catalog-controls">
    <div className="catalog-toolbar">
      {hasFilters && <>
        <button type="button" className="catalog-filter-trigger btn-outline" ref={trigger}
          aria-haspopup="dialog" aria-controls="catalog-filter-dialog" aria-expanded={expanded}
          onClick={() => setDraft(new URLSearchParams(params))}>
          <SlidersHorizontal size={16} aria-hidden="true" />{t("market.filters")}{active.length > 0 && <span>{active.length}</span>}
        </button>
        {!draft && fields}
        <dialog ref={dialog} id="catalog-filter-dialog" className="catalog-dialog" aria-labelledby="catalog-filter-heading"
          onCancel={event => { event.preventDefault(); closeSheet(); }}
          onClose={event => { if (!event.currentTarget.open) setDraft(null); }}>
          <div className="catalog-dialog-heading">
            <h2 id="catalog-filter-heading">{t("market.filters")}</h2>
            <button type="button" className="catalog-dialog-close" aria-label={t("common.close")} onClick={closeSheet}><X size={21} aria-hidden="true" /></button>
          </div>
          {draft && fields}
          <div className="catalog-dialog-actions">
            <button type="button" className="catalog-clear" onClick={() => setDraft(withoutCatalogFilters(editing, category))}>{t("market.clearAllFilters")}</button>
            <button type="button" className="catalog-apply btn-primary" onClick={() => {
              closeSheet();
              if (editing.toString() !== params.toString()) setParams(editing);
            }}>{t("market.applyFilters")}</button>
          </div>
        </dialog>
      </>}
      <label htmlFor="catalog-sort" className="catalog-sort"><span>{t("shop.sortBy")}</span>
        <select ref={sort} id="catalog-sort" className="input" aria-label={t("shop.sortBy")} value={parsed.sort || ""} onChange={e => update("sort", e.target.value)}>
          <option value="">{t("shop.sortDefault")}</option>
          <option value="new">{t("shop.sortNew")}</option>
          <option value="rating">{t("shop.sortRating")}</option>
          <option value="price_asc">{t("shop.sortPriceAsc")}</option>
          <option value="price_desc">{t("compare.price")} ↓</option>
        </select>
      </label>
    </div>
    {active.length > 0 && <div className="catalog-active" ref={chips}>
      {active.map(({ keys, label }, index) => <button type="button" className="catalog-chip" key={keys[0]} data-remove-filter={keys[0]}
        aria-label={t("search.removeCondition", { value: label })} onClick={() => {
          focusAfterRemoval.current = index;
          const next = new URLSearchParams(params);
          keys.forEach(key => next.delete(key));
          next.delete("page");
          setParams(next);
        }}><bdi>{label}</bdi><X size={14} aria-hidden="true" /></button>)}
      <button type="button" className="catalog-clear" onClick={() => {
        focusAfterRemoval.current = 0;
        setParams(withoutCatalogFilters(params, category));
      }}>{t("market.clearAllFilters")}</button>
    </div>}
    {lastPage > 1 && <div className="marketplace-catalog-pagination flex items-center justify-end gap-3 text-sm" aria-live="polite">
      <button className="marketplace-pagination-button btn-outline px-3" aria-label={t("market.previous")} disabled={parsed.page === 1} onClick={() => update("page", String(parsed.page - 1))}>←</button>
      <span>{parsed.page} / {lastPage}</span>
      <button className="marketplace-pagination-button btn-outline px-3" aria-label={t("market.next")} disabled={parsed.page >= lastPage} onClick={() => update("page", String(parsed.page + 1))}>→</button>
    </div>}
  </div>;
}
