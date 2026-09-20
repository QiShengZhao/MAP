import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { shopApi } from "@/api/client";
import { useI18n } from "@/i18n";
import { useSeo } from "@/seo/useSeo";
import { Container, EmptyState, Skeleton } from "@/components/ui";
import { catalogParams } from "@/lib/catalog-query";

export function MerchantsPage() {
  const { t, lang } = useI18n();
  const [params, setParams] = useSearchParams();
  const parsed = catalogParams(params);
  const q = parsed.q || "";
  const [draft, setDraft] = useState(q);
  useEffect(() => setDraft(q), [q]);
  const directory = useQuery({
    queryKey: ["merchant-directory", lang, q, parsed.page],
    queryFn: () => shopApi.getShops({ q, page: parsed.page, page_size: 24 }),
    retry: false,
  });
  useSeo({ title: t("market.merchants") });
  const navigate = (page: number, query = q) => {
    setParams({ ...(query ? { q: query } : {}), ...(page > 1 ? { page: String(page) } : {}) });
  };
  return <Container className="merchant-directory py-8 sm:py-10">
    <header className="merchant-directory-heading">
      <p className="eyebrow">MAP Shop</p>
      <h1>{t("market.merchants")}</h1>
      <p>{t("market.merchantsHint")}</p>
    </header>
    <form className="merchant-directory-search" onSubmit={e => { e.preventDefault(); navigate(1, draft.trim()); }}>
      <input className="input min-w-0 flex-1" aria-label={t("market.merchants")} value={draft} maxLength={128} onChange={e => setDraft(e.target.value)} />
      <button className="btn-primary" type="submit">{t("nav.search")}</button>
    </form>
    {directory.isLoading ? <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3" aria-busy="true">{Array.from({ length: 6 }, (_, i) => <Skeleton key={i} className="h-44" />)}</div>
      : directory.isError ? <div role="alert"><EmptyState title={t("common.loadError")} hint=""><button className="btn-outline mt-3" onClick={() => directory.refetch()}>{t("common.retry")}</button></EmptyState></div>
      : <>
        <div className="merchant-directory-grid">{directory.data?.shops.map(shop => <Link key={shop.id} to={`/shop/${encodeURIComponent(shop.store_slug)}`} className="merchant-directory-card">
          <div className="merchant-directory-card-top">
            {shop.store_logo ? <img src={shop.store_logo} alt="" className="merchant-directory-logo" /> : <span aria-hidden="true" className="merchant-directory-monogram">{shop.store_name.slice(0, 1)}</span>}
            <span className="merchant-directory-open" aria-hidden="true">↗</span>
          </div>
          <h2>{shop.store_name}</h2>
          {shop.description && <p className="merchant-directory-description">{shop.description}</p>}
          <p className="merchant-directory-meta"><span>{t("shop.productCount", { n: String(shop.product_count) })}</span><span aria-hidden="true">{t("common.viewAll")} →</span></p>
        </Link>)}</div>
        {!directory.data?.shops.length && <EmptyState title={t("common.empty")} hint="">{q ? <button className="btn-outline mt-3" onClick={() => navigate(1, "")}>{t("common.viewAll")}</button> : <Link className="btn-outline mt-3 inline-block" to="/shop">{t("nav.shop")}</Link>}</EmptyState>}
        <nav className="merchant-directory-pagination" aria-label={t("market.merchants")}>
          <button className="marketplace-pagination-button btn-outline" disabled={parsed.page <= 1} onClick={() => navigate(parsed.page - 1)}>{t("market.previous")}</button>
          <span aria-live="polite">{parsed.page} / {Math.max(1, Math.ceil((directory.data?.total || 0) / 24))}</span>
          <button className="marketplace-pagination-button btn-outline" disabled={parsed.page * 24 >= (directory.data?.total || 0)} onClick={() => navigate(parsed.page + 1)}>{t("market.next")}</button>
        </nav>
      </>}
  </Container>;
}
