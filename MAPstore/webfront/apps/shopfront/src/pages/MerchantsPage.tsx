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
  });
  useSeo({ title: t("market.merchants") });
  const navigate = (page: number, query = q) => {
    setParams({ ...(query ? { q: query } : {}), ...(page > 1 ? { page: String(page) } : {}) });
  };
  return <Container className="py-8">
    <h1 className="text-3xl font-bold">{t("market.merchants")}</h1>
    <p className="mt-2 text-ink-dim">{t("market.merchantsHint")}</p>
    <form className="my-6 flex max-w-xl gap-2" onSubmit={e => { e.preventDefault(); navigate(1, draft.trim()); }}>
      <input className="input min-w-0 flex-1" aria-label={t("market.merchants")} value={draft} maxLength={128} onChange={e => setDraft(e.target.value)} />
      <button className="btn-primary" type="submit">{t("nav.search")}</button>
    </form>
    {directory.isLoading ? <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">{Array.from({ length: 6 }, (_, i) => <Skeleton key={i} className="h-44" />)}</div>
      : directory.isError ? <div role="alert"><EmptyState title={t("common.loadError")} hint=""><button className="btn-outline mt-3" onClick={() => directory.refetch()}>{t("common.retry")}</button></EmptyState></div>
      : <>
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">{directory.data?.shops.map(shop => <Link key={shop.id} to={`/shop/${encodeURIComponent(shop.store_slug)}`} className="rounded-lg border border-line bg-white p-5 hover:border-action-400">
          <div className="flex items-center gap-3">{shop.store_logo ? <img src={shop.store_logo} alt="" className="h-12 w-12 rounded-lg object-contain" /> : <span aria-hidden="true" className="flex h-12 w-12 shrink-0 items-center justify-center rounded-lg bg-surface-100 text-xl font-semibold">{shop.store_name.slice(0, 1)}</span>}<h2 className="break-words text-lg font-semibold">{shop.store_name}</h2></div>
          {shop.description && <p className="mt-3 line-clamp-2 text-sm text-ink-dim">{shop.description}</p>}
          <p className="mt-4 text-sm text-action-700">{t("shop.productCount", { n: String(shop.product_count) })} →</p>
        </Link>)}</div>
        {!directory.data?.shops.length && <EmptyState title={t("common.empty")} hint="">{q ? <button className="btn-outline mt-3" onClick={() => navigate(1, "")}>{t("common.viewAll")}</button> : <Link className="btn-outline mt-3 inline-block" to="/shop">{t("nav.shop")}</Link>}</EmptyState>}
        <nav className="my-6 flex items-center justify-end gap-3" aria-label={t("market.merchants")}>
          <button className="btn-outline" disabled={parsed.page <= 1} onClick={() => navigate(parsed.page - 1)}>{t("market.previous")}</button>
          <span aria-live="polite">{parsed.page} / {Math.max(1, Math.ceil((directory.data?.total || 0) / 24))}</span>
          <button className="btn-outline" disabled={parsed.page * 24 >= (directory.data?.total || 0)} onClick={() => navigate(parsed.page + 1)}>{t("market.next")}</button>
        </nav>
      </>}
  </Container>;
}
