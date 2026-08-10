import type { Category, Product, Review, BlogPost, ProductListResult, BlogListResult } from "./types";

/**
 * 演示用 mock 目录（青花瓷主题）。
 * 真实后端不可用（独立预览 / 后端未启动）时，client.ts 自动回落到本模块，
 * 保证前端各页面（商品列表、详情、评价、购物车、博客等）可完整体验。
 * 后端就绪后这些数据会被真实接口取代，无需改动页面代码。
 */

const M = (shape: string, variant: 1 | 2 | 3) => `/mock/${shape}-${variant}.svg`;

export const mockCategories: Category[] = [
  { id: "cat-teaware", slug: "teaware", name: "青花茶器", icon: "🫖", description: "Teapots, cups & tea jars in classic cobalt underglaze." },
  { id: "cat-vases", slug: "vases", name: "瓷韵花器", icon: "🏺", description: "Meiping vases and sculptural porcelain for the modern home." },
  { id: "cat-tableware", slug: "tableware", name: "雅致餐器", icon: "🍽️", description: "Plates, bowls & serving pieces with heritage patterns." },
  { id: "cat-home", slug: "home", name: "居家陈设", icon: "🏮", description: "Decorative porcelain that anchors a room with quiet elegance." },
  { id: "cat-stationery", slug: "stationery", name: "文房雅玩", icon: "✒️", description: "Brush pots and desk objects for the scholar's study." },
  { id: "cat-aroma", slug: "aroma", name: "香道器物", icon: "🕯️", description: "Incense holders and ritual objects for mindful moments." },
];

interface MockCatalog {
  product: Product;
  reviews?: Review[];
  kits?: boolean;
}

const CATALOG: MockCatalog[] = [
  {
    product: {
      id: "p-teapot-heritage",
      slug: "heritage-blue-teapot",
      name: "Heritage Blue Teapot",
      description:
        "A hand-painted cobalt teapot fired at 1300°C. Each piece carries the classic wave-and-lotus band of Jingdezhen blue-and-white, finished with a red seal mark. Capacity 600 ml, pour-tested for a clean, drip-free spout.",
      price_cents: 6800,
      compare_at_price_cents: 8500,
      currency: "USD",
      image_url: M("teapot", 1),
      images: [M("teapot", 1), M("teapot", 2), M("teapot", 3)].map((url, i) => ({ url, alt: `Heritage Blue Teapot view ${i + 1}` })),
      rating: { average: 4.8, count: 126 },
      stock: 12,
      in_stock: true,
      category: "cat-teaware",
      badges: ["Bestseller"],
      variants: [
        { id: "v-teapot-s", label: "Classic · 600 ml", price_cents: 6800, stock: 12 },
        { id: "v-teapot-l", label: "Large · 900 ml", price_cents: 8000, stock: 7 },
      ],
      price_from: true,
      created_at: "2026-07-02T09:00:00Z",
    },
    kits: true,
    reviews: [
      { id: "r1", author: "Amelia K.", rating: 5, title: "Stunning in person", body: "The cobalt is even richer than the photos. Pours beautifully and the seal mark is a lovely detail.", photos: [M("teapot", 2)], created_at: "2026-07-18" },
      { id: "r2", author: "Jonas P.", rating: 5, title: "Perfect gift", body: "Bought for my mother's birthday — arrived double-boxed with zero damage.", created_at: "2026-07-10" },
      { id: "r3", author: "Yuki T.", rating: 4, title: "Elegant, slightly heavy", body: "Beautiful craftsmanship. The lid sits very snug; give it a moment to settle after pouring.", photos: [M("teapot", 3)], created_at: "2026-06-28" },
    ],
  },
  {
    product: {
      id: "p-vase-lotus",
      slug: "lotus-scroll-vase",
      name: "Lotus Scroll Vase",
      description:
        "A Meiping vase with a slender neck and full shoulders, hand-thrown and painted with scrolling lotus. Sits beautifully with a single branch or alone as sculpture. Height 26 cm.",
      price_cents: 4500,
      compare_at_price_cents: 5800,
      currency: "USD",
      image_url: M("vase", 1),
      images: [M("vase", 1), M("vase", 2), M("vase", 3)].map((url, i) => ({ url, alt: `Lotus Scroll Vase view ${i + 1}` })),
      rating: { average: 4.7, count: 89 },
      stock: 8,
      in_stock: true,
      category: "cat-vases",
      created_at: "2026-06-20T09:00:00Z",
    },
    reviews: [
      { id: "r4", author: "Sofia M.", rating: 5, title: "A centerpiece", body: "Put it on the dining table with one dried branch — guests always ask about it.", created_at: "2026-07-05" },
    ],
  },
  {
    product: {
      id: "p-cup-chrysanthemum",
      slug: "chrysanthemum-cup-set",
      name: "Chrysanthemum Cup Set · 4 pc",
      description:
        "Four 90 ml cups with a painted chrysanthemum medallion inside the bowl and a key-fret ring outside. Stackable, dishwasher-safe, and thin enough to feel the tea's warmth.",
      price_cents: 3200,
      currency: "USD",
      image_url: M("cup", 1),
      images: [M("cup", 1), M("cup", 2), M("cup", 3)].map((url, i) => ({ url, alt: `Chrysanthemum Cup Set view ${i + 1}` })),
      rating: { average: 4.9, count: 210 },
      stock: 45,
      in_stock: true,
      category: "cat-tableware",
      badges: ["Gift pick"],
      created_at: "2026-07-25T09:00:00Z",
    },
    kits: true,
    reviews: [
      { id: "r5", author: "Hana L.", rating: 5, title: "Beautiful thin porcelain", body: "The chrysanthemum shows through the tea — so pretty. Comes in a sturdy gift box.", photos: [M("cup", 2)], created_at: "2026-08-01" },
      { id: "r6", author: "Marco R.", rating: 5, title: "Great value set", body: "Used daily for a month, no crazing. The blue is deep and glossy.", created_at: "2026-07-22" },
    ],
  },
  {
    product: {
      id: "p-jar-dragonwell",
      slug: "dragon-well-tea-jar",
      name: "Dragon Well Tea Jar",
      description:
        "An airtight porcelain tea caddy with a waxed cork seal, keeping longjing and oolong fresh. The domed lid echoes classic general jars; holds 250 g of loose leaf.",
      price_cents: 2800,
      currency: "USD",
      image_url: M("jar", 1),
      images: [M("jar", 1), M("jar", 2), M("jar", 3)].map((url, i) => ({ url, alt: `Dragon Well Tea Jar view ${i + 1}` })),
      rating: { average: 4.6, count: 54 },
      stock: 5,
      in_stock: true,
      category: "cat-teaware",
      created_at: "2026-05-18T09:00:00Z",
    },
    reviews: [
      { id: "r7", author: "Grace W.", rating: 5, title: "Keeps tea perfectly fresh", body: "The cork seal is genuinely airtight. Lovely weight and presence on the shelf.", created_at: "2026-06-30" },
    ],
  },
  {
    product: {
      id: "p-plate-willow",
      slug: "willow-pattern-dinner-plate",
      name: "Willow Pattern Dinner Plate · 26 cm",
      description:
        "A 26 cm dinner plate with a hand-traced willow landscape: pavilion, bridge and birds under a cobalt sky. A modern take on the classic pattern, fired for everyday durability.",
      price_cents: 2200,
      compare_at_price_cents: 2600,
      currency: "USD",
      image_url: M("plate", 1),
      images: [M("plate", 1), M("plate", 2), M("plate", 3)].map((url, i) => ({ url, alt: `Willow Pattern Plate view ${i + 1}` })),
      rating: { average: 4.5, count: 77 },
      stock: 30,
      in_stock: true,
      category: "cat-tableware",
      created_at: "2026-04-12T09:00:00Z",
    },
  },
  {
    product: {
      id: "p-bowl-plum",
      slug: "plum-blossom-rice-bowl",
      name: "Plum Blossom Rice Bowl",
      description:
        "A generous 12 cm rice bowl painted with winter plum blossoms on a snow-white ground. Microwavable and dishwasher-safe for daily use.",
      price_cents: 1800,
      currency: "USD",
      image_url: M("bowl", 1),
      images: [M("bowl", 1), M("bowl", 2), M("bowl", 3)].map((url, i) => ({ url, alt: `Plum Blossom Rice Bowl view ${i + 1}` })),
      rating: { average: 4.4, count: 43 },
      stock: 60,
      in_stock: true,
      category: "cat-tableware",
      created_at: "2026-03-08T09:00:00Z",
    },
  },
  {
    product: {
      id: "p-brushpot-scholar",
      slug: "scholar-brush-pot",
      name: "Scholar's Brush Pot",
      description:
        "A cylindrical brush pot in the manner of the Ming literati, painted with a mountain-landscape band. Perfect for brushes, pencils or kitchen utensils alike.",
      price_cents: 3900,
      currency: "USD",
      image_url: M("vase", 2),
      images: [M("vase", 1), M("vase", 2), M("vase", 3)].map((url, i) => ({ url, alt: `Scholar's Brush Pot view ${i + 1}` })),
      rating: { average: 4.8, count: 32 },
      stock: 15,
      in_stock: true,
      category: "cat-stationery",
      badges: ["Limited"],
      created_at: "2026-07-30T09:00:00Z",
    },
  },
  {
    product: {
      id: "p-incense-misty",
      slug: "misty-mountain-incense-holder",
      name: "Misty Mountain Incense Holder",
      description:
        "A sculpted incense holder shaped like layered misty peaks. A stick rests along the ridge; the smoke curls down like morning fog. With a brass ash tray.",
      price_cents: 2600,
      currency: "USD",
      image_url: M("jar", 2),
      images: [M("jar", 1), M("jar", 2), M("jar", 3)].map((url, i) => ({ url, alt: `Misty Mountain Incense Holder view ${i + 1}` })),
      rating: { average: 4.7, count: 58 },
      stock: 20,
      in_stock: true,
      category: "cat-aroma",
      created_at: "2026-07-15T09:00:00Z",
    },
  },
  {
    product: {
      id: "p-planter-auspicious",
      slug: "auspicious-knot-planter",
      name: "Auspicious Knot Planter",
      description:
        "A porcelain planter wrapped in a raised endless-knot relief, symbolizing good fortune. Fits a 12 cm nursery pot; drainage-free glaze makes it a catch-all for keys and trinkets too.",
      price_cents: 3500,
      currency: "USD",
      image_url: M("bowl", 2),
      images: [M("bowl", 1), M("bowl", 2), M("bowl", 3)].map((url, i) => ({ url, alt: `Auspicious Knot Planter view ${i + 1}` })),
      rating: { average: 4.5, count: 29 },
      stock: 18,
      in_stock: true,
      category: "cat-home",
      created_at: "2026-06-05T09:00:00Z",
    },
  },
  {
    product: {
      id: "p-shots-cobalt",
      slug: "cobalt-shot-glass-set",
      name: "Cobalt Shot Glass Set · 6 pc",
      description:
        "Six 45 ml shot glasses in translucent cobalt porcelain, the rims hand-gilded. Currently restocking after a sell-out; join the waitlist to be notified.",
      price_cents: 2400,
      currency: "USD",
      image_url: M("cup", 3),
      images: [M("cup", 1), M("cup", 2), M("cup", 3)].map((url, i) => ({ url, alt: `Cobalt Shot Glass Set view ${i + 1}` })),
      rating: { average: 4.3, count: 21 },
      stock: 0,
      in_stock: false,
      category: "cat-tableware",
      badges: ["Back soon"],
      created_at: "2026-02-01T09:00:00Z",
    },
  },
];

const ALL: Product[] = CATALOG.map((c) => c.product);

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
  return hit ?? ALL[0]; // 演示环境：未知 slug 也回退到首个商品，避免空页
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

// ---------- 博客 / 资讯 ----------
const BLOGS: BlogPost[] = [
  {
    id: "b1",
    slug: "cobalt-underthe-glaze",
    title: "Cobalt, Under the Glaze: How Blue-and-White Is Made",
    excerpt: "From crushed cobalt ore to the 1300°C kiln — the four-week journey of a single blue-and-white piece.",
    body: "Every MAP Shop piece begins as kaolin clay thrown on a wheel...\n\nThe cobalt pigment is painted onto the raw biscuit, then sealed beneath a transparent glaze. In the kiln, the mineral oxides bloom into that unmistakable deep blue — a color that has been prized for six centuries.",
    cover_url: M("vase", 3),
    author: "Lin Qiao",
    published_at: "2026-08-02",
    tag: "Craft",
  },
  {
    id: "b2",
    slug: "gongfu-at-home",
    title: "Gongfu Tea at Home: A Beginner's Setup",
    excerpt: "A teapot, three cups and one kettle — everything you need to brew tea the slow way.",
    body: "Gongfu brewing is less about ritual and more about attention...\n\nStart with a small teapot, a fairness pitcher and two or three cups. Hot rinse, high aroma, quick infusions — the tea does the rest.",
    cover_url: M("teapot", 3),
    author: "Mei Lin",
    published_at: "2026-07-21",
    tag: "Guide",
  },
  {
    id: "b3",
    slug: "repair-the-kintsugi-way",
    title: "Broken Is Beautiful: Repairing Porcelain the Kintsugi Way",
    excerpt: "Why we should mend, not discard — and how gold-lacquered seams tell a better story.",
    body: "The Japanese practice of kintsugi treats breakage as part of an object's history...\n\nA crack filled with gold is not a flaw to hide; it is a record of the object's life.",
    cover_url: M("bowl", 3),
    author: "Takeshi Mori",
    published_at: "2026-07-08",
    tag: "Journal",
  },
];

export function mockBlogPosts(params?: Record<string, any>): BlogListResult {
  let items = [...BLOGS];
  if (params?.tag) items = items.filter((b) => b.tag === params.tag);
  return { items, total: items.length };
}

export function mockBlogPost(slug: string): BlogPost {
  return BLOGS.find((b) => b.slug === slug) ?? BLOGS[0];
}

export function mockSubscribe(): { ok: boolean } {
  return { ok: true };
}

export function mockReferral(): { ok: boolean; code: string } {
  return { ok: true, code: "MAP-REF-2026" };
}
