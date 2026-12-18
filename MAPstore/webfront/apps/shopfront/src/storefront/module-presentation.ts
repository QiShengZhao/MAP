import { singleStoreRedirect, isStoreShop } from "../lib/single-store.ts";

const value = (input: unknown) => typeof input === "string" ? input : "";
const preferred = (config: Record<string, unknown>, current: string, legacy: string) =>
  typeof config[current] === "string" ? value(config[current]) : value(config[legacy]);

export function safeStorefrontUrl(input: unknown) {
  const url = value(input).trim();
  if (!url || /[\u0000-\u0020\\]/.test(url)) return "";
  if (url.startsWith("/") && !url.startsWith("//")) return url;
  try {
    const parsed = new URL(url);
    return ["https:", "http:"].includes(parsed.protocol) && !parsed.username && !parsed.password ? url : "";
  } catch { return ""; }
}

/** The public site has one catalog. Only an ERP preview can have another binding. */
export function storefrontLink(input: unknown, shop: string) {
  const href = safeStorefrontUrl(input);
  if (!href.startsWith("/")) return href;
  const url = new URL(href, "https://shop.invalid");
  const route = url.pathname.replace(/^\/store(?=\/)/, "");
  if (!safeStorefrontUrl(route)) return "";
  if (isStoreShop(shop)) {
    return singleStoreRedirect({ pathname: route, search: url.search, hash: url.hash }) ?? route + url.search + url.hash;
  }
  if (shop && /^\/product\/[^/]+\/?$/.test(route) && !url.searchParams.get("shop")?.trim()) {
    url.searchParams.set("shop", shop);
  }
  const category = route.match(/^\/c\/([^/]+)\/?$/);
  if (shop && (category || /^\/shop\/?$/.test(route))) {
    if (category) {
      try { url.searchParams.set("category", decodeURIComponent(category[1])); }
      catch { return ""; }
    }
    url.searchParams.set("catalog", "1");
    return `/shop/${encodeURIComponent(shop)}${url.search}${url.hash}`;
  }
  return route + url.search + url.hash;
}

export function heroPresentation(config: Record<string, unknown>) {
  return {
    title: value(config.title), eyebrow: value(config.eyebrow),
    subtitle: preferred(config, "subtitle", "body"),
    image: safeStorefrontUrl(config.image_url),
    href: safeStorefrontUrl(preferred(config, "cta_url", "link_url")),
    label: value(config.link_label),
  };
}

export function richTextBody(config: Record<string, unknown>) {
  return preferred(config, "text", "body");
}

export function gridColumnClass(value: unknown) {
  const classes: Record<number, string> = {
    1: "grid-cols-1", 2: "grid-cols-2", 3: "grid-cols-2 lg:grid-cols-3",
    4: "grid-cols-2 sm:grid-cols-3 lg:grid-cols-4",
    5: "grid-cols-2 sm:grid-cols-3 lg:grid-cols-5",
    6: "grid-cols-2 sm:grid-cols-3 lg:grid-cols-6",
  };
  return classes[typeof value === "number" ? value : 4] || classes[4];
}
