/** Public Shopfront always uses the platform's default store. URL and cached data cannot select a seller. */
export const STORE_SLUG = "platform";

export function isStoreShop(shop?: string | null): boolean {
  if (shop == null || shop === "") return true;
  if (typeof shop !== "string") return false;
  const slug = shop.trim().toLowerCase();
  return slug === STORE_SLUG || slug === "self";
}

/** Redirect old seller URLs before rendering a product or making any catalog request.
 * Never reinterpret a foreign slug as a product of the same name in this store. */
export function singleStoreRedirect({ pathname, search, hash }: Pick<Location, "pathname" | "search" | "hash">) {
  const params = new URLSearchParams(search);
  const shops = params.getAll("shop");
  if (shops.some(value => !isStoreShop(value))) return "/shop";
  params.delete("shop");
  const suffix = (params.size ? "?" + params.toString() : "") + hash;
  if (/^\/shops(?:\/|$)/i.test(pathname)) return "/shop";
  const old = pathname.match(/^\/shop\/([^/]+)(\/.*)?$/i);
  if (old) {
    if (!isStoreShop(old[1])) return "/shop";
    const path = (old[2] || "").replace(/\/$/, "");
    if (path === "/policy/returns") return "/returns" + suffix;
    if (/^\/journal(?:\/[^/]+)?$/.test(path)) return path + suffix;
    return "/shop" + suffix;
  }
  return shops.length ? pathname + suffix : null;
}
