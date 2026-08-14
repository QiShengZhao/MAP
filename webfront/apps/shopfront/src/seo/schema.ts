import type { Product, BlogPost } from "@/api/types";
import { SITE, pageUrl } from "./site";

// 商品结构化数据（Product + Offer + 可选 AggregateRating）
export function buildProductLd(p: Product, url: string) {
  const image =
    p.images && p.images.length
      ? p.images.map((i) => i.url)
      : p.image_url
        ? [p.image_url]
        : [];
  const base: Record<string, unknown> = {
    "@type": "Product",
    name: p.name,
    description: p.description ?? "",
    image,
    url,
    sku: p.id,
    brand: { "@type": "Brand", name: SITE.name },
    offers: {
      "@type": "Offer",
      /* JSON-LD 报的必须是买家实付价（B4-2）。含税报价下 price_cents 本就是
         含税价、gross 与它相等；不含税报价下 gross = 净价 + 税，比标价高——
         购物比价平台按这个数排序，报净价会让我们在结果里显得更便宜，到了
         结算页却变贵，属于 Google Merchant 的价格不符。 */
      price: ((p.gross_cents ?? p.price_cents) / 100).toFixed(2),
      priceCurrency: p.currency,
      valueAddedTaxIncluded: p.display_mode === "gross",
      url,
      availability: p.in_stock
        ? "https://schema.org/InStock"
        : "https://schema.org/OutOfStock",
    },
  };
  if (p.rating?.average) {
    base.aggregateRating = {
      "@type": "AggregateRating",
      ratingValue: p.rating.average,
      reviewCount: p.rating.count ?? 0,
    };
  }
  return base;
}

// 面包屑结构化数据
export function buildBreadcrumbLd(items: { label: string; to?: string }[]) {
  return {
    "@type": "BreadcrumbList",
    itemListElement: items.map((it, i) => ({
      "@type": "ListItem",
      position: i + 1,
      name: it.label,
      ...(it.to ? { item: pageUrl(it.to) } : {}),
    })),
  };
}

// 博客文章结构化数据（BlogPosting）
export function buildBlogPostingLd(b: BlogPost, url: string) {
  return {
    "@type": "BlogPosting",
    headline: b.title,
    description: b.excerpt ?? "",
    image: b.cover_url ? [b.cover_url] : [],
    datePublished: b.published_at ?? new Date().toISOString(),
    author: { "@type": "Person", name: b.author ?? SITE.name },
    publisher: { "@type": "Organization", name: SITE.name },
    mainEntityOfPage: { "@type": "WebPage", "@id": url },
  };
}
