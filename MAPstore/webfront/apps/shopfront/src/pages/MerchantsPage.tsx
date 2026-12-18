import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { ArrowUpRight, Search } from "lucide-react";
import { shopApi } from "@/api/client";
import { useI18n } from "@/i18n";
import { useSeo } from "@/seo/useSeo";
import { Container, EmptyState, Skeleton } from "@/components/ui";
import { MerchantMark } from "@/components/merchant-mark";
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
    queryFn: () => shopApi.getShops({ q, page: parsed.page, page_size: 24, include_preview: true }),
    retry: false,
  });
  useSeo({ title: t("market.merchants") });
  const navigate = (page: number, query = q) => {
    setParams({ ...(query ? { q: query } : {}), ...(page > 1 ? { page: String(page) } : {}) });
  };
  const total = directory.data?.total ?? 0;
  return <Container className="merchant-directory">
    <header className="merchant-directory-heading">
      <div>
        <h1>{t("market.merchants")}</h1>
        <p>{t("market.merchantsHint")}</p>
      </div>
      <form className="merchant-directory-search" role="search" aria-label={t("merchant.storeSearch")}
        onSubmit={e => { e.preventDefault(); navigate(1, draft.trim()); }}>
        <input type="search" className="input min-w-0 flex-1" aria-label={t("market.merchants")}
          placeholder={t("merchant.storeSearch")} value={draft} maxLength={128} onChange={e => setDraft(e.target.value)} />
        <button className="btn-primary" type="submit" aria-label={t("nav.search")}><Search size={20} aria-hidden="true" /></button>
      </form>
    </header>
    {directory.isLoading ? <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3" aria-busy="true">{Array.from({ length: 6 }, (_, i) => <Skeleton key={i} className="h-44" />)}</div>
      : directory.isError ? <div role="alert"><EmptyState title={t("common.loadError")} hint=""><button className="btn-outline mt-3" onClick={() => directory.refetch()}>{t("common.retry")}</button></EmptyState></div>
      : <>
        <div className="merchant-directory-grid">{directory.data?.shops.map(shop => <Link key={shop.id} to={`/shop/${encodeURIComponent(shop.store_slug)}`} className="merchant-directory-card">
          <div className="merchant-directory-card-top">
            <MerchantMark src={shop.store_logo} />
            <div>
              <h2><bdi>{shop.store_name}</bdi></h2>
              <p>{t("merchant.products")} · {shop.product_count.toLocaleString(lang)}</p>
            </div>
            <span className="merchant-directory-open" aria-hidden="true"><ArrowUpRight size={18} /></span>
          </div>
          {shop.description && <p className="merchant-directory-description">{shop.description}</p>}
          {shop.preview && <div className="merchant-directory-preview">
            <MerchantMark src={shop.preview.image_url} product />
            <div>
              {shop.preview.category && <p><bdi>{shop.preview.category}</bdi></p>}
              <strong><bdi>{shop.preview.name}</bdi></strong>
            </div>
          </div>}
        </Link>)}</div>
        {!directory.data?.shops.length && <EmptyState title={t("common.empty")} hint="">{q ? <button className="btn-outline mt-3" onClick={() => navigate(1, "")}>{t("common.viewAll")}</button> : <Link className="btn-outline mt-3 inline-block" to="/shop">{t("nav.shop")}</Link>}</EmptyState>}
        {(total > 24 || parsed.page > 1) && <nav className="merchant-directory-pagination" aria-label={t("market.merchants")}>
          <button className="marketplace-pagination-button btn-outline" disabled={parsed.page <= 1} onClick={() => navigate(parsed.page - 1)}>{t("market.previous")}</button>
          <span aria-live="polite">{parsed.page.toLocaleString(lang)} / {Math.max(1, Math.ceil(total / 24)).toLocaleString(lang)}</span>
          <button className="marketplace-pagination-button btn-outline" disabled={parsed.page * 24 >= total} onClick={() => navigate(parsed.page + 1)}>{t("market.next")}</button>
        </nav>}
      </>}
  </Container>;
}
