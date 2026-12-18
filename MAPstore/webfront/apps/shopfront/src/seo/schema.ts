import type { Product, ProductVariant, BlogPost } from "@/api/types";
import { variantGallery } from "@/lib/variant-selection";
import { SITE, imageUrl, pageUrl } from "./site";

const validCents = (value: unknown): value is number => Number.isSafeInteger(value) && Number(value) >= 0;

export function buildProductLd(p: Product, url: string, variant?: ProductVariant, lang?: string) {
  const images = [...new Set(variantGallery(p, variant).map(imageUrl).filter(Boolean))];
  const base: Record<string, unknown> = {
    "@type": "Product",
    name: p.name,
    url,
    ...(lang && { mainEntityOfPage: { "@type": "WebPage", "@id": url, inLanguage: lang } }),
    ...(p.description?.trim() && { description: p.description }),
    ...(images.length && { image: images }),
    ...(variant?.sku?.trim() && { sku: variant.sku }),
  };
  const source = variant ?? p;
  // A product's gross price can belong to its cheapest SKU. Never apply it to another variant.
  const price = variant ? variant.price_cents : p.gross_cents ?? p.price_cents;
  const needsVariant = p.has_variants || p.variants?.length || p.price_from;
  if ((!needsVariant || variant?.id) && validCents(source.price_cents) && validCents(price) && /^[A-Z]{3}$/.test(p.currency)) {
    const offer: Record<string, unknown> = {
      "@type": "Offer",
      price: (price / 100).toFixed(2),
      priceCurrency: p.currency,
      url: variant ? `${url}?variant=${encodeURIComponent(variant.id)}` : url,
    };
    if (typeof source.in_stock === "boolean") {
      const digital = p.sale_policy?.kind === "digital" || p.sale_policy?.kind === "subscription";
      const available = source.in_stock && (digital || source.stock == null || source.stock > 0);
      const state = !available ? "OutOfStock" : p.sale_policy?.kind === "preorder" ? "PreOrder" : "InStock";
      offer.availability = "https://schema.org/" + state;
    }
    base.offers = offer;
  }
  const { average, count } = p.rating ?? {};
  if (typeof average === "number" && average > 0 && average <= 5 && typeof count === "number" && Number.isSafeInteger(count) && count > 0) {
    base.aggregateRating = { "@type": "AggregateRating", ratingValue: average, reviewCount: count };
  }
  return base;
}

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

export function buildBlogPostingLd(b: BlogPost, url: string, lang?: string) {
  const cover = imageUrl(b.cover_url);
  const published = typeof b.published_at === "string" ? b.published_at.trim() : undefined;
  return {
    "@type": "BlogPosting",
    headline: b.title,
    url,
    ...(lang && { inLanguage: lang }),
    ...(b.excerpt?.trim() && { description: b.excerpt }),
    ...(cover && { image: [cover] }),
    ...(published && /^\d{4}-\d{2}-\d{2}(?:T|$)/.test(published) && Number.isFinite(Date.parse(published))
      && { datePublished: published }),
    ...(b.author?.trim() && { author: { "@type": "Person", name: b.author } }),
    publisher: { "@type": "Organization", name: SITE.name, url: pageUrl("/") },
    mainEntityOfPage: { "@type": "WebPage", "@id": url },
  };
}
