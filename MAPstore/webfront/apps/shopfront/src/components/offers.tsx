import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";
import { shopApi } from "@/api/client";
import { useI18n } from "@/i18n";
import { money } from "@/lib/format";

export function ProductOffers({ productId, shop, variantId }: {productId:string; shop:string; variantId?:string}) {
  const { t, lang } = useI18n();
  const [page, setPage] = useState(1);
  const query = useQuery({queryKey:['product-offers',productId,shop,variantId,page,lang], queryFn:()=>shopApi.getProductOffers(productId,shop,variantId,page), retry:1});
  if (query.isLoading) return null;
  if (query.isError) return <div className="my-5 rounded-lg border border-line p-4" role="alert"><p>{t('offers.error')}</p><button className="btn-outline mt-2" onClick={()=>query.refetch()}>{t('common.retry')}</button></div>;
  if (!query.data?.catalog_product) return null;
  const data = query.data;
  return <section className="my-5 rounded-lg border border-line bg-white p-4" aria-label={t('offers.title')}>
    <h2 className="text-lg font-semibold">{t('offers.title')}</h2>
    <p className="mt-2 text-sm">{data.catalog_product.title} · {data.catalog_product.specification}</p>
    <p className="mt-2 text-xs text-ink-dim">{t('offers.disclosure')}</p>
    <p className="mt-2 text-xs">{t(`offers.${data.condition}`)} · {data.currency}</p>
    <div className="mt-3 divide-y divide-line">{data.offers.map((offer:any)=><Link key={offer.id} className="flex items-center justify-between gap-3 py-3 text-sm hover:text-action-700" to={`/product/${encodeURIComponent(offer.slug)}?shop=${encodeURIComponent(offer.shop)}${offer.variant_id ? `&variant=${encodeURIComponent(offer.variant_id)}` : ''}`}><span>{offer.seller_name}<span className="block text-xs text-ink-dim">{Object.values(offer.options).join(' / ')}</span></span><span className="shrink-0 font-semibold">{money(offer.price_cents,offer.currency)} →</span></Link>)}</div>
    {!data.offers.length && <p className="mt-3 text-sm">{t('common.empty')}</p>}
    {data.total>10 && <div className="mt-3 flex items-center justify-end gap-3"><button className="btn-outline" disabled={page<=1} onClick={()=>setPage(page-1)}>{t('market.previous')}</button><span>{page}</span><button className="btn-outline" disabled={page*10>=data.total} onClick={()=>setPage(page+1)}>{t('market.next')}</button></div>}
  </section>;
}
