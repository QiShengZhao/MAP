import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { money } from "@/lib/format";

type RelatedProduct = {
  id?: string;
  slug?: string;
  name?: string;
  image_url?: string;
  price_cents?: number;
  currency?: string;
  availability: "available" | "out_of_stock" | "unavailable";
  unavailable_reason?: string;
  merchant_tenant_id: string;
  product_id: string;
  variant_id: string;
  seller?: { store_slug: string; store_name: string };
  selected_variant?: { sku?: string; options?: Record<string, string> };
};

function productUrl(product: RelatedProduct) {
  if (!product.slug || !product.seller?.store_slug) return "";
  const params = new URLSearchParams({ shop: product.seller.store_slug });
  if (product.variant_id) params.set("variant", product.variant_id);
  return `/product/${encodeURIComponent(product.slug)}?${params}`;
}

export function BlogProductShelf({ slug }: { slug: string }) {
  const [products, setProducts] = useState<RelatedProduct[]>([]);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    setFailed(false);
    fetch(`/v1/shop/blog/${encodeURIComponent(slug)}/products`, { signal: controller.signal })
      .then(async (response) => {
        if (!response.ok) throw new Error("content products unavailable");
        const payload = await response.json();
        setProducts(Array.isArray(payload.products) ? payload.products : []);
      })
      .catch((error: unknown) => {
        if ((error as { name?: string }).name !== "AbortError") setFailed(true);
      });
    return () => controller.abort();
  }, [slug]);

  if (failed || products.length === 0) return null;
  return (
    <aside className="mt-10 border-t border-line pt-6" aria-label="Products featured in this article">
      <h2 className="font-sans text-2xl font-semibold text-ink">Featured products</h2>
      <div className="mt-4 grid gap-3 sm:grid-cols-2">
        {products.map((product) => {
          const href = productUrl(product);
          const optionText = product.selected_variant?.options
            ? Object.values(product.selected_variant.options).join(" / ") : "";
          const unavailable = product.availability !== "available";
          const body = <>
            {product.image_url && <img src={product.image_url} alt="" className="h-20 w-20 rounded-lg object-cover" />}
            <span className="min-w-0 flex-1">
              <span className="block truncate font-medium text-ink">{product.name || "This product is no longer available"}</span>
              {product.seller?.store_name && <span className="mt-1 block text-xs text-ink-dim">{product.seller.store_name}</span>}
              {optionText && <span className="mt-1 block text-xs text-ink-dim">{optionText}{product.selected_variant?.sku ? ` · ${product.selected_variant.sku}` : ""}</span>}
              {unavailable ? <span className="mt-2 block text-sm text-ink-dim">{product.availability === "out_of_stock" ? "Currently out of stock" : "No longer available"}</span> : <span className="mt-2 block text-sm font-semibold text-action-700">{money(product.price_cents || 0, product.currency || "USD")}</span>}
            </span>
          </>;
          return href && !unavailable ? <Link key={`${product.product_id}-${product.variant_id}`} to={href} className="flex gap-3 rounded-xl border border-line p-3 transition hover:border-action-500 hover:shadow-card">{body}</Link> : <div key={`${product.product_id}-${product.variant_id}`} className="flex gap-3 rounded-xl border border-line bg-surface/40 p-3">{body}</div>;
        })}
      </div>
    </aside>
  );
}
