import type { Category, Product, Review, BlogPost, ProductListResult, BlogListResult } from "./types";

// Explicit development fixtures only. Never a fallback for a failed production request.
export const mockCategories: Category[] = [
  { id: "electronics", slug: "electronics", name: "Electronics", icon: "⌨" },
  { id: "home", slug: "home", name: "Home & kitchen", icon: "⌂" },
  { id: "fashion", slug: "fashion", name: "Clothing & accessories", icon: "♧" },
  { id: "sports", slug: "sports", name: "Sports & outdoors", icon: "◎" },
  { id: "office", slug: "office", name: "Office supplies", icon: "▤" },
  { id: "travel", slug: "travel", name: "Travel", icon: "▣" },
];
const names = ["USB desk keyboard", "Cotton kitchen towels", "Everyday cotton T-shirt", "Training resistance bands", "A5 ruled notebook", "Travel packing cubes"];
const CATALOG: { product: Product; reviews: Review[]; kits: boolean }[] = names.map((name, i) => ({
  product: { id: `demo-${i + 1}`, slug: `demo-${i + 1}`, name: `[DEMO] ${name}`, description: "Development fixture. Not a real offer.", category: mockCategories[i].id, price_cents: 1200 + i * 300, currency: "USD", in_stock: true, stock: 20, badges: ["DEMO"], variants: [] },
  reviews: [], kits: false,
}));
const ALL = CATALOG.map(row => row.product);

export function mockProducts(params?: Record<string, any>): ProductListResult {
  let items = [...ALL];
  const { category, sort, q, limit, on_sale } = params ?? {};
  if (category) items = items.filter((p) => p.category === category);
  if (q) {
    const kw = String(q).toLowerCase();
    items = items.filter((p) => `${p.name} ${p.description ?? ""}`.toLowerCase().includes(kw));
  }
  if (on_sale) items = items.filter((p) => p.compare_at_price_cents && p.compare_at_price_cents > p.price_cents);
  if (sort === "new") items.sort((a, b) => (b.created_at ?? "").localeCompare(a.created_at ?? ""));
  else if (sort === "rating") items.sort((a, b) => (b.rating?.average ?? 0) - (a.rating?.average ?? 0));
  else if (sort === "price_asc") items.sort((a, b) => a.price_cents - b.price_cents);
  else if (sort === "price_desc") items.sort((a, b) => b.price_cents - a.price_cents);
  const capped = limit ? items.slice(0, Number(limit)) : items;
  return { items: capped, total: items.length };
}

export function mockProduct(idOrSlug: string): Product {
  const hit = ALL.find((p) => p.slug === idOrSlug || p.id === idOrSlug);
  if (!hit) throw new Error("Demo product not found");
  return hit;
}

export function mockReviews(idOrSlug: string): Review[] {
  return CATALOG.find((c) => c.product.slug === idOrSlug || c.product.id === idOrSlug)?.reviews ?? [];
}
export function mockCollection(handle: string, params?: Record<string, any>): ProductListResult {
  if (handle === "new") return mockProducts({ sort: "new", ...params });
  if (handle === "trending") return mockProducts({ sort: "rating", ...params });
  if (handle === "sale") return mockProducts({ on_sale: true, ...params });
  if (handle === "kits") {
    const items = CATALOG.filter((c) => c.kits).map((c) => c.product);
    const capped = params?.limit ? items.slice(0, Number(params.limit)) : items;
    return { items: capped, total: items.length };
  }
  return mockProducts(params);
}

export function mockSaleProducts(params?: Record<string, any>): ProductListResult {
  return mockProducts({ on_sale: true, ...params });
}

export function mockKits(params?: Record<string, any>): ProductListResult {
  const items = CATALOG.filter((c) => c.kits).map((c) => c.product);
  const capped = params?.limit ? items.slice(0, Number(params.limit)) : items;
  return { items: capped, total: items.length };
}

// ---------- 全站评价流（/reviews 晒单页） ----------
export function mockAllReviews(_params?: Record<string, any>): Review[] {
  const out: Review[] = [];
  for (const c of CATALOG) {
    out.push(...(c.reviews ?? []));
  }
  return out;
}


export function mockBlogPosts(_params?: Record<string, any>): BlogListResult { return { items: [], total: 0 }; }
export function mockBlogPost(_slug: string): BlogPost { throw new Error("Demo article not found"); }
export function mockSubscribe(): { ok: boolean } { return { ok: true }; }
export function mockReferral(): { ok: boolean; code: string } { return { ok: true, code: "DEMO-REFERRAL" }; }
