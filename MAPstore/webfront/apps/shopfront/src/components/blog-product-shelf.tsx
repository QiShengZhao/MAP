import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { req } from "@/api/client";
import { useI18n } from "@/i18n";
import { money } from "@/lib/format";
import { useShopping } from "@/state/shopping";

type RelatedProduct = {
  id?: string;
  slug?: string;
  name?: string;
  image_url?: string;
  price_cents?: number;
  currency?: string;
  availability: "available" | "out_of_stock" | "unavailable";
  purchasable?: boolean;
  unavailable_reason?: string;
  merchant_tenant_id: string;
  product_id: string;
  variant_id: string;
  seller?: { store_slug: string; store_name: string };
  content_source_token?: string;
  selected_variant?: { sku?: string; options?: Record<string, string> };
};

function productUrl(product: RelatedProduct) {
  if (!product.slug || !product.seller?.store_slug) return "";
  const params = new URLSearchParams({ shop: product.seller.store_slug });
  if (product.variant_id) params.set("variant", product.variant_id);
  if (product.content_source_token) params.set("content_source", product.content_source_token);
  return `/product/${encodeURIComponent(product.slug)}?${params}`;
}

export function BlogProductShelf({ slug, shop }: { slug: string; shop?: string }) {
  const { t, lang } = useI18n();
  const { country } = useShopping();
  const query = useQuery({
    // Never carry placeholder data between articles, merchants, markets or languages.
    queryKey: ["blog-product-shelf", shop ?? null, slug, country, lang],
    queryFn: async ({ signal }): Promise<RelatedProduct[]> => {
      const payload = await req<{ products: RelatedProduct[] }>(
        `/v1/shop/blog/${encodeURIComponent(slug)}/products`,
        { query: { shop, country }, signal },
      );
      if (!Array.isArray(payload?.products)) throw new Error("invalid content products response");
      return payload.products;
    },
    retry: false,
  });

  if (query.isFetching || query.isPending) return <aside className="mt-10 border-t border-line pt-6" aria-label={t("merchant.featuredLabel")}>
    <p role="status">{t("common.loading")}</p>
  </aside>;
  if (query.isError) return <aside className="mt-10 border-t border-line pt-6" aria-label={t("merchant.featuredLabel")}>
    <div role="alert"><p>{t("merchant.featuredError")}</p>
      <button className="btn-outline mt-3" onClick={() => void query.refetch()}>{t("common.retry")}</button>
    </div>
  </aside>;
  const products = query.data;
  if (products.length === 0) return null;
  return (
    <aside className="mt-10 border-t border-line pt-6" aria-label={t("merchant.featuredLabel")}>
      <h2 className="font-sans text-2xl font-semibold text-ink">{t("merchant.featured")}</h2>
      <div className="mt-4 grid gap-3 sm:grid-cols-2">
        {products.map((product) => {
          const href = productUrl(product);
          const optionText = product.selected_variant?.options
            ? Object.values(product.selected_variant.options).join(" / ") : "";
          const unavailable = product.availability !== "available" || product.purchasable === false;
          const reason = (product.unavailable_reason ?? product.availability) === "out_of_stock"
            ? t("common.outOfStock")
            : product.unavailable_reason === "destination_unavailable"
              ? t("market.destinationUnavailable")
              : product.unavailable_reason === "sku_unavailable"
                ? t("offers.unavailable")
                : t("product.notFoundHint");
          const body = <>
            {product.image_url && <img src={product.image_url} alt="" className="h-20 w-20 rounded-lg object-cover" />}
            <span className="min-w-0 flex-1">
              {(product.name || !unavailable) && <span className="block truncate font-medium text-ink">{product.name || t("product.details")}</span>}
              {product.seller?.store_name && <span className="mt-1 block text-xs text-ink-dim">{product.seller.store_name}</span>}
              {optionText && <span className="mt-1 block text-xs text-ink-dim">{optionText}{product.selected_variant?.sku ? ` · ${product.selected_variant.sku}` : ""}</span>}
              {unavailable ? <span className="mt-2 block text-sm text-ink-dim" data-related-unavailable>{reason}</span> : <span className="mt-2 block text-sm font-semibold text-action-700" data-related-price>{money(product.price_cents || 0, product.currency || "USD")}</span>}
            </span>
          </>;
          const markerProps = { "data-related-product": product.product_id, "data-related-availability": product.availability, "data-related-purchasable": String(!unavailable) };
          const key = `${product.product_id}-${product.variant_id}`;
          return href && !unavailable ? <Link key={key} {...markerProps} to={href} className="flex gap-3 rounded-xl border border-line p-3 transition hover:border-action-500 hover:shadow-card">{body}</Link> : <div key={key} {...markerProps} className="flex gap-3 rounded-xl border border-line bg-surface/40 p-3">{body}</div>;
        })}
      </div>
    </aside>
  );
}
