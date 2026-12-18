import { BASE_PATH } from "@/lib/base";

function publicUrl(value: string, base?: string) {
  try {
    const url = new URL(value, base);
    return (url.protocol === "https:" || url.protocol === "http:") && !url.username && !url.password
      ? url : undefined;
  } catch {
    return undefined;
  }
}

const origin = publicUrl(import.meta.env.VITE_SITE_URL || "")?.origin
  ?? (typeof window !== "undefined" ? publicUrl(window.location.origin)?.origin : undefined)
  ?? "https://shop.metaflowing.com";
const home = origin + BASE_PATH + "/";

// Catalog image paths starting with / are served by the origin, while relative
// assets are under the storefront mount. Never share inline or credential URLs.
export function imageUrl(value?: string): string | undefined {
  if (typeof value !== "string" || !value.trim()) return undefined;
  const url = publicUrl(value.trim(), home);
  if (!url) return undefined;
  url.hash = "";
  return url.href;
}

export const SITE = {
  name: "MAP Shop",
  url: origin,
  basePath: BASE_PATH,
  image: imageUrl(import.meta.env.VITE_OG_IMAGE) ?? home + "og-default.svg",
};

export function pageUrl(path: string): string {
  const clean = path.split(/[?#]/, 1)[0];
  const route = clean === BASE_PATH || clean.startsWith(BASE_PATH + "/") ? clean.slice(BASE_PATH.length) : clean;
  const url = publicUrl(route.replace(/^\/+/, ""), home);
  return url?.href.startsWith(home) ? url.href : home;
}

export function canonicalUrl(pathname: string, search: string, override?: string) {
  const target = override && publicUrl(override, home);
  const url = new URL(target && target.href.startsWith(home) ? pageUrl(target.pathname) : pageUrl(pathname));
  // Listing pages have distinct products. Do not carry filter, variant, attribution
  // or private query parameters into public URLs.
  const page = new URLSearchParams(search).get("page");
  if (/^\/(shop|sale|c\/[^/]+)\/?$/.test(pathname) && page && /^[1-9]\d*$/.test(page)
      && Number.isSafeInteger(Number(page)) && Number(page) > 1) {
    url.searchParams.set("page", page);
  }
  return url.href;
}
